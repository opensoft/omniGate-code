//! omniSupervisor as a service: its parts beside each other, its sign of life, and its return after
//! an end by force.

use std::env;
use std::fs;
use std::os::linux::net::SocketAddrExt;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{SocketAddr, UnixDatagram, UnixListener};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{Receiver, channel};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use messages::{canonical, moments};
use serde_json::{Value, json};
use supervisor::door;
use supervisor::engine::{Host, Shown};
use supervisor::life::{Life, sign};
use supervisor::service::{self, Machine, Places};
use supervisor::windows::Windows;

use crate::daemon::{ACCOUNT, Daemon};
use crate::files::Folder;
use crate::world::*;

/// Runs the service in threads that stay until the tests end. It gives the names of stuck parts.
fn serve(world: &World, listener: UnixListener, silent: Duration) -> Receiver<Option<String>> {
    let (give, take) = channel();
    let program = world.program();
    thread::spawn(move || {
        let (one, other) = (give.clone(), give);
        let alive = move || drop(one.send(None));
        let stuck = move |name: &str| drop(other.send(Some(name.to_owned())));
        service::run(&program, &listener, silent, &alive, &stuck);
    });
    take
}

fn soon(what: &str, mut see: impl FnMut() -> bool) {
    let until = Instant::now() + Duration::from_secs(10);
    while !see() {
        assert!(Instant::now() < until, "{what} never came");
        thread::sleep(Duration::from_millis(5));
    }
}

fn give(door: &Path, order: &Value) -> Value {
    canonical::read(&door::give(door, &canonical::write(order).unwrap()).unwrap()).unwrap()
}

#[test]
fn every_part_works_by_itself_and_gives_its_sign() {
    let (world, folder) = (World::new(), Folder::new("parts"));
    let place = folder.0.join("door");
    let signs = serve(&world, door::open(&place).unwrap(), Duration::from_millis(2500));
    assert_eq!(give(&place, &prepare(&job(1)))["class"], "done");
    assert_eq!(give(&place, &start(&job(1)))["class"], "done");
    soon("a second look at what it uses", || world.is().records[&job(1)].lines().count() >= 3);
    // Nobody gives an order now, and no part counts as stuck.
    let until = Instant::now() + Duration::from_secs(3);
    let mut count = 0;
    while let Ok(sign) = signs.recv_timeout(until.saturating_duration_since(Instant::now())) {
        assert_eq!(sign, None);
        count += 1;
    }
    assert!(count >= 3, "only {count} signs came");
    world.is().now = NOON + 600_000;
    soon("its end", || matches!(world.is().containers[&job(1)], Shown::Ended { .. }));
}

#[test]
fn a_part_that_is_stuck_is_named() {
    for (step, name) in
        [("measure", "the part that measures"), ("all", "the first look"), ("show", "the part that looks")]
    {
        let (world, folder) = (World::new(), Folder::new(&format!("stuck-{step}")));
        let program = world.program();
        program.watch();
        for step in [prepare(&job(1)), start(&job(1))] {
            assert_eq!(order(&program, &step)["class"], "done");
        }
        let meeting = Meeting::new();
        if step == "all" {
            world.is().hold = Some((step, meeting.clone()));
        }
        let signs = serve(&world, door::open(&folder.0.join("door")).unwrap(), Duration::from_millis(1500));
        if step != "all" {
            soon("the service", || world.is().steps.iter().filter(|step| **step == "all").count() == 2);
            thread::sleep(Duration::from_millis(100));
            world.is().hold = Some((step, meeting.clone()));
        }
        meeting.wait();
        let since = Instant::now();
        let mut stuck = String::new();
        soon("the name of the stuck part", || {
            stuck = signs.try_iter().flatten().next().unwrap_or_default();
            !stuck.is_empty()
        });
        assert_eq!(stuck, name);
        assert!((1..4).contains(&since.elapsed().as_secs()), "after {:?}", since.elapsed());
        meeting.wait();
    }
}

#[test]
fn an_order_that_is_stuck_is_named_and_one_that_waits_is_not() {
    let world = World::new();
    let program = world.program();
    program.watch();
    let meeting = Meeting::new();
    world.is().hold = Some(("left", meeting.clone()));
    thread::scope(|scope| {
        scope.spawn(|| order(&program, &look(&job(1))));
        meeting.wait();
        thread::sleep(Duration::from_millis(60));
        scope.spawn(|| order(&program, &look(&job(1))));
        thread::sleep(Duration::from_millis(60));
        let (name, since) = program.life.most_silent().unwrap();
        assert_eq!(name, "the order that is carried out");
        assert!(since >= Duration::from_millis(100), "{since:?}");
        meeting.wait();
    });
    assert!(program.life.most_silent().is_none(), "nothing is carried out any more");
    let life = Life::default();
    let part = life.part("one");
    thread::sleep(Duration::from_millis(30));
    sign();
    assert!(life.most_silent().unwrap().1 < Duration::from_millis(30), "a sign counts at once");
    drop(part);
    sign();
    assert!(life.most_silent().is_none());
}

#[test]
fn what_ran_on_is_known_before_the_first_order() {
    let (world, folder) = (World::new(), Folder::new("first"));
    let program = world.program();
    program.watch();
    for step in [prepare(&job(1)), start(&job(1))] {
        order(&program, &step);
    }
    drop(program);
    // Its time passes while omniSupervisor is down.
    world.is().now = NOON + 600_000;
    let place = folder.0.join("door");
    let listener = door::open(&place).unwrap();
    let before = world.is().steps.len();
    let meeting = Meeting::new();
    world.is().hold = Some(("all", meeting.clone()));
    let _signs = serve(&world, listener, Duration::from_secs(30));
    meeting.wait();
    thread::scope(|scope| {
        let answer = scope.spawn(|| give(&place, &stop(&job(1))));
        thread::sleep(Duration::from_millis(100));
        assert!(!answer.is_finished(), "no order is taken before the first look is over");
        meeting.wait();
        let answer = answer.join().unwrap();
        assert_eq!(answer["attempt"]["end"]["by"], "its time to stop", "{answer}");
    });
    assert!(world.is().steps[before..].contains(&"kill"));
}

#[test]
fn the_service_manager_hears_of_it() {
    let folder = Folder::new("manager");
    let (path, name) = (folder.0.join("notify"), format!("omnisupervisor-test-{}", std::process::id()));
    let hidden = UnixDatagram::bind_addr(&SocketAddr::from_abstract_name(&name).unwrap()).unwrap();
    let plain = UnixDatagram::bind(&path).unwrap();
    for (socket, manager) in [(plain, path), (hidden, format!("@{name}").into())] {
        socket.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
        service::tell(Some(&manager), "WATCHDOG=1");
        let mut raw = [0; 100];
        let long = socket.recv(&mut raw).unwrap();
        assert_eq!(&raw[..long], b"WATCHDOG=1");
    }
    service::tell(None, "READY=1");
    service::tell(Some(Path::new("/no/such/socket")), "READY=1");
}

#[test]
fn linux_is_told_to_start_it_again_and_again() {
    let file = fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join("omnisupervisor@.service")).unwrap();
    for line in [
        "StartLimitIntervalSec=0",
        "Restart=always",
        "RestartSec=1",
        "WatchdogSec=30",
        "WatchdogSignal=SIGKILL",
        "Type=notify",
    ] {
        assert!(file.lines().any(|found| found == line), "{line}");
    }
    assert_eq!(service::SILENT, Duration::from_secs(30));
}

fn windows(daemon: &Daemon) -> Windows {
    Windows::new(daemon.folder.0.clone(), Duration::from_millis(500))
}

fn places(base: &Path) -> Places {
    Places {
        root: base.join("root"),
        programs: base.join("programs"),
        base: base.to_owned(),
        door: base.join("door"),
        engine: base.join("engine"),
        account: ACCOUNT,
    }
}

#[test]
fn a_limit_that_is_not_there_makes_the_machine_unfit_until_it_is_set() {
    let daemon = Daemon::new("unfit");
    let limit = daemon.fence().join("pids.max");
    fs::create_dir(daemon.path("programs")).unwrap();
    let tool = daemon.path("programs/systemctl");
    fs::write(&tool, format!("#!/bin/sh\necho >> {}\n", daemon.path("asked").display())).unwrap();
    fs::set_permissions(&tool, fs::Permissions::from_mode(0o755)).unwrap();
    let machine = Machine::new(daemon.real().linux, daemon.path("outputs"), windows(&daemon)).unwrap();
    let asked = || fs::read_to_string(daemon.path("asked")).unwrap_or_default().lines().count();
    let unfit = || machine.not_fit().iter().any(|why| why.contains("pids.max"));
    machine.check();
    assert_eq!((unfit(), asked()), (false, 0), "nothing has to be set");
    fs::write(&limit, "max\n").unwrap();
    machine.check();
    machine.check();
    assert_eq!((unfit(), asked()), (true, 1), "it is not tried again at once");
    fs::write(&limit, "400\n").unwrap();
    machine.check();
    assert!(!unfit());
    assert!(!machine.linux().is_empty() && machine.now() > moments::read("2026-12-31T00:00:00Z").unwrap());
}

/// Not a test of its own: the service as another program, for the test below.
#[test]
fn child() {
    let Some(base) = env::var_os("OMNISUPERVISOR_TEST") else {
        return;
    };
    let places = places(Path::new(&base));
    let program = places.program().unwrap();
    let listener = door::open(&places.door).unwrap();
    service::run(&program, &listener, service::SILENT, &|| (), &|part| panic!("{part} is stuck"));
}

/// The service as another program. It ends with the test, also when that fails.
struct Service(Child);

impl Service {
    fn kill(&mut self) {
        let _ = self.0.kill().and_then(|()| self.0.wait());
    }
}

impl Drop for Service {
    fn drop(&mut self) {
        self.kill();
    }
}

fn begin(base: &Path) -> Service {
    let mut program = Command::new(env::current_exe().unwrap());
    let program = program.args(["--exact", "service::child"]).env("OMNISUPERVISOR_TEST", base);
    Service(program.stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap())
}

/// A program that says what Linux inside Windows says when Windows programs are switched off.
pub const REFUSES: &str =
    "#!/bin/sh\necho '<3>WSL (786 - ) ERROR: UtilAcceptVsock:281: accept4 failed 110' >&2; exit 1\n";

/// The answer once the service gives one.
fn ask(base: &Path, order: &Value) -> Value {
    let mut answer = Value::Null;
    soon("an answer", || {
        let raw = door::give(&base.join("door"), &canonical::write(order).unwrap());
        answer = raw.ok().and_then(|raw| canonical::read(&raw).ok()).unwrap_or_default();
        answer.is_object()
    });
    answer
}

#[test]
fn ten_ends_by_force_leave_the_command_running_and_start_it_once() {
    let daemon = Daemon::new("force");
    daemon.is().work = Some(|_| None);
    let (base, of) = (daemon.folder.0.clone(), job(1));
    fs::write(base.join("given.exe"), REFUSES).unwrap();
    places(&base).set_up(&base.join("given.exe")).unwrap();
    assert!(places(&base).set_up(&base.join("given.exe")).is_err(), "a machine gets one list, once");
    let mut service = begin(&base);
    soon("a machine that is fit", || ask(&base, &look(&of))["not_fit"].as_array().unwrap().is_empty());
    assert_eq!(ask(&base, &prepare(&of))["class"], "done");
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as i64;
    let times = json!({"start_by": moments::seconds(now + 60_000), "stop_at": moments::seconds(now + 600_000)});
    let answer = ask(&base, &named("start", &of, times));
    assert_eq!(answer["class"], "done", "{answer}");
    for round in 0..10 {
        service.kill();
        service = begin(&base);
        let answer = ask(&base, &look(&of));
        assert_eq!(answer["attempt"]["running"], true, "round {round}: {answer}");
    }
    let record = base.join("attempts/1-job-1/used");
    let lines = || fs::read_to_string(&record).unwrap_or_default().lines().count();
    let before = lines();
    soon("another line in the record", || lines() > before);
    let answer = ask(&base, &look(&of));
    assert_eq!(answer["attempt"]["used"]["highest"]["memory"], 8192, "{answer}");
    let answer = ask(&base, &stop(&of));
    assert_eq!((&answer["class"], &answer["attempt"]["end"]["by"]), (&"done".into(), &"an order".into()), "{answer}");
    service.kill();
    let is = daemon.is();
    assert_eq!((is.starts, is.runs), (1, 1));
}

#[test]
fn only_the_known_refusal_shows_that_windows_programs_are_off() {
    let daemon = Daemon::new("windows");
    let (given, count) = (daemon.path("given.exe"), daemon.path("count"));
    let machine = |given: &str| {
        fs::write(daemon.path("given.exe"), given).unwrap();
        let _ = fs::remove_file(daemon.path("refused"));
        windows(&daemon).set_up(&daemon.path("given.exe")).unwrap();
        Machine::new(daemon.real().linux, daemon.path("outputs"), windows(&daemon)).unwrap()
    };
    let text = "<3>WSL (786 - ) ERROR: UtilAcceptVsock:281: accept4 failed 110";
    let cases = [
        (REFUSES.to_owned(), None),
        (REFUSES.replace("786", "9").replace(":281:", ":300:"), None),
        ("#!/bin/sh\necho hello".to_owned(), Some("can start")),
        ("#!/bin/sh\nexit 0".to_owned(), Some("can start")),
        (format!("#!/bin/sh\necho hello; echo '{text}' >&2; exit 1"), Some("can start")),
        (format!("#!/bin/sh\necho '{text}' >&2; exit 0"), Some("can start")),
        (format!("#!/bin/sh\necho '{text}' >&2; exit 2"), Some("shows nothing")),
        (
            "#!/bin/sh\necho 'ERROR: UtilAcceptVsock:281: accept4 failed 22' >&2; exit 1".to_owned(),
            Some("shows nothing"),
        ),
        ("#!/bin/sh\necho 'cannot execute binary file' >&2; exit 126".to_owned(), Some("shows nothing")),
        ("#!/bin/sh\nexec sleep 30".to_owned(), Some("did not end")),
        ("MZ no program".to_owned(), Some("shows nothing")),
    ];
    for (given, why) in cases {
        let machine = machine(&given);
        assert!(machine.not_fit().iter().any(|found| found.contains("nobody has tried")));
        let before = Instant::now();
        machine.try_once();
        assert!(before.elapsed() < Duration::from_secs(5), "it does not wait for ever");
        let found = machine.not_fit().join(", ");
        assert!(why.map_or(found.is_empty(), |why| found.contains(why)), "{given}: {found}");
        // The next omniSupervisor in the same Linux finds the same.
        let machine = Machine::new(daemon.real().linux, daemon.path("outputs"), windows(&daemon)).unwrap();
        machine.try_once();
        assert_eq!(machine.not_fit().join(", "), found, "{given}");
    }
    let life = Life::default();
    let part = life.part("the try");
    machine(&REFUSES.replace("echo", "sleep 0.3; echo")).try_once();
    assert!(life.most_silent().unwrap().1 < Duration::from_millis(200), "it gives a sign while it waits");
    drop(part);
    // The file is missing, was changed, or nobody knows its digest.
    let harmless = daemon.path("harmless.exe");
    let harm: [&dyn Fn(); 3] =
        [&|| fs::remove_file(&harmless).unwrap(), &|| fs::write(&harmless, format!("{REFUSES}#")).unwrap(), &|| {
            fs::remove_file(daemon.path("harmless.sha256")).unwrap()
        }];
    for harm in harm {
        let machine = machine(REFUSES);
        harm();
        machine.try_once();
        assert!(machine.not_fit().join(", ").contains("shows nothing"));
    }
    // Once for each start of Linux, whatever omniSupervisor goes through.
    let counts = REFUSES.replace("echo '", &format!("echo >> {}; echo '", count.display()));
    machine(&counts).try_once();
    let again = || {
        let machine = Machine::new(daemon.real().linux, daemon.path("outputs"), windows(&daemon)).unwrap();
        machine.try_once();
        assert_eq!(machine.not_fit(), Vec::<String>::new());
        fs::read_to_string(&count).unwrap().lines().count()
    };
    assert_eq!((again(), again()), (1, 1));
    fs::write(daemon.path("root/proc/sys/kernel/random/boot_id"), "another\n").unwrap();
    assert_eq!((again(), again()), (2, 2));
    assert!(given.exists());
}

#[test]
fn a_folder_of_windows_is_noticed_as_long_as_it_is_there() {
    let daemon = Daemon::new("folder");
    let mounts = daemon.path("root/proc/self/mountinfo");
    let before = fs::read_to_string(&mounts).unwrap();
    let machine = Machine::new(daemon.real().linux, daemon.path("outputs"), windows(&daemon)).unwrap();
    let folder = || {
        machine.check();
        machine.not_fit().iter().any(|why| why.contains("/mnt/c") || why.contains("nobody here knows"))
    };
    assert!(!folder());
    let lines = ["9p", "drvfs", "virtiofs", "cifs", "ntfs3"]
        .map(|kind| format!("131 82 0:69 / /mnt/c ro,noatime - {kind} C: rw"));
    for line in lines.into_iter().chain(["nobody knows this".to_owned()]) {
        fs::write(&mounts, format!("{before}{line}\n")).unwrap();
        assert!(folder(), "{line}");
        fs::write(&mounts, &before).unwrap();
        assert!(!folder());
    }
    // The drivers for graphics come in as a folder too, when only the drives are switched off.
    let drivers = "79 82 0:36 / /usr/lib/wsl/drivers ro,nosuid - 9p drivers ro,aname=drivers\n";
    fs::write(&mounts, format!("{before}{drivers}")).unwrap();
    machine.check();
    assert!(machine.not_fit().join(", ").contains("/usr/lib/wsl/drivers"));
}
