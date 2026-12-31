//! omniSupervisor as a system service: its places, its parts, and its sign of life to Linux.

use std::env;
use std::os::linux::net::SocketAddrExt;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::net::{SocketAddr, UnixDatagram, UnixListener};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::docker::Docker;
use crate::door;
use crate::engine::{Engine, Fault, Host};
use crate::life::sign;
use crate::linux::Linux;
use crate::list::{Disk, File};
use crate::orders::Supervisor;
use crate::real::Real;
use crate::slot::Slot;
use crate::windows::Windows;

/// A part that is silent for this long is stuck.
pub const SILENT: Duration = Duration::from_secs(30);

/// How often each part looks.
const ROUND: Duration = Duration::from_secs(1);

/// How long omniSupervisor waits before it tries again to set a limit.
const AGAIN: Duration = Duration::from_secs(30);

/// Where everything is on a machine.
pub struct Places {
    pub root: PathBuf,
    pub programs: PathBuf,
    /// Only omniSupervisor changes something in here.
    pub base: PathBuf,
    pub door: PathBuf,
    pub engine: PathBuf,
    /// The number of the job's account.
    pub account: u32,
}

impl Places {
    pub fn usual(account: u32) -> Self {
        Places {
            root: "/".into(),
            programs: "/usr/bin".into(),
            base: "/var/lib/omnisupervisor".into(),
            door: "/run/omnisupervisor".into(),
            engine: format!("/run/user/{account}/docker.sock").into(),
            account,
        }
    }

    pub fn list(&self) -> File {
        File(self.base.join("list"))
    }

    fn linux(&self) -> Linux {
        let (root, programs) = (self.root.clone(), self.programs.clone());
        Linux { root, account: self.account, programs, patience: Duration::from_secs(5) }
    }

    fn windows(&self) -> Windows {
        Windows::new(self.base.clone(), Duration::from_secs(60))
    }

    fn slot(&self) -> Result<Slot, Fault> {
        let waiting = env::current_exe().map_err(|fault| format!("this program does not find itself: {fault}"))?;
        Ok(Slot { attempts: self.base.join("attempts"), outputs: self.base.join("outputs"), waiting })
    }

    /// Everything that omniSupervisor needs, with the limits around the job's account in force.
    pub fn program(&self) -> Result<Supervisor<Real, Machine, File>, Fault> {
        let slot = self.slot()?;
        slot.set_up()?;
        let machine = Machine::new(self.linux(), slot.outputs.clone(), self.windows())?;
        machine.check();
        let docker = Docker { socket: self.engine.clone(), patience: Duration::from_secs(8) };
        Ok(Supervisor::new(Real { docker, linux: self.linux(), slot }, machine, self.list()))
    }

    /// Once for each machine: the folders, a harmless Windows program and an empty list. A machine that
    /// lost its list must not get a new one by itself, because that would allow a second start.
    pub fn set_up(&self, harmless: &Path) -> Result<(), Fault> {
        self.slot()?.set_up()?;
        self.windows().set_up(harmless)?;
        self.list().set_up().map_err(|fault| format!("the list of attempts cannot be made: {fault}"))
    }
}

/// The clock and the state of the real machine.
pub struct Machine {
    linux: Linux,
    outputs: PathBuf,
    name: String,
    limits: Mutex<Limits>,
    windows: Windows,
}

#[derive(Default)]
struct Limits {
    trouble: Option<String>,
    set: Option<Instant>,
    /// A folder of Windows that is there now.
    folder: Option<String>,
}

impl Machine {
    pub fn new(linux: Linux, outputs: PathBuf, windows: Windows) -> Result<Self, Fault> {
        let name = linux.start()?;
        Ok(Machine { linux, outputs, name, limits: Mutex::default(), windows })
    }

    fn limits(&self) -> MutexGuard<'_, Limits> {
        self.limits.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Host for Machine {
    fn now(&self) -> i64 {
        // Before 1970 no permit is valid anyway.
        SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |since| since.as_millis() as i64)
    }

    fn linux(&self) -> String {
        self.name.clone()
    }

    fn check(&self) {
        let differs = || Ok(self.linux.fence_differs()?.or(self.linux.output_differs(&self.outputs)?));
        let mut trouble = differs().unwrap_or_else(Some);
        let due = self.limits().set.is_none_or(|set| set.elapsed() >= AGAIN);
        if trouble.is_some() && due {
            trouble = self.linux.set(&self.outputs).err();
            self.limits().set = Some(Instant::now());
        }
        let folder = self.linux.windows_folder().unwrap_or_else(Some);
        let mut limits = self.limits();
        (limits.trouble, limits.folder) = (trouble, folder);
    }

    fn try_once(&self) {
        self.windows.look(&self.name);
    }

    fn not_fit(&self) -> Vec<String> {
        let limits = self.limits();
        [limits.trouble.clone(), limits.folder.clone(), self.windows.problem()].into_iter().flatten().collect()
    }
}

/// Everything that omniSupervisor does from its start to its end.
///
/// `alive` is called again and again while each part gives its sign. `stuck` gets the name of a part
/// that was silent for too long, and has to end the program.
pub fn run<E: Engine, H: Host + Sync, D: Disk + Send>(
    program: &Supervisor<E, H, D>,
    listener: &UnixListener,
    silent: Duration,
    alive: &(impl Fn() + Sync),
    stuck: &(impl Fn(&str) + Sync),
) {
    thread::scope(|scope| {
        scope.spawn(move || {
            loop {
                match program.life.most_silent() {
                    Some((name, since)) if since >= silent => stuck(name),
                    _ => alive(),
                }
                thread::sleep(ROUND.min(silent / 4));
            }
        });
        scope.spawn(move || {
            let _part = program.life.part("the part that measures");
            loop {
                sign();
                thread::sleep(program.measure());
            }
        });
        scope.spawn(move || {
            let _part = program.life.part("the try to start a Windows program");
            program.try_once();
        });
        {
            // Before the first order, whatever ran on has to be known.
            let _part = program.life.part("the first look");
            program.watch();
        }
        scope.spawn(move || {
            let _part = program.life.part("the part that looks");
            loop {
                sign();
                program.watch();
                thread::sleep(ROUND);
            }
        });
        let _part = program.life.part("the part that takes orders");
        door::serve(listener, &|raw| program.carry_out(raw));
    });
}

/// Tells the service manager of Linux how this program is. Without one it does nothing.
pub fn tell(manager: Option<&Path>, what: &str) {
    let Some(manager) = manager else {
        return;
    };
    let raw = manager.as_os_str().as_bytes();
    let address = match raw.strip_prefix(b"@") {
        Some(name) => SocketAddr::from_abstract_name(name),
        None => SocketAddr::from_pathname(manager),
    };
    // Nobody can be told when this fails. The service manager then starts this program again.
    let _ = address.and_then(|address| UnixDatagram::unbound()?.send_to_addr(what.as_bytes(), &address));
}
