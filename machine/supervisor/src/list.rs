//! omniSupervisor's own list of attempts, and how it gets onto the disk.
//!
//! The line for a start is on the disk before the start. So after any interruption the list may say
//! that a command could have begun when it did not, and never the other way round.

use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::PathBuf;

use messages::formats::{Format, problem};
use messages::{canonical, moments};
use serde_json::{Map, Value, json};

const VERSION: &str = "provisional.omnigate.supervisor-list.1";

/// One attempt of one job.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct Attempt {
    pub job: String,
    pub number: i64,
}

impl Attempt {
    /// From a message that fits its format.
    pub(crate) fn read(item: &Value) -> Option<Self> {
        Some(Attempt { job: item["job"].as_str()?.to_owned(), number: item["number"].as_i64()? })
    }
}

impl std::fmt::Display for Attempt {
    fn fmt(&self, to: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(to, "attempt {} of {}", self.number, self.job)
    }
}

macro_rules! words {
    ($($(#[$about:meta])* $name:ident { $($(#[$each:meta])* $value:ident $word:literal),* })*) => {$(
        $(#[$about])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq)]
        pub enum $name { $($(#[$each])* $value),* }

        impl $name {
            pub fn word(self) -> &'static str {
                match self { $($name::$value => $word),* }
            }

            fn read(item: &Value) -> Option<Self> {
                match item.as_str()? { $($word => Some($name::$value),)* _ => None }
            }
        }
    )*};
}

words! {
    /// How far an attempt has come. It never goes back.
    State { Preparing "preparing", Prepared "prepared", Started "started", Closed "closed" }

    /// Whether the command began.
    Begin {
        No "no",
        /// The line for the start is written. Nothing has shown yet whether the command began.
        Ordered "ordered",
        /// The container engine showed that it began.
        Seen "seen"
    }

    /// What ended a command.
    By {
        Itself "the command itself",
        Memory "the memory limit",
        /// Also when no time to stop is known.
        Time "its time to stop",
        Order "an order",
        Linux "the end of Linux",
        Unfinished "an unfinished start",
        NotKnown "not known"
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct End {
    pub by: By,
    pub exit: Option<i64>,
}

impl End {
    pub(crate) fn write(&self) -> Value {
        let mut item = json!({"by": self.by.word()});
        if let Some(exit) = self.exit {
            item["exit"] = exit.into();
        }
        item
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Entry {
    pub of: Attempt,
    pub state: State,
    /// The start of Linux in which it was prepared.
    pub linux: Option<String>,
    pub command: Option<Value>,
    /// In milliseconds, always a whole second.
    pub stop_at: Option<i64>,
    pub begin: Begin,
    /// Why omniSupervisor stops the command. The first reason stays.
    pub stopping: Option<By>,
    pub end: Option<End>,
    /// What the command used, once the record of that was removed with its container.
    pub used: Option<Value>,
}

impl Entry {
    pub fn new(of: Attempt, state: State) -> Self {
        let (linux, command, stop_at, stopping, end, used) = (None, None, None, None, None, None);
        Entry { of, state, linux, command, stop_at, begin: Begin::No, stopping, end, used }
    }

    fn write(&self) -> Value {
        let mut item = Map::new();
        let mut put = |name: &str, value: Option<Value>| value.map(|value| item.insert(name.to_owned(), value));
        put("job", Some(self.of.job.as_str().into()));
        put("number", Some(self.of.number.into()));
        put("state", Some(self.state.word().into()));
        put("linux", self.linux.as_deref().map(Value::from));
        put("command", self.command.clone());
        put("stop_at", self.stop_at.map(|moment| moments::seconds(moment).into()));
        put("begin", Some(self.begin.word().into()));
        put("stopping", self.stopping.map(|by| by.word().into()));
        put("end", self.end.as_ref().map(End::write));
        put("used", self.used.clone());
        item.into()
    }

    fn read(item: &Value) -> Option<Self> {
        let end = |item: &Value| Some(End { by: By::read(&item["by"])?, exit: item["exit"].as_i64() });
        Some(Entry {
            of: Attempt::read(item)?,
            state: State::read(&item["state"])?,
            linux: item["linux"].as_str().map(str::to_owned),
            command: item.get("command").cloned(),
            stop_at: item["stop_at"].as_str().and_then(moments::read),
            begin: Begin::read(&item["begin"])?,
            stopping: By::read(&item["stopping"]),
            end: match item.get("end") {
                Some(item) => Some(end(item)?),
                None => None,
            },
            used: item.get("used").cloned(),
        })
    }
}

/// The bytes of the whole list.
pub fn write(entries: &[Entry]) -> Result<Vec<u8>, String> {
    let attempts = Value::from(entries.iter().map(Entry::write).collect::<Vec<_>>());
    let digest = canonical::digest_of(&attempts).map_err(|fault| fault.0)?;
    let list = json!({"version": VERSION, "attempts": attempts, "digest": digest});
    if let Some(fault) = problem(Format::SupervisorList, &list) {
        return Err(format!("{}: {}", fault.at, fault.why));
    }
    canonical::write(&list).map_err(|fault| fault.0.to_owned())
}

/// Reads a list, or says why it does not count. One changed letter is enough for that.
pub fn read(raw: &[u8]) -> Result<Vec<Entry>, String> {
    let list = canonical::read(raw).map_err(|fault| fault.0)?;
    if let Some(fault) = problem(Format::SupervisorList, &list) {
        return Err(format!("{}: {}", fault.at, fault.why));
    }
    if canonical::digest_of(&list["attempts"]).ok().as_deref() != list["digest"].as_str() {
        return Err("its digest is another one".to_owned());
    }
    let entries =
        list["attempts"].as_array().and_then(|items| items.iter().map(Entry::read).collect::<Option<Vec<_>>>());
    let entries = entries.ok_or("an attempt in it cannot be read")?;
    if (1..entries.len()).any(|n| entries[..n].iter().any(|entry| entry.of == entries[n].of)) {
        return Err("it names one attempt twice".to_owned());
    }
    Ok(entries)
}

/// Where the list lies.
pub trait Disk: Send {
    fn read(&self) -> io::Result<Vec<u8>>;

    /// Afterwards the new list is on the disk as a whole, also when the power fails. After an error
    /// either the old one or the new one is there.
    fn write(&mut self, raw: &[u8]) -> io::Result<()>;
}

/// The list as one file that only its owner may open.
pub struct File(pub PathBuf);

impl File {
    /// The first list, when omniSupervisor is set up. Later a missing list counts as unreadable,
    /// because it could have named an attempt.
    pub fn set_up(&mut self) -> Result<(), String> {
        if self.0.symlink_metadata().is_ok() {
            return Err("there is a list already".to_owned());
        }
        self.write(&write(&[])?).map_err(|fault| fault.to_string())
    }
}

impl Disk for File {
    fn read(&self) -> io::Result<Vec<u8>> {
        fs::read(&self.0)
    }

    fn write(&mut self, raw: &[u8]) -> io::Result<()> {
        let folder = self.0.parent().ok_or(io::ErrorKind::InvalidInput)?;
        let new = self.0.with_extension("new");
        // What an interruption left there was never the list.
        match fs::remove_file(&new) {
            Err(fault) if fault.kind() != io::ErrorKind::NotFound => return Err(fault),
            _ => {}
        }
        let mut file = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&new)?;
        file.write_all(raw)?;
        file.sync_all()?;
        fs::rename(&new, &self.0)?;
        fs::File::open(folder)?.sync_all()
    }
}
