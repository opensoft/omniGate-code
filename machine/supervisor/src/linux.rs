//! What Linux itself shows and does: its limits, the processes in a container and their end.
//!
//! The container engine runs under the job's account. So what matters is read from Linux too.

use std::collections::BTreeSet;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant};

use crate::engine::Fault;
use crate::life::sign;
use crate::sandbox::{self, GATE_AT, INPUT_AT, OUTPUT_AT};
use crate::used::Found;
use crate::windows::FOLDERS;

pub struct Linux {
    /// `/`, or a made-up one in a test.
    pub root: PathBuf,
    /// The number of the job's account.
    pub account: u32,
    /// Where the programs of Linux are that change a limit.
    pub programs: PathBuf,
    /// How long the processes of a container may take to be gone after they were ended.
    pub patience: Duration,
}

impl Linux {
    fn read(&self, path: &Path) -> Result<String, Fault> {
        fs::read_to_string(path)
            .map(|text| text.trim_end().to_owned())
            .map_err(|fault| format!("{}: {fault}", path.display()))
    }

    /// Names this start of Linux. In Windows several of them can share one kernel, so the first
    /// process counts too.
    pub fn start(&self) -> Result<String, Fault> {
        let kernel = self.read(&self.root.join("proc/sys/kernel/random/boot_id"))?;
        let first = self.read(&self.root.join("proc/1/stat"))?;
        // The name of a program stands in brackets and may hold spaces.
        let began = first.rsplit_once(") ").and_then(|(_, rest)| rest.split(' ').nth(19));
        let began = began.ok_or("the first process does not say when it began")?;
        Ok(format!("{kernel}-{began}"))
    }

    /// The group around everything that the job's account runs.
    fn fence(&self) -> PathBuf {
        self.root.join(format!("sys/fs/cgroup/user.slice/user-{}.slice", self.account))
    }

    /// The groups of all containers, each with the number that the engine gave it.
    pub fn containers(&self) -> Result<Vec<(String, PathBuf)>, Fault> {
        let (mut found, mut folders) = (Vec::new(), vec![self.fence()]);
        while let Some(folder) = folders.pop() {
            let entries = match fs::read_dir(&folder) {
                // It ended while this looked.
                Err(fault) if fault.kind() == io::ErrorKind::NotFound && folder != self.fence() => continue,
                entries => entries.map_err(|fault| format!("{}: {fault}", folder.display()))?,
            };
            for entry in entries.flatten().filter(|entry| entry.file_type().is_ok_and(|kind| kind.is_dir())) {
                let name = entry.file_name().to_string_lossy().into_owned();
                match name.strip_prefix("docker-").and_then(|name| name.strip_suffix(".scope")) {
                    Some(id) => found.push((id.to_owned(), entry.path())),
                    None => folders.push(entry.path()),
                }
            }
        }
        Ok(found)
    }

    fn container(&self, id: &str) -> Result<Option<PathBuf>, Fault> {
        Ok(self.containers()?.into_iter().find(|(found, _)| found == id).map(|(_, path)| path))
    }

    /// The containers that still have a process. Linux removes an empty group a little later.
    pub fn busy(&self) -> Result<Vec<String>, Fault> {
        let mut busy = Vec::new();
        for (id, group) in self.containers()? {
            match fs::read_to_string(group.join("cgroup.events")) {
                Err(fault) if gone(&fault) => {}
                Ok(events) if empty(&events) => {}
                _ => busy.push(id),
            }
        }
        Ok(busy)
    }

    /// Ends every process of a container, without the engine. It is right when there is none.
    pub fn end(&self, id: &str) -> Result<(), Fault> {
        match self.container(id)? {
            Some(group) => self.end_group(&group),
            None => Ok(()),
        }
    }

    pub fn end_all(&self) -> Result<(), Fault> {
        let groups = self.containers()?;
        // Each one gets its turn, whatever went wrong with another one.
        groups.iter().map(|(_, group)| self.end_group(group)).fold(Ok(()), Result::and)
    }

    fn end_group(&self, group: &Path) -> Result<(), Fault> {
        match fs::write(group.join("cgroup.kill"), "1") {
            Err(fault) if !gone(&fault) => return Err(format!("a container cannot be ended: {fault}")),
            _ => {}
        }
        let until = Instant::now() + self.patience;
        loop {
            sign();
            match fs::read_to_string(group.join("cgroup.events")) {
                Err(fault) if gone(&fault) => return Ok(()),
                Ok(events) if empty(&events) => return Ok(()),
                _ if Instant::now() > until => {
                    return Err("a container still has processes after they were ended".into());
                }
                _ => thread::sleep(Duration::from_millis(5)),
            }
        }
    }

    /// Processor time in milliseconds, memory in bytes and the number of processes of a container.
    /// `None` when nothing in it runs. What Linux does not show is left out.
    pub fn uses(&self, id: &str) -> Result<Option<[Found; 3]>, Fault> {
        let Some(group) = self.container(id)? else {
            return Ok(None);
        };
        let read = |name: &str| fs::read_to_string(group.join(name)).ok();
        if read("cgroup.events").is_none_or(|events| empty(&events)) {
            return Ok(None);
        }
        let number = |name: &str| read(name)?.trim().parse().ok();
        let micros = read("cpu.stat")
            .and_then(|text| text.lines().find_map(|line| line.strip_prefix("usage_usec "))?.parse::<i64>().ok());
        // This one only grows, so the newest is the highest.
        let processor = micros.map(|micros| micros / 1000);
        Ok(Some([
            Found { now: processor, most: processor },
            Found { now: number("memory.current"), most: number("memory.peak") },
            Found { now: number("pids.current"), most: number("pids.peak") },
        ]))
    }

    /// How many processes of the job's account the memory limit has ended since Linux started.
    pub fn out_of_memory(&self) -> Result<u64, Fault> {
        let events = self.read(&self.fence().join("memory.events"))?;
        let count = events.lines().find_map(|line| line.strip_prefix("oom_kill "));
        count
            .and_then(|count| count.parse().ok())
            .ok_or_else(|| "Linux does not count what the memory limit ended".into())
    }

    /// Puts the fixed limits around the job's account and gives the outputs a file system of their
    /// own. Then it reads both back, because a program can end well and change nothing.
    ///
    /// The engine sees that file system only when it was there before the engine started.
    pub fn set(&self, outputs: &Path) -> Result<(), Fault> {
        let slice = format!("user-{}.slice", self.account);
        let limits = [
            format!("CPUQuota={}%", sandbox::FENCE_PROCESSORS),
            format!("MemoryMax={}", sandbox::FENCE_MEMORY),
            "MemorySwapMax=0".to_owned(),
            format!("TasksMax={}", sandbox::FENCE_PROCESSES),
        ];
        // Only until Linux ends, so that nothing of it stays behind.
        self.run(
            Command::new(self.programs.join("systemctl")).args(["set-property", "--runtime", &slice]).args(limits),
        )?;
        if self.output_differs(outputs)?.is_some() {
            let size = format!("size={}k,nr_inodes={}", sandbox::OUTPUT >> 10, sandbox::FILES);
            let options = format!("{size},mode=0711,nosuid,nodev,noexec");
            let mut mount = Command::new(self.programs.join("mount"));
            self.run(mount.args(["-t", "tmpfs", "-o", &options, "omnigate-outputs"]).arg(outputs))?;
        }
        match self.fence_differs()?.or(self.output_differs(outputs)?) {
            Some(differs) => Err(format!("a limit was set and is not there: {differs}")),
            None => Ok(()),
        }
    }

    fn run(&self, command: &mut Command) -> Result<(), Fault> {
        let name = command.get_program().to_string_lossy().into_owned();
        let done = command.output().map_err(|fault| format!("{name}: {fault}"))?;
        if done.status.success() {
            return Ok(());
        }
        Err(format!("{name} failed: {}", String::from_utf8_lossy(&done.stderr).trim_end()))
    }

    /// The first limit around the job's account that is not the fixed one.
    pub fn fence_differs(&self) -> Result<Option<String>, Fault> {
        let processors = format!("{} 100000", sandbox::FENCE_PROCESSORS * 1000);
        let limits = [
            ("cpu.max", processors),
            ("memory.max", sandbox::FENCE_MEMORY.to_string()),
            ("memory.swap.max", "0".to_owned()),
            ("pids.max", sandbox::FENCE_PROCESSES.to_string()),
        ];
        Ok(self.limits(&self.fence(), &limits)?.map(|found| format!("around the job's account {found}")))
    }

    fn limits(&self, group: &Path, limits: &[(&str, String)]) -> Result<Option<String>, Fault> {
        for (name, right) in limits {
            let found = self.read(&group.join(name))?;
            if found != *right {
                return Ok(Some(format!("{name} is {found}")));
            }
        }
        Ok(None)
    }

    /// The first thing about a running container that is not as it has to be, from Linux alone.
    pub fn container_differs(&self, id: &str) -> Result<Option<String>, Fault> {
        let Some(group) = self.container(id)? else {
            return Ok(Some("Linux has no group for the container".to_owned()));
        };
        let limits = [
            ("cpu.max", format!("{} 100000", sandbox::PROCESSORS / 10_000)),
            ("memory.max", sandbox::MEMORY.to_string()),
            ("memory.swap.max", "0".to_owned()),
            ("pids.max", sandbox::PROCESSES.to_string()),
        ];
        if let Some(found) = self.limits(&group, &limits)? {
            return Ok(Some(found));
        }
        let processes = self.read(&group.join("cgroup.procs"))?;
        let mut processes = processes.lines();
        let (Some(waiting), None) = (processes.next(), processes.next()) else {
            return Ok(Some("another number of processes than one waits in the container".to_owned()));
        };
        let process = self.root.join("proc").join(waiting);
        let rights = self.rights(&self.read(&process.join("status"))?);
        let found = rights.or(network(&self.read(&process.join("net/dev"))?));
        Ok(found.or(places(&self.read(&process.join("mountinfo"))?)))
    }

    fn rights(&self, status: &str) -> Option<String> {
        let value = |name: &str| status.lines().find_map(|line| line.strip_prefix(name)?.strip_prefix(":\t"));
        for (name, right) in [("NoNewPrivs", "1"), ("Seccomp", "2")] {
            if value(name) != Some(right) {
                return Some(format!("{name} is {}", value(name).unwrap_or("missing")));
            }
        }
        for name in ["CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"] {
            if !value(name).is_some_and(|rights| !rights.is_empty() && rights.bytes().all(|digit| digit == b'0')) {
                return Some(format!("{name} is {}", value(name).unwrap_or("missing")));
            }
        }
        for name in ["Uid", "Gid"] {
            let numbers: Option<Vec<u32>> =
                value(name).and_then(|all| all.split('\t').map(|one| one.parse().ok()).collect());
            let plain = |numbers: &Vec<u32>| numbers.iter().all(|number| *number != 0 && *number != self.account);
            if !numbers.is_some_and(|numbers| numbers.len() == 4 && plain(&numbers)) {
                return Some(format!("{name} is {}", value(name).unwrap_or("missing")));
            }
        }
        None
    }

    /// The first folder of Windows that Linux has.
    pub fn windows_folder(&self) -> Result<Option<String>, Fault> {
        let mounts = self.read(&self.root.join("proc/self/mountinfo"))?;
        for line in mounts.lines() {
            match Place::read(line) {
                Some(place) if !FOLDERS.contains(&place.kind) => {}
                Some(place) => return Ok(Some(format!("Linux has a folder of Windows at {}", place.at))),
                None => return Ok(Some("Linux describes a folder in a way that nobody here knows".to_owned())),
            }
        }
        Ok(None)
    }

    /// Whether the folder for outputs is the file system of its own that limits them.
    pub fn output_differs(&self, folder: &Path) -> Result<Option<String>, Fault> {
        let mounts = self.read(&self.root.join("proc/self/mountinfo"))?;
        let place = folder.to_string_lossy();
        // The last one that was put there is the one that counts.
        let found = mounts.lines().filter_map(Place::read).rfind(|found| found.at == place);
        Ok(match found {
            Some(found) if found.limited() => None,
            _ => Some("the folder for outputs has no limit".to_owned()),
        })
    }
}

/// The group ended while this looked at it.
fn gone(fault: &io::Error) -> bool {
    matches!(fault.raw_os_error(), Some(libc::ENOENT | libc::ENODEV))
}

fn empty(events: &str) -> bool {
    events.lines().any(|line| line == "populated 0")
}

/// Only the way to itself.
fn network(devices: &str) -> Option<String> {
    let names: Vec<_> = devices.lines().skip(2).filter_map(|line| Some(line.split_once(':')?.0.trim())).collect();
    if names == ["lo"] { None } else { Some(format!("its network has {}", names.join(" and "))) }
}

/// One line of what Linux calls mount information.
struct Place<'a> {
    from: &'a str,
    at: &'a str,
    writable: bool,
    kind: &'a str,
    options: &'a str,
}

impl<'a> Place<'a> {
    fn read(line: &'a str) -> Option<Self> {
        let (here, there) = line.split_once(" - ")?;
        let here: Vec<_> = here.split(' ').collect();
        let [kind, _, options] = there.splitn(3, ' ').collect::<Vec<_>>()[..] else {
            return None;
        };
        let writable = !here.get(5)?.split(',').any(|option| option == "ro");
        Some(Place { from: here[3], at: here[4], writable, kind, options })
    }

    /// The file system for outputs, with its size and its number of files.
    fn limited(&self) -> bool {
        let has = |right: String| self.options.split(',').any(|option| option == right);
        self.kind == "tmpfs"
            && has(format!("size={}k", sandbox::OUTPUT >> 10))
            && has(format!("nr_inodes={}", sandbox::FILES))
    }
}

/// The first place in the container that must not be there, or that must not be writable.
fn places(mounts: &str) -> Option<String> {
    let mut missing = BTreeSet::from(["/", INPUT_AT, OUTPUT_AT, GATE_AT]);
    for line in mounts.lines() {
        let Some(place) = Place::read(line) else {
            return Some("Linux describes a folder in a way that nobody here knows".to_owned());
        };
        missing.remove(place.at);
        let right = match place.at {
            "/" | INPUT_AT | GATE_AT | "/sys" | "/sys/fs/cgroup" => !place.writable,
            "/etc/hostname" | "/etc/hosts" | "/etc/resolv.conf" => !place.writable,
            OUTPUT_AT => place.limited(),
            "/proc" => place.kind == "proc",
            "/dev" => place.kind == "tmpfs",
            "/dev/pts" => place.kind == "devpts",
            "/dev/mqueue" => place.kind == "mqueue",
            // What the engine hides lies under an empty folder or under the device that is always empty.
            at if at.starts_with("/proc/") || at.starts_with("/sys/") => {
                !place.writable || place.from == "/null" && place.kind == "tmpfs"
            }
            _ => false,
        };
        if !right {
            let how = if place.writable { "writable" } else { "read-only" };
            return Some(format!("it has {} at {}, {how}", place.kind, place.at));
        }
    }
    missing.first().map(|place| format!("it has nothing at {place}"))
}
