//! The real sandbox, with recorded answers of Docker and with made-up folders for Linux.

use std::fs;
use std::io::{Read, Write};
use std::os::unix::fs::{PermissionsExt, symlink};
use std::os::unix::net::UnixListener;
use std::path::Path;
use std::process::Command;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use messages::{canonical, moments};
use serde_json::{Map, Value, json};
use supervisor::docker::{Docker, printed};
use supervisor::engine::{Engine, Shown};
use supervisor::linux::Linux;
use supervisor::list::{Attempt, File};
use supervisor::orders::Supervisor;
use supervisor::real::{Real, name};
use supervisor::sandbox::{self, Folders};
use supervisor::slot::Slot;
use supervisor::used::Found;

use crate::daemon::*;
use crate::files::Folder;
use crate::world::{empty, job, look, prepare, start, stop};

fn command() -> Value {
    prepare(&job(1))["prepare"]["command"].clone()
}

fn inputs() -> Map<String, Value> {
    prepare(&job(1))["prepare"]["inputs"].as_object().unwrap().clone()
}

/// The container of the recording.
fn asked() -> Value {
    let base = "/var/lib/omnisupervisor";
    let folders = Folders {
        gate: format!("{base}/attempts/1-job-1/omni"),
        input: format!("{base}/attempts/1-job-1/in"),
        output: format!("{base}/outputs/1-job-1"),
    };
    let recorded = recorded("asked.json");
    sandbox::container(&job(1), &json!({"image": recorded["Image"], "run": recorded["Cmd"]}), &folders)
}

/// A value of another kind and another one of the same kind.
fn others(value: &Value) -> Vec<Value> {
    let near = match value {
        Value::Bool(found) => json!(!found),
        Value::Number(found) => json!(found.as_i64().unwrap() + 1),
        Value::String(found) => json!(format!("{found}x")),
        _ => json!("x"),
    };
    vec![near, json!(["x"]), json!(7), json!(true)]
}

/// Puts another value in every place below `at`, one at a time.
fn each_change(whole: &Value, at: &str, see: &mut impl FnMut(&str, &Value)) {
    let found = whole.pointer(at).unwrap().clone();
    for other in others(&found).into_iter().filter(|other| *other != found) {
        let mut changed = whole.clone();
        *changed.pointer_mut(at).unwrap() = other;
        see(at, &changed);
    }
    let below: Vec<String> = match &found {
        Value::Object(fields) => fields.keys().map(|name| name.replace('/', "~1")).collect(),
        Value::Array(items) => (0..items.len()).map(|at| at.to_string()).collect(),
        _ => vec![],
    };
    for name in below {
        each_change(whole, &format!("{at}/{name}"), see);
    }
}

#[test]
fn docker_is_asked_for_what_was_recorded_and_shows_it() {
    assert_eq!(asked(), recorded("asked.json"));
    for shown in ["made.json", "waits.json"] {
        assert_eq!(sandbox::differs(&recorded(shown), &asked()), None, "{shown}");
    }
}

#[test]
fn every_other_setting_is_noticed() {
    let (shown, asked) = (recorded("waits.json"), asked());
    let mut seen = 0;
    let mut see = |at: &str, changed: &Value| {
        seen += 1;
        assert!(sandbox::differs(changed, &asked).is_some(), "{at} is {}", changed.pointer(at).unwrap());
    };
    each_change(&shown, "/HostConfig", &mut see);
    for name in shown["Config"].as_object().unwrap().keys().filter(|name| !["Hostname", "Env"].contains(&name.as_str()))
    {
        each_change(&shown, &format!("/Config/{name}"), &mut see);
    }
    for at in 0..3 {
        for name in ["Type", "Source", "Destination", "RW"] {
            each_change(&shown, &format!("/Mounts/{at}/{name}"), &mut see);
        }
    }
    assert!(seen > 400, "only {seen} changes were tried");
    // Something that is not there, and something that nobody here has heard of.
    for part in ["HostConfig", "Config"] {
        for name in shown[part]
            .as_object()
            .unwrap()
            .keys()
            .filter(|name| asked["HostConfig"].get(name).or(asked.get(name)).is_some())
        {
            let mut changed = shown.clone();
            changed[part].as_object_mut().unwrap().remove(name);
            assert!(sandbox::differs(&changed, &asked).is_some(), "{name} is missing");
        }
        let mut changed = shown.clone();
        changed[part]["NewSetting"] = json!({"Some": ["right"]});
        assert!(sandbox::differs(&changed, &asked).unwrap().contains("NewSetting"));
        changed[part]["NewSetting"] = json!({"Some": [], "Others": 0});
        assert_eq!(sandbox::differs(&changed, &asked), None, "a new setting that is empty changes nothing");
    }
    let mut changed = shown.clone();
    changed["Mounts"].as_array_mut().unwrap().pop();
    assert!(sandbox::differs(&changed, &asked).unwrap().contains("no folder"));
    changed = shown.clone();
    changed["Mounts"]
        .as_array_mut()
        .unwrap()
        .push(json!({"Type": "volume", "Source": "/v", "Destination": "/data", "RW": true}));
    assert!(sandbox::differs(&changed, &asked).unwrap().contains("/data"));
}

/// What `see` gives, or a failure when it waits for something that never comes.
fn soon<T: Send + 'static>(see: impl FnOnce() -> T + Send + 'static) -> T {
    let (give, take) = mpsc::channel();
    thread::spawn(move || give.send(see()));
    take.recv_timeout(Duration::from_secs(5)).expect("it waits, or it has failed")
}

/// Looks until the stand-in shows something else, or shows this.
fn until(real: &Real, right: impl Fn(Shown) -> bool) {
    let end = Instant::now() + Duration::from_secs(5);
    while !right(real.show(&job(1)).unwrap()) {
        assert!(Instant::now() < end, "it still shows {:?}", real.show(&job(1)));
        thread::sleep(Duration::from_millis(1));
    }
}

/// A started container whose command waits.
fn waiting(name: &str) -> (Daemon, Real) {
    let daemon = Daemon::new(name);
    let real = daemon.real();
    real.make(&job(1), &command(), &inputs()).unwrap();
    assert_eq!(real.differs(&job(1), &command()), Ok(None));
    real.start(&job(1)).unwrap();
    assert_eq!((real.differs(&job(1), &command()), real.show(&job(1))), (Ok(None), Ok(Shown::Waits)));
    (daemon, real)
}

#[test]
fn every_other_limit_and_right_in_linux_is_noticed() {
    let (daemon, real) = waiting("limits");
    let (group, fence, process) = (daemon.group(), daemon.fence(), daemon.path("root/proc/4711"));
    let mounts = text("mountinfo");
    let more = |line: &str| format!("{mounts}{line}\n");
    let changed = |old: &str, new: &str| {
        assert!(mounts.contains(old), "{old}");
        mounts.replace(old, new)
    };
    let status = |old: &str, new: &str| {
        assert!(text("status").contains(old), "{old}");
        text("status").replace(old, new)
    };
    let mut cases = vec![
        (process.join("net/dev"), text("netdev") + "  eth0: 0 0\n", "eth0"),
        (process.join("status"), status("NoNewPrivs:\t1", "NoNewPrivs:\t0"), "NoNewPrivs"),
        (process.join("status"), status("Seccomp:\t2", "Seccomp:\t0"), "Seccomp"),
        (process.join("status"), status("Uid:\t1000", "Uid:\t0"), "Uid"),
        (process.join("status"), status("Uid:\t1000", "Uid:\t1500"), "Uid"),
        (process.join("status"), status("Gid:\t1000\t1000", "Gid:\t1000\t0"), "Gid"),
        (process.join("status"), String::new(), "missing"),
        (process.join("mountinfo"), more("9 8 0:9 / /mnt/c rw - 9p C: rw"), "/mnt/c"),
        (process.join("mountinfo"), more("9 8 0:9 / /mnt/c ro - drvfs C: ro"), "/mnt/c"),
        (process.join("mountinfo"), more("9 8 0:9 /docker.sock /run/docker.sock rw - tmpfs run rw"), "docker.sock"),
        (process.join("mountinfo"), more("9 8 0:9 / /dev/shm rw - tmpfs shm rw"), "/dev/shm"),
        (process.join("mountinfo"), more("9 8 0:9 / /proc/sys/kernel rw - proc proc rw"), "/proc/sys/kernel"),
        (process.join("mountinfo"), more("9 8 0:9 / /in rw - tmpfs in rw"), "/in"),
        (process.join("mountinfo"), more("nobody knows this"), "nobody here knows"),
        (process.join("mountinfo"), changed(" / / ro,", " / / rw,"), "at /, writable"),
        (process.join("mountinfo"), changed("/omni ro,", "/omni rw,"), "/omni"),
        (process.join("mountinfo"), changed("size=16384k,nr_inodes=1024", "size=28700504k,nr_inodes=1024"), "/out"),
        (process.join("mountinfo"), changed("size=16384k,nr_inodes=1024", "size=16384k"), "/out"),
        (process.join("mountinfo"), changed("/out rw,nosuid,nodev - tmpfs", "/out rw - ext4"), "/out"),
        (process.join("mountinfo"), changed(" /1-job-1 /out ", " /1-job-1 /proc/x "), "/proc/x"),
        (daemon.path("root/proc/self/mountinfo"), String::new(), "no limit"),
        (group.join("cgroup.procs"), "4711\n4712\n".to_owned(), "another number of processes"),
        (group.join("cgroup.procs"), String::new(), "another number of processes"),
    ];
    for name in ["CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"] {
        cases.push((process.join("status"), status(&format!("{name}:\t0000"), &format!("{name}:\t0001")), name));
    }
    for name in ["cpu.max", "memory.max", "memory.swap.max", "pids.max"] {
        for limit in ["max", "max 100000", "1"] {
            cases.push((group.join(name), format!("{limit}\n"), name));
            cases.push((fence.join(name), format!("{limit}\n"), "around the job's account"));
        }
    }
    for (path, content, what) in cases {
        let before = fs::read(&path).unwrap();
        fs::write(&path, &content).unwrap();
        let differs = real.differs(&job(1), &command()).unwrap().unwrap_or_default();
        assert!(differs.contains(what), "{}: {content}: {differs}", path.display());
        fs::write(&path, before).unwrap();
    }
    assert_eq!(real.differs(&job(1), &command()), Ok(None), "all of it is as before");
    for (place, value) in [("/RestartCount", json!(1)), ("/ExecIDs", json!(["b2"]))] {
        daemon.is().change = Some((place, value));
        assert!(real.differs(&job(1), &command()).unwrap().unwrap().contains("something else"), "{place}");
    }
    daemon.is().change = Some(("/Id", json!("b2")));
    assert!(real.differs(&job(1), &command()).unwrap().unwrap().contains("another container"));
    daemon.is().change = None;
    let own = fs::read_to_string(daemon.path("root/proc/self/mountinfo")).unwrap();
    let over = own.replace("size=16384k", "size=28700504k");
    fs::write(daemon.path("root/proc/self/mountinfo"), format!("{own}{over}")).unwrap();
    assert!(real.differs(&job(1), &command()).unwrap().unwrap().contains("no limit"), "the later one covers the first");
    fs::write(daemon.path("root/proc/self/mountinfo"), own).unwrap();
    for place in ["/", "/in", "/out", "/omni"] {
        let without: Vec<_> = mounts.lines().filter(|line| line.split(' ').nth(4) != Some(place)).collect();
        fs::write(process.join("mountinfo"), without.join("\n")).unwrap();
        assert_eq!(real.differs(&job(1), &command()), Ok(Some(format!("it has nothing at {place}"))));
    }
    fs::write(process.join("mountinfo"), &mounts).unwrap();
    assert_eq!(real.differs(&job(1), &command()), Ok(None), "all of it is as before");
    fs::remove_file(group.join("memory.max")).unwrap();
    assert!(real.differs(&job(1), &command()).is_err(), "a limit that cannot be read is not right");
    fs::remove_dir_all(&group).unwrap();
    assert!(real.differs(&job(1), &command()).unwrap().unwrap().contains("no group"));
}

#[test]
fn a_whole_job_goes_through_the_real_sandbox() {
    let daemon = Daemon::new("whole");
    daemon.is().printed = b"\x01\0\0\0\0\0\0\x03one\x02\0\0\0\0\0\0\x03two".to_vec();
    daemon.is().work = Some(|output| {
        fs::write(output.join("answer"), "dnuora siht nruT.").unwrap();
        Some(4)
    });
    let mut file = File(daemon.path("list"));
    file.set_up().unwrap();
    let program = Supervisor::new(daemon.real(), Noon, file);
    let order = |order: &Value| canonical::read(&program.carry_out(&canonical::write(order).unwrap())).unwrap();
    let of = job(1);
    let answer = order(&prepare(&of));
    assert_eq!((&answer["class"], &answer["not_fit"]), (&"done".into(), &json!([])), "{answer}");
    let own = daemon.path("attempts/1-job-1");
    assert_eq!(fs::read_to_string(own.join("in/brief")).unwrap(), "Turn this around.");
    let mode = |path: &Path| fs::metadata(path).unwrap().permissions().mode() & 0o7777;
    let modes = [
        ("", 0o711),
        ("in", 0o755),
        ("in/brief", 0o444),
        ("omni", 0o755),
        ("omni/omnisupervisor", 0o555),
        ("container", 0o600),
    ];
    for (name, right) in modes {
        assert_eq!(mode(&own.join(name)), right, "{name}");
    }
    assert_eq!(order(&start(&of))["class"], "done");
    // The stand-in needs a moment for the work.
    let until = Instant::now() + Duration::from_secs(5);
    while order(&look(&of))["attempt"]["running"] == true {
        assert!(Instant::now() < until);
        thread::sleep(Duration::from_millis(2));
    }
    let attempt = order(&look(&of))["attempt"].clone();
    assert_eq!(attempt["end"], json!({"by": "the command itself", "exit": 4}), "{attempt}");
    assert_eq!(
        (&attempt["output"]["content"], &attempt["log"]),
        (&"dnuora siht nruT.".into(), &canonical::digest("onetwo").into())
    );
    let answer = order(&empty(&of));
    assert_eq!((&answer["class"], &answer["slot"]), (&"done".into(), &json!({"empty": true, "left": []})), "{answer}");
    assert!(!own.exists() && !daemon.path("outputs/1-job-1").exists());
    let is = daemon.is();
    assert_eq!((is.starts, is.runs), (1, 1));
}

#[test]
fn an_order_to_stop_ends_it_through_linux() {
    for silent in [false, true] {
        let daemon = Daemon::new(&format!("stop-{silent}"));
        daemon.is().work = Some(|_| None);
        let mut file = File(daemon.path("list"));
        file.set_up().unwrap();
        let program = Supervisor::new(daemon.real(), Noon, file);
        let order = |order: &Value| canonical::read(&program.carry_out(&canonical::write(order).unwrap())).unwrap();
        order(&prepare(&job(1)));
        assert_eq!(order(&start(&job(1)))["attempt"]["running"], true);
        daemon.is().silent = silent;
        let answer = order(&stop(&job(1)));
        assert_eq!(fs::read_to_string(daemon.group().join("cgroup.kill")).unwrap(), "1", "the engine was not needed");
        if silent {
            assert_eq!(answer["class"], "failed", "without the engine nobody shows how it ended: {answer}");
        } else {
            assert_eq!(
                (&answer["class"], &answer["attempt"]["end"]["by"]),
                (&"done".into(), &"an order".into()),
                "{answer}"
            );
        }
    }
}

#[test]
fn a_container_that_was_dropped_or_ended_by_the_memory_limit_is_told_apart() {
    let (_daemon, real) = waiting("dropped");
    real.kill(&job(1)).unwrap();
    assert_eq!(real.show(&job(1)), Ok(Shown::Dropped), "its command never began");
    for (before, now, memory) in [(3, 3, false), (3, 4, true)] {
        let (daemon, real) = waiting(&format!("memory-{now}"));
        assert_eq!(real.slot.ended(&job(1)), Ok(Some(before)));
        real.let_go(&job(1)).unwrap();
        until(&real, |shown| shown != Shown::Runs);
        daemon.ended_by_memory(now);
        assert_eq!(real.show(&job(1)), Ok(Shown::Ended { exit: Some(0), memory }));
        daemon.is().change = Some(("/State/OOMKilled", json!(true)));
        assert_eq!(real.show(&job(1)), Ok(Shown::Ended { exit: Some(0), memory: true }));
        daemon.is().change = None;
        fs::remove_file(daemon.path("attempts/1-job-1/out-of-memory")).unwrap();
        assert_eq!(
            real.show(&job(1)),
            Ok(Shown::Ended { exit: Some(0), memory: true }),
            "nobody knows the count before"
        );
        fs::remove_file(daemon.fence().join("memory.events")).unwrap();
        assert!(real.show(&job(1)).is_err(), "nobody can say that it was not the memory limit");
    }
}

#[test]
fn processes_that_do_not_end_are_said_to_be_there() {
    let (daemon, real) = waiting("stubborn");
    // Another container under the same account, and one that Linux has almost removed.
    let other = daemon.fence().join("app.slice/docker-b2.scope");
    let third = daemon.fence().join("app.slice/docker-d4.scope");
    let gone = daemon.fence().join("docker-c3.scope");
    for (group, events) in [(&other, "populated 1\n"), (&third, "populated 1\n"), (&gone, "populated 0\n")] {
        fs::create_dir_all(group).unwrap();
        fs::write(group.join("cgroup.events"), events).unwrap();
    }
    let mut busy = real.linux.busy().unwrap();
    busy.sort();
    assert_eq!(busy, [ID, "b2", "d4"]);
    assert!(real.kill_all().unwrap_err().contains("still has processes"));
    for group in [other, third] {
        assert_eq!(fs::read_to_string(group.join("cgroup.kill")).unwrap(), "1", "each one gets its turn");
    }
    assert_eq!(real.show(&job(1)), Ok(Shown::Dropped), "the one that can be ended was ended all the same");
    let left: Vec<_> = real.left().unwrap().into_iter().map(|left| (left.of, left.what)).collect();
    assert!(left.contains(&(None, "processes of the container b2".to_owned())), "{left:?}");
}

#[test]
fn whatever_the_command_leaves_is_opened_once_and_never_followed() {
    let daemon = Daemon::new("output");
    let real = daemon.real();
    real.slot.make(&job(1), &inputs()).unwrap();
    let (folder, secret) = (daemon.path("outputs/1-job-1"), daemon.path("secret"));
    fs::write(&secret, "not for the command").unwrap();
    let path = folder.join("answer");
    let output = || {
        let slot = daemon.real().slot;
        soon(move || slot.output(&job(1), "answer").unwrap())
    };
    assert_eq!(output(), Err("it left no output file".to_owned()));
    let kinds: [(&str, &dyn Fn()); 5] = [
        ("a link", &|| symlink(&secret, &path).unwrap()),
        ("no ordinary file", &|| fs::create_dir(&path).unwrap()),
        ("no ordinary file", &|| assert!(Command::new("mkfifo").arg(&path).status().unwrap().success())),
        ("no ordinary file", &|| drop(UnixListener::bind(&path).unwrap())),
        ("no text", &|| fs::write(&path, b"\xff\xfe").unwrap()),
    ];
    for (why, leave) in kinds {
        leave();
        assert!(output().unwrap_err().contains(why), "{why}");
        let _ = fs::remove_file(&path).or_else(|_| fs::remove_dir(&path));
    }
    fs::write(&path, "é".repeat(2_000_000)).unwrap();
    assert_eq!(output().unwrap().len(), 4_000_000);
    fs::write(&path, "a".repeat(4_000_001)).unwrap();
    assert!(output().unwrap_err().contains("too long"));
    // Links to elsewhere are removed, and what they lead to stays.
    symlink(daemon.path("root"), folder.join("away")).unwrap();
    real.slot.remove(&job(1)).unwrap();
    assert!(daemon.path("root/proc").exists() && secret.exists());
    assert_eq!(real.slot.left(), Ok(vec![]));
    real.slot.remove(&job(1)).expect("it is right when there is nothing");
}

#[test]
fn what_is_left_names_its_attempt() {
    let daemon = Daemon::new("left");
    let real = daemon.real();
    let of = Attempt { job: "a-b:c.d_e".to_owned(), number: 12 };
    real.slot.make(&of, &inputs()).unwrap();
    fs::create_dir(daemon.path("outputs/012-job")).unwrap();
    let mut left: Vec<_> = real.left().unwrap().into_iter().map(|left| left.of).collect();
    left.sort();
    assert_eq!(left, [None, Some(of.clone()), Some(of)]);
    // A container that only says that it belongs to an attempt.
    let labels = json!({"omnigate.job": "job-1", "omnigate.number": "1"});
    daemon.is().strangers = vec![json!({"Id": "b2", "Names": ["/other"], "Labels": labels}), json!({"Id": "c3"})];
    assert_eq!(real.all(), Ok(vec![]));
    let containers = real.left().unwrap().into_iter().filter(|left| left.what.starts_with("the container of nobody"));
    assert_eq!(containers.count(), 2);
    assert_ne!(name(&job(1)), name(&job(2)));
    assert!(name(&job(1)).bytes().all(|letter| letter.is_ascii_alphanumeric() || letter == b'-'));
}

#[test]
fn an_engine_that_warns_or_gives_no_whole_answer_is_not_relied_on() {
    let daemon = Daemon::new("warning");
    daemon.is().warning = Some("Your kernel does not support memory limits. Limitation discarded.");
    assert!(daemon.real().make(&job(1), &command(), &inputs()).unwrap_err().contains("discarded"));
    daemon.is().silent = true;
    let before = Instant::now();
    assert!(daemon.real().show(&job(1)).is_err());
    assert!(before.elapsed() < Duration::from_millis(1500), "it does not wait for ever");

    let (_daemon, real) = waiting("twice");
    assert!(real.start(&job(1)).is_err(), "it starts once");
    let again = real.docker.tell("POST", &format!("/containers/{}/start", name(&job(1))), None, &[204]);
    assert!(again.unwrap_err().contains("409: not now"), "a refusal is no start");

    let folder = Folder::new("answers");
    let docker = |name: &str| Docker { socket: folder.0.join(name), patience: Duration::from_millis(400) };
    assert!(docker("nobody").read("/info").is_err());
    // Whether it is a whole answer, and whether it can be read as one.
    let answers: [(&'static [u8], bool, bool); 7] = [
        (b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\n{}", true, true),
        (b"HTTP/1.0 200 OK\r\n\r\n{}", true, true),
        (b"HTTP/1.0 200 OK\r\nContent-Length: 3\r\n\r\n{}", false, false),
        (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n", false, false),
        (b"HTTP/1.0 200 OK\r\nContent-", false, false),
        (b"HTTP/1.0 500 No\r\n\r\n{\"message\":\"broken\"}", true, false),
        (b"", false, false),
    ];
    for (at, (answer, whole, good)) in answers.into_iter().enumerate() {
        let name = at.to_string();
        let listener = UnixListener::bind(folder.0.join(&name)).unwrap();
        thread::spawn(move || {
            for stream in listener.incoming() {
                let mut stream = stream.unwrap();
                let _ = stream.read(&mut [0; 1000]);
                let _ = stream.write_all(answer);
            }
        });
        let shown = String::from_utf8_lossy(answer);
        assert_eq!(docker(&name).ask("GET", "/info", None).is_ok(), whole, "{shown}");
        assert_eq!(docker(&name).read("/info").is_ok(), good, "{shown}");
    }
}

#[test]
fn the_log_counts_only_as_a_whole() {
    assert_eq!(printed(b""), Some(vec![]));
    assert_eq!(printed(b"\x01\0\0\0\0\0\0\x02ab\x02\0\0\0\0\0\0\x01c"), Some(b"abc".to_vec()));
    for wrong in [&b"\x01\0\0\0\0\0\0\x03ab"[..], b"\x01\0\0", b"\x03\0\0\0\0\0\0\x01a", b"plain text"] {
        assert_eq!(printed(wrong), None, "{wrong:?}");
    }
    let (daemon, real) = waiting("log");
    daemon.is().printed = b"\x01\0\0\0\0\0\0\x01a".to_vec();
    assert_eq!(real.output(&job(1), &command()).unwrap().log, Some(canonical::digest("a")));
    fs::write(daemon.path("log.1"), "an older part").unwrap();
    assert_eq!(real.output(&job(1), &command()).unwrap().log, None, "the engine may have thrown a part away");
}

#[test]
fn each_start_of_linux_has_its_own_name() {
    let daemon = Daemon::new("name");
    let linux = |root: &Path| Linux { root: root.to_owned(), ..daemon.real().linux }.start();
    let root = daemon.path("root");
    assert_eq!(linux(&root), Ok("boot-684".to_owned()));
    // Linux inside Windows can start again while its kernel goes on.
    fs::write(root.join("proc/1/stat"), format!("1 (init) S {}9000 0\n", "0 ".repeat(18))).unwrap();
    assert_eq!(linux(&root), Ok("boot-9000".to_owned()));
    fs::write(root.join("proc/1/stat"), "1 (init) S 0").unwrap();
    assert!(linux(&root).is_err());
}

/// Puts a program there that only writes down what it was asked, and then does `more`.
fn program(daemon: &Daemon, name: &str, more: &str) {
    fs::create_dir_all(daemon.path("programs")).unwrap();
    let (path, asked) = (daemon.path("programs").join(name), daemon.path("asked"));
    fs::write(&path, format!("#!/bin/sh\necho {name} \"$@\" >> {}\n{more}\n", asked.display())).unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
}

#[test]
fn limits_are_set_and_then_read_back() {
    let daemon = Daemon::new("set");
    let (real, outputs) = (daemon.real(), daemon.path("outputs"));
    let (memory, mounts) = (daemon.fence().join("memory.max"), daemon.path("root/proc/self/mountinfo"));
    let mounted = fs::read_to_string(&mounts).unwrap();
    let asked = || fs::read_to_string(daemon.path("asked")).unwrap_or_default();
    let limits = "systemctl set-property --runtime user-1500.slice CPUQuota=150% MemoryMax=1610612736 MemorySwapMax=0 TasksMax=400\n";
    let mount = format!(
        "mount -t tmpfs -o size=16384k,nr_inodes=1024,mode=0711,nosuid,nodev,noexec omnigate-outputs {}\n",
        outputs.display()
    );
    program(&daemon, "systemctl", "");
    program(&daemon, "mount", "");
    real.linux.set(&outputs).unwrap();
    assert_eq!(asked(), limits, "a file system that is there is not put over itself");

    fs::write(&mounts, "").unwrap();
    assert!(real.linux.set(&outputs).unwrap_err().contains("not there: the folder for outputs"));
    assert_eq!(asked(), format!("{limits}{limits}{mount}"));
    program(&daemon, "mount", &format!("echo '{}' > {}", mounted.trim_end(), mounts.display()));
    real.linux.set(&outputs).unwrap();

    fs::write(&memory, "max\n").unwrap();
    assert!(real.linux.set(&outputs).unwrap_err().contains("not there: around the job's account memory.max is max"));
    program(&daemon, "systemctl", &format!("echo 1610612736 > {}", memory.display()));
    real.linux.set(&outputs).unwrap();
    program(&daemon, "systemctl", "echo 'no such unit' >&2; exit 1");
    assert!(real.linux.set(&outputs).unwrap_err().contains("no such unit"));
}

#[test]
fn the_folders_are_made_once_and_stay() {
    let daemon = Daemon::new("folders");
    let slot =
        Slot { attempts: daemon.path("new-attempts"), outputs: daemon.path("new-outputs"), ..daemon.real().slot };
    slot.set_up().unwrap();
    slot.make(&job(1), &inputs()).unwrap();
    slot.set_up().expect("they may be there");
    assert_eq!(slot.left().unwrap().len(), 2, "what is in them stays");
    for path in [&slot.attempts, &slot.outputs] {
        assert_eq!(fs::metadata(path).unwrap().permissions().mode() & 0o7777, 0o711);
    }
    assert!(slot.make(&job(1), &inputs()).is_err(), "no attempt gets the files of an earlier one");
}

#[test]
fn the_waiting_program_becomes_the_command_and_not_before() {
    let folder = Folder::new("wait");
    let (own, seen) = (folder.0.join("omnisupervisor"), folder.0.join("seen"));
    fs::copy(env!("CARGO_BIN_EXE_omnisupervisor"), &own).unwrap();
    let mut command = Command::new(&own);
    let mut waits = command.args(["wait", "/bin/sh", "-c", "echo $$ > \"$0\"; exit 7"]).arg(&seen).spawn().unwrap();
    thread::sleep(Duration::from_millis(150));
    assert!(waits.try_wait().unwrap().is_none() && !seen.exists());
    fs::write(folder.0.join("go"), "").unwrap();
    assert_eq!(waits.wait().unwrap().code(), Some(7));
    assert_eq!(fs::read_to_string(&seen).unwrap().trim(), waits.id().to_string(), "it is the same process");
    let done = Command::new(&own).args(["wait", "/no/such/program"]).output().unwrap();
    assert_eq!(done.status.code(), Some(127));
    assert_eq!(Command::new(&own).arg("wait").output().unwrap().status.code(), Some(2));
}

#[test]
fn what_a_container_uses_comes_from_linux_and_needs_no_engine() {
    let (daemon, real) = waiting("uses");
    let group = daemon.group();
    daemon.is().silent = true;
    let before = Instant::now();
    let mut seen = real.measure(&job(1)).unwrap().unwrap();
    assert!(before.elapsed() < Duration::from_millis(300), "the engine was not asked");
    let output = std::mem::take(&mut seen[3]);
    let found = |now, most| Found { now: Some(now), most: Some(most) };
    assert_eq!(seen, [found(1234, 1234), found(4096, 8192), found(2, 5), Found::default()]);
    assert!(output.now.is_some_and(|bytes| bytes > 0) && output.most.is_none(), "{output:?}");
    for (name, at) in [("cpu.stat", 0), ("memory.current", 1), ("pids.current", 2)] {
        fs::remove_file(group.join(name)).unwrap();
        let seen = real.measure(&job(1)).unwrap().unwrap();
        assert_eq!(seen[at].now, None, "{name}");
    }
    fs::write(group.join("cgroup.events"), "populated 0\nfrozen 0\n").unwrap();
    assert_eq!(real.measure(&job(1)), Ok(None), "nothing runs in it");
    fs::remove_dir_all(&group).unwrap();
    assert_eq!(real.measure(&job(1)), Ok(None));
    assert_eq!(real.measure(&job(2)), Ok(None), "nobody knows its container");
}

#[test]
fn the_size_of_the_output_is_that_of_its_file_system() {
    let daemon = Daemon::new("size");
    let slot = daemon.real().slot;
    let linux = || {
        let shown = Command::new("stat").args(["-f", "-c", "%b %f %S"]).arg(&slot.outputs).output().unwrap().stdout;
        let shown = String::from_utf8(shown).unwrap();
        let numbers: Vec<i64> = shown.split_whitespace().map(|number| number.parse().unwrap()).collect();
        (numbers[0] - numbers[1]) * numbers[2]
    };
    // Other programs write there too, so the two can differ for a moment.
    assert!((0..200).any(|_| slot.output_size() == Some(linux())));
    let nowhere = Slot { outputs: daemon.path("nowhere"), ..daemon.real().slot };
    assert_eq!(nowhere.output_size(), None);
}

#[test]
fn the_engine_names_the_moment_of_the_end() {
    let (daemon, real) = waiting("moment");
    for (text, moment) in [
        ("2026-12-31T21:58:07.171719046Z", Some("2026-12-31T21:58:07.171Z")),
        ("2026-12-31T21:58:07.5Z", Some("2026-12-31T21:58:07.500Z")),
        ("2026-12-31T21:58:07Z", Some("2026-12-31T21:58:07.000Z")),
        ("0001-01-01T00:00:00Z", None),
        ("soon", None),
    ] {
        daemon.is().change = Some(("/State/FinishedAt", text.into()));
        assert_eq!(real.ended(&job(1)), Ok(moment.map(|moment| moments::read(moment).unwrap())), "{text}");
    }
}

#[test]
fn the_record_is_one_file_that_grows_and_goes_with_the_container() {
    let (daemon, real) = waiting("record");
    assert_eq!(real.recorded(&job(1)), Ok(String::new()));
    real.record(&job(1), "one\n").unwrap();
    real.record(&job(1), "two\n").unwrap();
    assert_eq!(real.recorded(&job(1)), Ok("one\ntwo\n".to_owned()));
    let mode = fs::metadata(daemon.path("attempts/1-job-1/used")).unwrap().permissions().mode() & 0o7777;
    assert_eq!(mode, 0o600);
    real.kill(&job(1)).unwrap();
    until(&real, |shown| shown == Shown::Dropped);
    real.remove(&job(1)).unwrap();
    assert_eq!(real.recorded(&job(1)), Ok(String::new()));
    assert!(real.record(&job(1), "three\n").is_err(), "it does not come back alone");
}
