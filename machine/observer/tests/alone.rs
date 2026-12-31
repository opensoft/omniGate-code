//! omniObserver alone, with a stand-in for the container engine.

use std::fs;
use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

struct Place {
    folder: PathBuf,
    program: Option<Child>,
}

impl Place {
    fn new(name: &str) -> Self {
        let folder = std::env::temp_dir().join(format!("omniobserver-{}-{name}", std::process::id()));
        fs::create_dir(&folder).unwrap();
        Place { folder, program: None }
    }

    fn begin(&mut self) {
        let mut program = Command::new(env!("CARGO_BIN_EXE_omniobserver"));
        let program = program.arg("watch").arg(self.folder.join("engine")).arg(self.folder.join("starts"));
        self.program = Some(program.stderr(Stdio::null()).spawn().unwrap());
    }

    fn kill(&mut self) {
        if let Some(mut program) = self.program.take() {
            program.kill().unwrap();
            program.wait().unwrap();
        }
    }

    /// The engine after a start of its own.
    fn engine(&self) -> UnixListener {
        let socket = self.folder.join("engine");
        let _ = fs::remove_file(&socket);
        UnixListener::bind(socket).unwrap()
    }

    fn lines(&self) -> Vec<Value> {
        let text = fs::read_to_string(self.folder.join("starts")).unwrap_or_default();
        text.lines().map(|line| serde_json::from_str(line).unwrap_or(Value::Null)).collect()
    }

    fn starts(&self) -> Vec<i64> {
        self.lines()
            .iter()
            .filter(|line| line["event"] == "start")
            .map(|line| line["time_nano"].as_i64().unwrap())
            .collect()
    }

    fn soon(&self, what: &str, see: impl Fn(&Self) -> bool) {
        let until = Instant::now() + Duration::from_secs(5);
        while !see(self) {
            assert!(Instant::now() < until, "{what} never came: {:?}", self.lines());
            thread::sleep(Duration::from_millis(2));
        }
    }
}

impl Drop for Place {
    fn drop(&mut self) {
        self.kill();
        let _ = fs::remove_dir_all(&self.folder);
    }
}

fn event(at: i64) -> Value {
    json!({
        "Type": "container", "Action": "start", "scope": "local", "time": at / 1_000_000_000, "timeNano": at,
        "Actor": {"ID": format!("c{at}"), "Attributes": {"image": "sha256:aa", "omnigate.job": "job-1", "omnigate.number": "1"}},
    })
}

fn raw(events: &[Value]) -> String {
    events.iter().map(|event| format!("{event}\n")).collect()
}

/// The next connection, or a failure when none comes.
fn accept(engine: &UnixListener) -> UnixStream {
    engine.set_nonblocking(true).unwrap();
    let until = Instant::now() + Duration::from_secs(5);
    loop {
        if let Ok((stream, _)) = engine.accept() {
            stream.set_nonblocking(false).unwrap();
            return stream;
        }
        assert!(Instant::now() < until, "nobody asks the engine");
        thread::sleep(Duration::from_millis(2));
    }
}

/// Takes one question, checks it and gives this answer. The connection stays open.
fn answer(engine: &UnixListener, live: bool, body: &str) -> UnixStream {
    let mut stream = accept(engine);
    let (mut head, mut byte) = (String::new(), [0]);
    while !head.ends_with("\r\n\r\n") {
        stream.read_exact(&mut byte).unwrap();
        head.push(byte[0].into());
    }
    let first = head.lines().next().unwrap();
    assert!(first.starts_with("GET /v1.52/events?since=0&") && first.ends_with(" HTTP/1.0"), "{first}");
    assert_eq!((first.contains("until="), first.contains("%22start%22")), (!live, live), "{first}");
    stream.write_all(format!("HTTP/1.0 200 OK\r\nApi-Version: 1.57\r\n\r\n{body}").as_bytes()).unwrap();
    stream
}

/// The engine remembers these events, and tells of them when somebody asks.
fn remembers(engine: &UnixListener, events: &[Value]) -> UnixStream {
    drop(answer(engine, false, &raw(events)));
    answer(engine, true, &raw(events))
}

#[test]
fn each_start_is_on_the_disk_once() {
    let mut place = Place::new("once");
    // It is there before the engine is.
    place.begin();
    thread::sleep(Duration::from_millis(60));
    let engine = place.engine();
    let mut live = remembers(&engine, &[event(1)]);
    place.soon("the event from before", |place| place.starts() == [1]);
    let second = event(2).to_string();
    live.write_all(&second.as_bytes()[..40]).unwrap();
    thread::sleep(Duration::from_millis(30));
    assert_eq!(place.starts(), [1], "half an event is none");
    live.write_all(format!("{}\n", &second[40..]).as_bytes()).unwrap();
    place.soon("the second event", |place| place.starts() == [1, 2]);
    // The engine ends in the middle of an event, and is there again.
    live.write_all(&event(3).to_string().as_bytes()[..50]).unwrap();
    drop((live, engine));
    place.soon("the end of the engine", |place| place.lines().last().unwrap()["event"] == "away");
    let engine = place.engine();
    let live = remembers(&engine, &[event(1), event(2), event(3), event(4)]);
    place.soon("what happened meanwhile", |place| place.starts() == [1, 2, 3, 4]);
    // This program ends by force, and comes back too.
    place.kill();
    drop(live);
    place.begin();
    let _live = remembers(&engine, &[event(4), event(5)]);
    place.soon("the newest event", |place| place.starts() == [1, 2, 3, 4, 5]);
    let lines = place.lines();
    assert_eq!(
        (&lines[1]["job"], &lines[1]["number"], &lines[1]["container"]),
        (&json!("job-1"), &json!("1"), &json!("c1"))
    );
    assert!(lines[1]["seen_ms"].as_i64().unwrap() > 1_700_000_000_000);
    let watching: Vec<_> = lines.iter().filter(|line| line["event"] == "watching").map(|line| &line["whole"]).collect();
    assert_eq!(watching, [true, true, true]);
    assert!(lines.iter().all(|line| line["event"] != "not readable"), "half an event is told again: {lines:?}");
    let mode = fs::metadata(place.folder.join("starts")).unwrap().permissions().mode() & 0o777;
    assert_eq!(mode, 0o600);
}

#[test]
fn a_gap_that_the_engine_does_not_remember_is_named() {
    let many = |from: i64| {
        (from..from + 256)
            .map(|at| json!({"Type": "container", "Action": "exec_die", "timeNano": at}))
            .collect::<Vec<_>>()
    };
    // How many events it remembers, and from which moment on. The file knows the moment 1000.
    for (events, whole) in
        [(many(1001), false), (many(1000), true), (many(900), true), (many(1001)[1..].to_vec(), true)]
    {
        let mut place = Place::new(&format!("gap-{}-{}", events.len(), events[0]["timeNano"]));
        let engine = place.engine();
        place.begin();
        let live = remembers(&engine, &[event(1000)]);
        place.soon("the first event", |place| place.starts() == [1000]);
        drop(live);
        drop(answer(&engine, false, &raw(&events)));
        let _live = answer(&engine, true, "");
        let count = |place: &Place| place.lines().iter().filter(|line| line["event"] == "watching").count();
        place.soon("the second connection", |place| count(place) == 2);
        assert_eq!(place.lines().last().unwrap()["whole"], whole, "{} events", events.len());
    }
}

#[test]
fn what_cannot_be_read_is_written_down_and_ends_nothing() {
    let mut place = Place::new("wrong");
    // The power failed in the middle of the last line.
    let half =
        format!("{}\n{{\"event\":\"start\",\"time_na", json!({"event": "start", "time_nano": 7, "container": "c7"}));
    fs::write(place.folder.join("starts"), half).unwrap();
    let engine = place.engine();
    place.begin();
    // An engine that refuses is asked again.
    let mut stream = accept(&engine);
    let _ = stream.read(&mut [0; 500]).unwrap();
    stream.write_all(b"HTTP/1.0 500 Internal\r\n\r\n").unwrap();
    drop(stream);
    let strange = [event(7), json!("nonsense"), json!({"Action": "start"}), event(8)];
    let _live = remembers(&engine, &strange);
    place.soon("the last event", |place| place.starts() == [7, 8]);
    let count = place.lines().iter().filter(|line| line["event"] == "not readable").count();
    assert_eq!(count, 2, "{:?}", place.lines());
}
