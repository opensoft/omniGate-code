//! omniObserver counts the starts of containers beside the container engine, in the combination test.
//!
//! It shares no code with omniSupervisor, so one mistake cannot spoil both counts. Each event is on
//! the disk before the next one is read. When the engine or this program was away, the engine's own
//! memory of its newest events fills the gap, and the file says when that may not have been enough.

use std::collections::BTreeSet;
use std::fs::{File, OpenOptions};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

/// As many of its newest events, of every kind, does the engine keep in its memory.
const KEPT: usize = 256;

/// The version of the interface that these questions were written for.
const EVENTS: &str = "/v1.52/events?since=0";

/// Only the starts of containers, as the engine wants to have that written.
const STARTS: &str = "&filters=%7B%22event%22%3A%5B%22start%22%5D%2C%22type%22%3A%5B%22container%22%5D%7D";

/// How long to wait when nobody answers. The engine may start its first container right away.
const PAUSE: Duration = Duration::from_millis(20);

/// The file with one line for each event.
struct Lines {
    file: File,
    /// The moment and the container of every start that is in the file.
    known: BTreeSet<(i64, String)>,
    /// The newest moment that the file knows, in the clock of the engine.
    newest: i64,
}

impl Lines {
    fn open(path: &Path) -> io::Result<Self> {
        let mut file = OpenOptions::new().read(true).append(true).create(true).mode(0o600).open(path)?;
        File::open(path.parent().ok_or(io::ErrorKind::InvalidInput)?)?.sync_all()?;
        let mut raw = Vec::new();
        file.read_to_end(&mut raw)?;
        if raw.last().is_some_and(|last| *last != b'\n') {
            // The power failed in the middle of a line. It counts for nothing, and the next one is whole.
            file.write_all(b"\n")?;
        }
        let mut lines = Lines { file, known: BTreeSet::new(), newest: 0 };
        for line in raw.split(|byte| *byte == b'\n') {
            let line: Value = serde_json::from_slice(line).unwrap_or_default();
            lines.newest = lines.newest.max(line["time_nano"].as_i64().unwrap_or_default());
            lines.known.extend(key(&line));
        }
        Ok(lines)
    }

    /// Afterwards the line is on the disk.
    fn add(&mut self, mut line: Value) -> io::Result<()> {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |since| since.as_millis() as i64);
        line["seen_ms"] = now.into();
        self.file.write_all(format!("{line}\n").as_bytes())?;
        self.file.sync_data()
    }

    /// A start counts once, however often the engine tells of it.
    fn start(&mut self, event: &Value) -> io::Result<()> {
        let attributes = &event["Actor"]["Attributes"];
        let line = json!({
            "event": "start", "time_nano": event["timeNano"], "container": event["Actor"]["ID"],
            "job": attributes["omnigate.job"], "number": attributes["omnigate.number"],
        });
        let Some(key) = key(&line) else {
            return self.add(json!({"event": "not readable", "what": event.to_string()}));
        };
        self.newest = self.newest.max(key.0);
        if self.known.insert(key) { self.add(line) } else { Ok(()) }
    }
}

fn key(line: &Value) -> Option<(i64, String)> {
    (line["event"] == "start").then_some(())?;
    Some((line["time_nano"].as_i64()?, line["container"].as_str()?.to_owned()))
}

/// Asks for events and gives the answer after its head.
fn ask(socket: &Path, path: &str) -> io::Result<BufReader<UnixStream>> {
    let mut stream = UnixStream::connect(socket)?;
    // In version 1.0 an answer never comes in pieces with a length of their own.
    write!(stream, "GET {path} HTTP/1.0\r\nHost: engine\r\n\r\n")?;
    let mut answer = BufReader::new(stream);
    let mut line = String::new();
    answer.read_line(&mut line)?;
    if line.split(' ').nth(1) != Some("200") {
        return Err(io::Error::other(format!("the container engine answers {}", line.trim())));
    }
    while !matches!(line.as_str(), "\r\n" | "") {
        line.clear();
        answer.read_line(&mut line)?;
    }
    Ok(answer)
}

/// Whether the engine still remembers everything since the newest line of the file.
fn whole(socket: &Path, newest: i64) -> io::Result<bool> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |since| since.as_secs());
    let events: Vec<_> = ask(socket, &format!("{EVENTS}&until={now}"))?.lines().collect::<Result<_, _>>()?;
    let first: Value = events.first().and_then(|line| serde_json::from_str(line).ok()).unwrap_or_default();
    Ok(events.len() < KEPT || first["timeNano"].as_i64().is_some_and(|first| first <= newest))
}

/// Follows the engine for ever, through each of its restarts. It ends only when the disk fails.
pub fn watch(socket: &Path, path: &Path) -> io::Result<()> {
    let mut lines = Lines::open(path)?;
    loop {
        if let Ok(whole) = whole(socket, lines.newest)
            && let Ok(mut events) = ask(socket, &format!("{EVENTS}{STARTS}"))
        {
            lines.add(json!({"event": "watching", "whole": whole}))?;
            let mut line = String::new();
            // Half a line at the end is told again after the next connection.
            while events.read_line(&mut line).is_ok() && line.ends_with('\n') {
                lines.start(&serde_json::from_str(&line).unwrap_or(Value::String(line.trim().to_owned())))?;
                line.clear();
            }
            lines.add(json!({"event": "away"}))?;
        }
        thread::sleep(PAUSE);
    }
}
