//! What omniSupervisor needs from the container engine and from Linux. The tests put a stand-in here.
//!
//! Every call ends within a few seconds, with a fault when the engine gives no answer. A fault says
//! only that something went wrong. What was asked for may have happened anyway.

use serde_json::{Map, Value};

use crate::list::Attempt;
use crate::used::Seen;

pub type Fault = String;

/// What the container engine shows of one attempt.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Shown {
    /// There is no container.
    Nothing,
    /// The container is there and has never been started.
    Made,
    /// The container runs. In it a small program of ours waits, and the command has not begun.
    Waits,
    /// The command was let go, and it or something that it started still runs.
    Runs,
    /// The container ended, and the command was never let go.
    Dropped,
    /// The command was let go, and nothing of it runs any more.
    Ended {
        exit: Option<i64>,
        /// The memory limit ended at least one of its processes.
        memory: bool,
    },
}

impl Shown {
    /// Whether the engine shows that the command ran.
    pub fn ran(self) -> bool {
        matches!(self, Shown::Runs | Shown::Ended { .. })
    }
}

/// Something in the slot. `of` is missing when nobody can say which attempt it belongs to.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Left {
    pub of: Option<Attempt>,
    pub what: String,
}

/// What a command left when it ended by itself.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Output {
    /// The text of its output file, or why that cannot be used.
    pub text: Result<String, String>,
    /// The digest of what it printed. `None` when that was more than the engine keeps.
    pub log: Option<String>,
}

pub trait Engine: Sync {
    /// Makes a new container with the fixed set of limits, and starts nothing.
    fn make(&self, of: &Attempt, command: &Value, inputs: &Map<String, Value>) -> Result<(), Fault>;

    /// The first setting that the engine shows, or the first limit that Linux shows, that is not the
    /// one of the fixed set. Linux has the limits of a container only while it runs.
    fn differs(&self, of: &Attempt, command: &Value) -> Result<Option<String>, Fault>;

    /// Starts the container. The command waits in it.
    fn start(&self, of: &Attempt) -> Result<(), Fault>;

    /// Lets the command begin. This needs no answer from the container engine and takes no time.
    fn let_go(&self, of: &Attempt) -> Result<(), Fault>;

    fn show(&self, of: &Attempt) -> Result<Shown, Fault>;

    /// Ends the container with everything in it, also when the engine gives no answer. Afterwards
    /// nothing of it runs.
    fn kill(&self, of: &Attempt) -> Result<(), Fault>;

    /// The same for everything in the slot.
    fn kill_all(&self) -> Result<(), Fault>;

    /// Removes the container and its files. It is right when there are none.
    fn remove(&self, of: &Attempt) -> Result<(), Fault>;

    /// Every attempt that has a container.
    fn all(&self) -> Result<Vec<Attempt>, Fault>;

    /// What a look at the slot finds: containers, files and processes.
    fn left(&self) -> Result<Vec<Left>, Fault>;

    fn output(&self, of: &Attempt, command: &Value) -> Result<Output, Fault>;

    /// What the command uses now, from Linux alone. `None` when nothing of its container runs.
    fn measure(&self, of: &Attempt) -> Result<Option<Seen>, Fault>;

    /// Adds a line to the record of what the command uses. It has to outlive omniSupervisor.
    fn record(&self, of: &Attempt, line: &str) -> Result<(), Fault>;

    /// The whole record. Empty when there is none.
    fn recorded(&self, of: &Attempt) -> Result<String, Fault>;

    /// When the container ended, as the engine names it.
    fn ended(&self, of: &Attempt) -> Result<Option<i64>, Fault>;
}

/// The Linux around omniSupervisor.
pub trait Host: Sync {
    /// Milliseconds since the start of 1970.
    fn now(&self) -> i64;

    /// Names this start of Linux.
    fn linux(&self) -> String;

    /// Looks again at what may have changed. This comes about once a second.
    fn check(&self) {}

    /// Tries what has to be tried once after each start of Linux. This may take long.
    fn try_once(&self) {}

    /// What speaks against any work on this machine, such as a Windows folder.
    fn not_fit(&self) -> Vec<String>;
}
