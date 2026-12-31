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
use std::time::{Duration, Instant};

use messages::{canonical, moments};
use serde_json::Value;
use supervisor::door;
use supervisor::engine::{Host, Shown};
use supervisor::life::{Life, sign};
use supervisor::service::{self, Machine, Places};

use crate::daemon::{self, ACCOUNT, Daemon};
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
    let machine = Machine::new(daemon.real().linux, daemon.path("outputs")).unwrap();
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

fn begin(base: &Path) -> Child {
    let mut program = Command::new(env::current_exe().unwrap());
    let program = program.args(["--exact", "service::child"]).env("OMNISUPERVISOR_TEST", base);
    program.stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap()
}

#[test]
fn ten_ends_by_force_leave_the_command_running_and_start_it_once() {
    let daemon = Daemon::new("force");
    daemon.is().work = Some(|_| None);
    let (base, of) = (daemon.folder.0.clone(), job(1));
    places(&base).list().set_up().unwrap();
    let door = base.join("door");
    let mut service = begin(&base);
    let ask = |order: &Value| {
        let mut answer = Value::Null;
        soon("an answer", || {
            answer = door::give(&door, &canonical::write(order).unwrap())
                .ok()
                .and_then(|raw| canonical::read(&raw).ok())
                .unwrap_or_default();
            answer.is_object()
        });
        answer
    };
    // This version says of every machine that nobody has looked for Windows. So the attempt is put
    // into the list and into the slot as an earlier omniSupervisor would have done it.
    assert_eq!(ask(&prepare(&of))["class"], "refused");
    service.kill().unwrap();
    service.wait().unwrap();
    daemon::under_way(&daemon, &places(&base));
    for round in 0..10 {
        let mut service = begin(&base);
        let answer = ask(&look(&of));
        assert_eq!(answer["attempt"]["running"], true, "round {round}: {answer}");
        service.kill().unwrap();
        service.wait().unwrap();
    }
    let mut service = begin(&base);
    let record = base.join("attempts/1-job-1/used");
    soon("a line in the record", || fs::read_to_string(&record).is_ok_and(|text| text.lines().count() > 2));
    let answer = ask(&look(&of));
    assert_eq!(answer["attempt"]["used"]["highest"]["memory"], 8192, "{answer}");
    let answer = ask(&stop(&of));
    assert_eq!((&answer["class"], &answer["attempt"]["end"]["by"]), (&"done".into(), &"an order".into()), "{answer}");
    service.kill().unwrap();
    service.wait().unwrap();
    let is = daemon.is();
    assert_eq!((is.starts, is.runs), (1, 1));
}
