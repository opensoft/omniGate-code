//! What omniSupervisor does by itself while a command runs: it measures, keeps a record of that, and
//! stops the command at its time.

use std::thread;
use std::time::Duration;

use serde_json::{Value, json};
use supervisor::engine::Shown;
use supervisor::list;
use supervisor::used::{Found, Line, Seen, Used};

use crate::world::*;

fn running(world: &World) -> Program {
    let program = world.program();
    program.watch();
    for step in [prepare(&job(1)), start(&job(1))] {
        assert_eq!(order(&program, &step)["class"], "done");
    }
    program
}

fn used(program: &Program) -> Value {
    order(program, &look(&job(1)))["attempt"]["used"].clone()
}

fn later(world: &World, by: i64) {
    world.is().now += by;
}

#[test]
fn the_newest_and_the_highest_values_are_in_the_answer() {
    let world = World::new();
    let program = running(&world);
    assert_eq!(used(&program), json!({"partly": []}), "nobody has looked yet");
    let checks = world.is().checks;
    program.watch();
    assert_eq!(world.is().checks, checks + 1, "each look is one at the machine too");
    for (processor, memory) in [(10, 1000), (400, 9000), (700, 500)] {
        later(&world, 1000);
        world.is().seen = seen(processor, memory);
        assert_eq!(program.measure(), Duration::from_secs(1));
    }
    let highest = json!({"cpu_ms": 700, "memory": 18_000, "processes": 3, "output": 9000});
    let newest =
        json!({"time": "2026-12-31T12:00:03.000Z", "cpu_ms": 700, "memory": 500, "processes": 1, "output": 500});
    assert_eq!(used(&program), json!({"newest": newest, "highest": highest, "partly": []}));
    later(&world, 1500);
    world.ends(&job(1), 0, false);
    program.watch();
    assert_eq!(program.measure(), Duration::from_secs(1), "nothing runs, so nothing is measured");
    later(&world, 60_000);
    let all = json!({"ms": 4500, "newest": newest, "highest": highest, "partly": []});
    assert_eq!(used(&program), all, "the time after its end does not count");
    // The record goes with the container. What it said stays, also after an end of omniSupervisor.
    assert_eq!(order(&program, &empty(&job(1)))["attempt"]["used"], all);
    assert!(world.is().records.is_empty());
    assert_eq!(order(&world.program(), &empty(&job(1)))["attempt"]["used"], all);
}

#[test]
fn the_highest_values_outlive_omnisupervisor_and_a_gap_is_named() {
    let world = World::new();
    let program = running(&world);
    world.is().seen = seen(10, 5000);
    program.measure();
    drop(program);
    let program = world.program();
    later(&world, 2000);
    world.is().seen = seen(20, 100);
    program.measure();
    let found = used(&program);
    assert_eq!((&found["highest"]["output"], &found["partly"]), (&json!(5000), &json!([])));
    later(&world, 2001);
    program.measure();
    // Linux itself keeps the highest of all the others.
    assert_eq!(used(&program)["partly"], json!(["output"]));
    later(&world, 2001);
    assert_eq!(used(&program)["partly"], json!(["cpu_ms", "memory", "processes", "output"]), "nobody looked lately");
    program.measure();
    assert_eq!(used(&program)["partly"], json!(["output"]));
    world.ends(&job(1), 0, false);
    later(&world, 3000);
    program.watch();
    assert_eq!(
        used(&program)["partly"],
        json!(["cpu_ms", "memory", "processes", "output"]),
        "its last part is not known"
    );
}

#[test]
fn what_linux_does_not_show_is_left_out() {
    let world = World::new();
    let program = running(&world);
    let mut some = seen(10, 1000);
    some[1] = Found::default();
    world.is().seen = some;
    program.measure();
    let found = used(&program);
    assert!(found["newest"].get("memory").is_none() && found["highest"].get("memory").is_none(), "{found}");
    // A value that is not shown any more is no newest one.
    world.is().seen = seen(10, 1000);
    program.measure();
    world.is().seen = some;
    later(&world, 1);
    program.measure();
    let found = used(&program);
    assert!(found["newest"].get("memory").is_none() && found["highest"]["memory"] == 2000, "{found}");
    // Linux may keep no highest value. Then the one that was seen counts.
    world.is().seen = seen(10, 9000).map(|found| Found { most: None, ..found });
    later(&world, 1);
    program.measure();
    assert_eq!(used(&program)["highest"]["memory"], 9000);
}

#[test]
fn the_record_counts_as_far_as_it_can_be_read() {
    let looked = |at: i64, value: i64| Line::Looked(at, [Found { now: Some(value), most: None }; 4]);
    let lines = [Line::Began(1000), looked(2000, 7), looked(3000, 5), Line::Ended(4000)];
    let text: Vec<_> = lines.iter().map(Line::write).collect();
    let all = json!(["cpu_ms", "memory", "processes", "output"]);
    let read = |text: &str| Used::read(text).write(1_000_000);
    assert!(text.iter().all(|line| line.ends_with('\n') && line.matches('\n').count() == 1));
    let whole = read(&text.concat());
    assert_eq!((&whole["ms"], &whole["partly"], &whole["highest"]["memory"]), (&json!(3000), &json!([]), &json!(7)));
    // A half line at the end, and a damaged one in between.
    let half = format!("{}{}", text[..3].concat(), &text[3][..9]);
    assert_eq!((&read(&half)["partly"], read(&half).get("ms")), (&all, None));
    let damaged = format!("{}{{\"at\":2000,\"cpu\n\n{{}}\n{}{}", text[0], text[2], text[3]);
    assert_eq!(read(&damaged)["partly"], json!([]), "from one look to the next it is not more than two seconds");
    assert_eq!(read(&format!("{}{}{}", text[0], looked(3001, 5).write(), text[3]))["partly"], all);
    // Nobody knows when it began, or the clock went back.
    assert_eq!(read(&text[1..].concat())["partly"], all);
    assert_eq!(read(&format!("{}{}{}{}", text[0], text[2], text[1], text[3]))["partly"], all);
    assert_eq!(read(""), json!({"partly": []}));
    // A second start of omniSupervisor changes neither moment.
    let twice = [text.concat(), Line::Began(3500).write(), Line::Ended(9000).write()].concat();
    assert_eq!(read(&twice)["ms"], 3000);
}

#[test]
fn a_record_that_cannot_be_written_is_said_and_no_other_work_starts() {
    let world = World::new();
    let program = running(&world);
    world.is().next = Some(("record", Trick::FaultBefore));
    program.measure();
    let answer = order(&program, &look(&job(1)));
    assert!(answer["not_fit"].to_string().contains("cannot be recorded"), "{answer}");
    assert_eq!(answer["attempt"]["running"], true, "the command goes on");
    program.measure();
    assert_eq!(order(&program, &look(&job(1)))["not_fit"], json!([]));
    // What an earlier omniSupervisor wrote is not forgotten because it cannot be read at first.
    world.is().seen = seen(10, 7000);
    program.measure();
    let program = world.program();
    program.watch();
    world.is().seen = seen(10, 100);
    world.is().next = Some(("recorded", Trick::FaultBefore));
    program.measure();
    assert_eq!(used(&program)["highest"]["output"], 7000);
}

#[test]
fn it_is_stopped_at_its_time_whatever_the_engine_does() {
    for deaf in [false, true] {
        let world = World::new();
        let program = running(&world);
        world.is().now = NOON + 599_400;
        assert_eq!(program.measure(), Duration::from_millis(600), "it comes again at that time");
        world.is().now = NOON + 600_000;
        world.is().deaf = deaf;
        // An order that asks the engine something and gets no answer for a while.
        let meeting = Meeting::new();
        thread::scope(|scope| {
            world.is().hold = Some(("show", meeting.clone()));
            scope.spawn(|| order(&program, &look(&job(1))));
            meeting.wait();
            let before = world.is().steps.len();
            program.measure();
            assert_eq!(world.is().steps[before..], ["measure", "record", "write", "kill"], "nobody asks the engine");
            assert!(matches!(world.is().containers[&job(1)], Shown::Ended { .. }));
            meeting.wait();
        });
        world.is().deaf = false;
        let answer = order(&program, &look(&job(1)));
        assert_eq!(answer["attempt"]["end"]["by"], "its time to stop", "{answer}");
        assert!(answer["attempt"].get("output").is_none(), "{answer}");
    }
}

#[test]
fn a_time_that_moves_while_it_is_measured_counts() {
    let world = World::new();
    let program = running(&world);
    let meeting = Meeting::new();
    world.is().hold = Some(("measure", meeting.clone()));
    thread::scope(|scope| {
        scope.spawn(|| program.measure());
        meeting.wait();
        assert_eq!(order(&program, &extend(&job(1), NOON + 900_000))["class"], "done");
        world.is().now = NOON + 700_000;
        meeting.wait();
    });
    program.watch();
    assert_eq!(world.is().containers[&job(1)], Shown::Runs);
    let entry = list::read(world.is().disk.as_ref().unwrap()).unwrap().remove(0);
    assert_eq!(entry.stopping, None);
}

#[test]
fn nothing_is_measured_before_the_command_begins_or_after_linux_has_ended() {
    let world = World::new();
    let program = world.program();
    program.watch();
    order(&program, &prepare(&job(1)));
    let meeting = Meeting::new();
    let measured = |program: &Program| {
        let before = world.is().steps.len();
        program.measure();
        world.is().steps[before..].contains(&"measure")
    };
    assert!(!measured(&program));
    world.is().hold = Some(("record", meeting.clone()));
    thread::scope(|scope| {
        scope.spawn(|| order(&program, &start(&job(1))));
        meeting.wait();
        assert_eq!(world.is().containers[&job(1)], Shown::Waits);
        world.is().now = NOON + 700_000;
        assert!(!measured(&program), "only the order itself judges its start");
        world.is().now = NOON;
        meeting.wait();
    });
    assert!(measured(&program));
    world.restart_linux(false);
    let program = world.program();
    world.is().now = NOON + 700_000;
    assert!(!measured(&program));
    program.watch();
    let answer = order(&program, &look(&job(1)));
    assert_eq!(answer["attempt"]["end"]["by"], "the end of Linux", "{answer}");
    assert!(answer["attempt"]["used"].get("ms").is_none(), "nobody knows when it ended: {answer}");
}

#[test]
fn a_use_that_is_not_on_the_disk_keeps_the_container() {
    let world = World::new();
    let program = running(&world);
    program.measure();
    world.ends(&job(1), 0, false);
    order(&program, &stop(&job(1)));
    world.is().full = true;
    let answer = order(&program, &empty(&job(1)));
    assert_eq!((&answer["class"], world.is().containers.len()), (&"failed".into(), 1), "{answer}");
    world.is().full = false;
    assert_eq!(order(&program, &empty(&job(1)))["class"], "done");
}

/// One value of each kind that says nothing about itself.
#[test]
fn nothing_that_was_not_measured_is_filled_in() {
    let mut used = Used::default();
    used.add(&Line::Began(0));
    used.add(&Line::Looked(500, Seen::default()));
    assert_eq!(used.write(600), json!({"partly": []}));
}
