//! What a command uses while it runs, and the record of that on the disk.
//!
//! The record has one line for each look, so it also shows when nobody looked. omniSupervisor reads it
//! again after a start of its own.

use messages::{canonical, moments};
use serde_json::{Map, Value, json};

/// The longest time between two looks that still counts as watching all the time, in milliseconds.
pub const WATCHED: i64 = 2000;

/// The same names as in a message to omniGate, where it has one.
const NAMES: [&str; 4] = ["cpu_ms", "memory", "processes", "output"];

/// One value, as Linux shows it at one moment. What it does not show is missing.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Found {
    pub now: Option<i64>,
    /// The highest one since the container started, when Linux itself keeps that.
    pub most: Option<i64>,
}

/// Processor time in milliseconds, memory in bytes, the number of processes and the output in bytes.
pub type Seen = [Found; 4];

/// One line of the record.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Line {
    /// Written right before the command is let go.
    Began(i64),
    Looked(i64, Seen),
    /// The moment that the container engine names.
    Ended(i64),
}

impl Line {
    pub fn write(&self) -> String {
        let item = match self {
            Line::Began(at) => json!({"at": at, "event": "began"}),
            Line::Ended(at) => json!({"at": at, "event": "ended"}),
            Line::Looked(at, seen) => {
                let mut item = Map::from_iter([("at".to_owned(), (*at).into())]);
                for (name, found) in NAMES.iter().zip(seen) {
                    let values = [("now", found.now), ("most", found.most)];
                    let there = values.into_iter().filter_map(|(name, value)| Some((name.to_owned(), value?.into())));
                    item.insert((*name).to_owned(), Value::Object(there.collect()));
                }
                item.into()
            }
        };
        let raw = canonical::write(&item).expect("numbers and names can always be written");
        String::from_utf8(raw).expect("it is JSON") + "\n"
    }

    fn read(line: &str) -> Option<Self> {
        let item = canonical::read(line.as_bytes()).ok()?;
        let at = item["at"].as_i64()?;
        match item.get("event").map(Value::as_str) {
            Some(Some("began")) => Some(Line::Began(at)),
            Some(Some("ended")) => Some(Line::Ended(at)),
            Some(_) => None,
            None => {
                let found = |name: &str| Found { now: item[name]["now"].as_i64(), most: item[name]["most"].as_i64() };
                Some(Line::Looked(at, NAMES.map(found)))
            }
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Kept {
    newest: i64,
    highest: i64,
    /// When it was last seen.
    at: i64,
    /// Nobody looked for a while, and Linux does not know the highest value of that time.
    partly: bool,
}

/// What the whole record says.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Used {
    began: Option<i64>,
    ended: Option<i64>,
    looked: Option<i64>,
    values: [Option<Kept>; 4],
}

impl Used {
    /// A line that cannot be read counts as a moment when nobody looked.
    pub fn read(record: &str) -> Self {
        let mut used = Used::default();
        record.lines().filter_map(Line::read).for_each(|line| used.add(&line));
        used
    }

    pub fn ended(&self) -> bool {
        self.ended.is_some()
    }

    pub fn add(&mut self, line: &Line) {
        match line {
            Line::Began(at) => self.began = self.began.or(Some(*at)),
            Line::Ended(at) => self.ended = self.ended.or(Some(*at)),
            Line::Looked(at, seen) => {
                self.looked = Some(*at);
                for (kept, found) in self.values.iter_mut().zip(seen) {
                    let Some(newest) = found.now else {
                        continue;
                    };
                    let before = kept.map(|kept| kept.at).or(self.began);
                    let missed = !before.is_some_and(|before| watched(before, *at)) && found.most.is_none();
                    let highest =
                        [kept.map(|kept| kept.highest), found.most].into_iter().flatten().fold(newest, i64::max);
                    let partly = missed || kept.is_some_and(|kept| kept.partly);
                    *kept = Some(Kept { newest, highest, at: *at, partly });
                }
            }
        }
    }

    /// For an answer. What was never seen is missing. `partly` names each highest value that covers
    /// only a part of the run.
    pub fn write(&self, now: i64) -> Value {
        let mut item = Map::new();
        if let (Some(began), Some(ended)) = (self.began, self.ended) {
            item.insert("ms".to_owned(), (ended - began).max(0).into());
        }
        let until = self.ended.unwrap_or(now);
        let (mut newest, mut highest, mut partly) = (Map::new(), Map::new(), vec![]);
        for (name, kept) in NAMES.iter().zip(&self.values) {
            let Some(kept) = kept else {
                continue;
            };
            if Some(kept.at) == self.looked {
                newest.insert((*name).to_owned(), kept.newest.into());
            }
            highest.insert((*name).to_owned(), kept.highest.into());
            if kept.partly || !watched(kept.at.min(until), until) {
                partly.push(*name);
            }
        }
        if let Some(at) = self.looked.filter(|_| !newest.is_empty()) {
            newest.insert("time".to_owned(), moments::exact(at).into());
            item.insert("newest".to_owned(), newest.into());
        }
        if !highest.is_empty() {
            item.insert("highest".to_owned(), highest.into());
        }
        item.insert("partly".to_owned(), partly.into());
        item.into()
    }
}

/// A clock that went back shows nothing, so that does not count as watched either.
fn watched(from: i64, to: i64) -> bool {
    (0..=WATCHED).contains(&(to - from))
}
