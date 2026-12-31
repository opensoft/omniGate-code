//! A stand-in that speaks the language of the container engine, with a made-up Linux beside it. What
//! it answers was recorded from Docker, see `recorded/README.md`.

use std::fs;
use std::io::{Read, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use messages::{canonical, moments};
use serde_json::{Value, json};
use supervisor::docker::Docker;
use supervisor::engine::Host;
use supervisor::linux::Linux;
use supervisor::orders::Supervisor;
use supervisor::real::Real;
use supervisor::service::Places;
use supervisor::slot::Slot;

use crate::files::Folder;
use crate::world::{job, named, prepare};

pub const ID: &str = "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1";
pub const ACCOUNT: u32 = 1500;

pub fn recorded(name: &str) -> Value {
    serde_json::from_str(&text(name)).unwrap()
}

pub fn text(name: &str) -> String {
    fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/alone/recorded").join(name)).unwrap()
}

/// What the command does once it was let go. It gets its output folder and gives its exit code.
pub type Work = fn(&Path) -> Option<i64>;

#[derive(Default)]
pub struct State {
    /// What the engine was asked to create, with the name.
    pub made: Option<(String, Value)>,
    pub status: &'static str,
    pub exit: i64,
    pub starts: usize,
    pub runs: usize,
    pub printed: Vec<u8>,
    pub warning: Option<&'static str>,
    /// The engine takes a question and never answers.
    pub silent: bool,
    /// What the engine shows in another way than it was recorded, by its place.
    pub change: Option<(&'static str, Value)>,
    /// Containers that nobody here has made.
    pub strangers: Vec<Value>,
    pub work: Option<Work>,
}

pub struct Daemon {
    pub folder: Folder,
    pub is: Arc<Mutex<State>>,
}

impl Daemon {
    pub fn new(name: &str) -> Self {
        let folder = Folder::new(name);
        let base = folder.0.clone();
        for path in ["attempts", "outputs", "root/proc/1", "root/proc/self", "root/proc/sys/kernel/random"] {
            fs::create_dir_all(base.join(path)).unwrap();
        }
        fs::write(base.join("program"), "our program").unwrap();
        let root = base.join("root");
        fs::write(root.join("proc/1/stat"), format!("1 (sys) temd) S {}684 0\n", "0 ".repeat(18))).unwrap();
        fs::write(root.join("proc/sys/kernel/random/boot_id"), "boot\n").unwrap();
        let place = base.join("outputs");
        let mounts = format!(
            "36 25 0:33 / {} rw,nosuid,nodev,noexec - tmpfs out rw,size=16384k,nr_inodes=1024\n",
            place.display()
        );
        fs::write(root.join("proc/self/mountinfo"), mounts).unwrap();
        let daemon = Daemon { folder, is: Arc::default() };
        let fence = daemon.fence();
        fs::create_dir_all(&fence).unwrap();
        for (name, limit) in
            [("cpu.max", "150000 100000"), ("memory.max", "1610612736"), ("memory.swap.max", "0"), ("pids.max", "400")]
        {
            fs::write(fence.join(name), format!("{limit}\n")).unwrap();
        }
        daemon.ended_by_memory(3);
        daemon.is().work = Some(|_| Some(0));
        let listener = UnixListener::bind(base.join("engine")).unwrap();
        let is = daemon.is.clone();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let (is, base) = (is.clone(), base.clone());
                thread::spawn(move || one(stream.unwrap(), &is, &base));
            }
        });
        daemon
    }

    pub fn is(&self) -> MutexGuard<'_, State> {
        self.is.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub fn path(&self, name: &str) -> PathBuf {
        self.folder.0.join(name)
    }

    pub fn fence(&self) -> PathBuf {
        self.path(&format!("root/sys/fs/cgroup/user.slice/user-{ACCOUNT}.slice"))
    }

    /// The group of the container, where the engine of the trial put it.
    pub fn group(&self) -> PathBuf {
        group(&self.folder.0)
    }

    pub fn ended_by_memory(&self, count: usize) {
        fs::write(self.fence().join("memory.events"), format!("low 0\nmax 9\noom 2\noom_kill {count}\n")).unwrap();
    }

    pub fn real(&self) -> Real {
        let patience = Duration::from_millis(400);
        Real {
            docker: Docker { socket: self.path("engine"), patience },
            linux: Linux { root: self.path("root"), account: ACCOUNT, programs: self.path("programs"), patience },
            slot: Slot {
                attempts: self.path("attempts"),
                outputs: self.path("outputs"),
                waiting: self.path("program"),
            },
        }
    }
}

/// A clock that stands still at noon, on a machine that is fit.
pub struct Noon;

impl Host for Noon {
    fn now(&self) -> i64 {
        crate::world::NOON
    }

    fn linux(&self) -> String {
        "start-1".to_owned()
    }

    fn not_fit(&self) -> Vec<String> {
        vec![]
    }
}

fn group(base: &Path) -> PathBuf {
    let own = format!("user@{ACCOUNT}.service/user.slice/docker-{ID}.scope");
    base.join(format!("root/sys/fs/cgroup/user.slice/user-{ACCOUNT}.slice")).join(own)
}

/// The process that waits in the container, as Linux shows it.
pub fn waits(base: &Path) {
    let (group, process) = (group(base), base.join("root/proc/4711"));
    fs::create_dir_all(&group).unwrap();
    fs::create_dir_all(process.join("net")).unwrap();
    for (name, value) in [
        ("cpu.max", "100000 100000\n"),
        ("memory.max", "536870912\n"),
        ("memory.swap.max", "0\n"),
        ("pids.max", "64\n"),
        ("cgroup.procs", "4711\n"),
        ("cgroup.events", "populated 1\nfrozen 0\n"),
        ("cgroup.kill", ""),
        ("cpu.stat", "usage_usec 1234567\nuser_usec 9\nsystem_usec 9\n"),
        ("memory.current", "4096\n"),
        ("memory.peak", "8192\n"),
        ("pids.current", "2\n"),
        ("pids.peak", "5\n"),
    ] {
        fs::write(group.join(name), value).unwrap();
    }
    for (name, from) in [("status", "status"), ("mountinfo", "mountinfo"), ("net/dev", "netdev")] {
        fs::write(process.join(name), text(from)).unwrap();
    }
}

fn one(mut stream: UnixStream, is: &Arc<Mutex<State>>, base: &Path) {
    let (mut raw, mut byte) = (Vec::new(), [0]);
    while !raw.ends_with(b"\r\n\r\n") {
        stream.read_exact(&mut byte).unwrap();
        raw.push(byte[0]);
    }
    let head = String::from_utf8(raw).unwrap();
    let long = head.lines().find_map(|line| line.strip_prefix("Content-Length: ")).unwrap().parse().unwrap();
    let mut body = vec![0; long];
    stream.read_exact(&mut body).unwrap();
    let mut words = head.split(' ');
    let (method, path) = (words.next().unwrap(), words.next().unwrap());
    let path = path.strip_prefix("/v1.52").expect("the version of the interface is named");
    let mut now = is.lock().unwrap();
    if now.silent {
        drop(now);
        thread::sleep(Duration::from_secs(2));
        return;
    }
    let named = now.made.as_ref().is_some_and(|(name, _)| path.starts_with(&format!("/containers/{name}")));
    let (status, said) = match (method, path) {
        ("POST", _) if path.starts_with("/containers/create?name=") => {
            assert!(now.made.is_none(), "there is a container already");
            now.made = Some((path.rsplit_once('=').unwrap().1.to_owned(), serde_json::from_slice(&body).unwrap()));
            now.status = "created";
            (201, json!({"Id": ID, "Warnings": now.warning.iter().collect::<Vec<_>>()}).to_string().into_bytes())
        }
        ("GET", "/containers/json?all=1") => {
            let found = now
                .made
                .iter()
                .map(|(name, asked)| json!({"Id": ID, "Names": [format!("/{name}")], "Labels": asked["Labels"]}));
            let found: Vec<_> = found.chain(now.strangers.iter().cloned()).collect();
            (200, Value::from(found).to_string().into_bytes())
        }
        _ if !named => (404, json!({"message": "No such container"}).to_string().into_bytes()),
        ("GET", _) if path.ends_with("/json") => (200, shown(&now, base).to_string().into_bytes()),
        ("GET", _) if path.ends_with("/logs?stdout=1&stderr=1") => (200, now.printed.clone()),
        ("POST", _) if path.ends_with("/start") && now.status == "created" => {
            waits(base);
            (now.status, now.starts) = ("running", now.starts + 1);
            let (is, base) = (is.clone(), base.to_owned());
            thread::spawn(move || lives(&is, &base));
            (204, vec![])
        }
        ("DELETE", _) if now.status != "running" => {
            now.made = None;
            (204, vec![])
        }
        _ => (409, json!({"message": "not now"}).to_string().into_bytes()),
    };
    drop(now);
    let head = format!("HTTP/1.0 {status} Said\r\nApi-Version: 1.57\r\nContent-Length: {}\r\n\r\n", said.len());
    let _ = stream.write_all(&[head.into_bytes(), said].concat());
}

/// The recorded answer, with the settings that were asked for this time.
fn shown(now: &State, base: &Path) -> Value {
    let (name, asked) = now.made.as_ref().unwrap();
    let mut shown = recorded(if now.status == "created" { "made.json" } else { "waits.json" });
    shown["Name"] = format!("/{name}").into();
    shown["State"]["Status"] = now.status.into();
    shown["State"]["Running"] = (now.status == "running").into();
    shown["State"]["ExitCode"] = now.exit.into();
    shown["LogPath"] = base.join("log").to_string_lossy().into();
    for (name, value) in asked["HostConfig"].as_object().unwrap() {
        shown["HostConfig"][name] = value.clone();
    }
    for name in ["Cmd", "Entrypoint", "Image", "Labels"] {
        shown["Config"][name] = asked[name].clone();
    }
    for mount in shown["Mounts"].as_array_mut().unwrap() {
        let asked = asked["HostConfig"]["Mounts"].as_array().unwrap();
        mount["Source"] = asked.iter().find(|asked| asked["Target"] == mount["Destination"]).unwrap()["Source"].clone();
    }
    if let Some((place, value)) = &now.change {
        *shown.pointer_mut(place).unwrap() = value.clone();
    }
    shown
}

/// The container from its start to its end: let go, and then its own end or that by Linux.
fn lives(is: &Arc<Mutex<State>>, base: &Path) {
    let source = |now: &State, at: usize| {
        PathBuf::from(now.made.as_ref().unwrap().1["HostConfig"]["Mounts"][at]["Source"].as_str().unwrap())
    };
    let mut went = false;
    loop {
        thread::sleep(Duration::from_millis(1));
        let mut now = is.lock().unwrap();
        let killed = fs::read_to_string(group(base).join("cgroup.kill")).is_ok_and(|text| text == "1");
        let mut exit = killed.then_some(137);
        if exit.is_none() && !went && source(&now, 0).join("go").exists() {
            went = true;
            now.runs += 1;
            exit = now.work.and_then(|work| work(&source(&now, 2)));
        }
        if let Some(exit) = exit {
            (now.status, now.exit) = ("exited", exit);
            fs::write(group(base).join("cgroup.events"), "populated 0\nfrozen 0\n").unwrap();
            return;
        }
    }
}

/// Prepares and starts an attempt in the places of a service that does not run, with the real clock.
pub fn under_way(daemon: &Daemon, places: &Places) {
    let program = Supervisor::new(daemon.real(), Now, places.list());
    let order = |order: Value| canonical::read(&program.carry_out(&canonical::write(&order).unwrap())).unwrap();
    let now = Now.now();
    let answer = order(prepare(&job(1)));
    assert_eq!(answer["class"], "done", "{answer}");
    let times = json!({"start_by": moments::seconds(now + 60_000), "stop_at": moments::seconds(now + 600_000)});
    let answer = order(named("start", &job(1), times));
    assert_eq!(answer["class"], "done", "{answer}");
}

struct Now;

impl Host for Now {
    fn now(&self) -> i64 {
        SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as i64
    }

    fn linux(&self) -> String {
        "boot-684".to_owned()
    }

    fn not_fit(&self) -> Vec<String> {
        vec![]
    }
}
