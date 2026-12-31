//! What each order does, what is refused, and what omniSupervisor does without an order.

use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::Duration;

use messages::canonical;
use serde_json::{Value, json};
use supervisor::engine::{Left, Shown};
use supervisor::list::{self, Begin, State};

use crate::world::*;

/// A program whose attempt 1 is prepared.
fn prepared(world: &World) -> Program {
    let program = world.program();
    let answer = order(&program, &prepare(&job(1)));
    assert_eq!((&answer["class"], &answer["attempt"]["state"]), (&"done".into(), &"prepared".into()), "{answer}");
    program
}

/// A program whose attempt 1 runs.
fn running(world: &World) -> Program {
    let program = prepared(world);
    let answer = order(&program, &start(&job(1)));
    assert_eq!((&answer["class"], &answer["attempt"]["running"]), (&"done".into(), &true.into()), "{answer}");
    program
}

fn reason(answer: &Value) -> &str {
    answer["reason"].as_str().unwrap_or_default()
}

fn kept(world: &World) -> Vec<list::Entry> {
    list::read(world.is().disk.as_ref().unwrap()).unwrap()
}

#[test]
fn one_job_goes_through() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    let answer = order(&program, &look(&of));
    assert_eq!(
        answer["attempt"],
        json!({
            "job": "job-1", "number": 1, "state": "started", "command": "ran", "running": true, "stop_at": "2026-12-31T12:10:00Z",
            "used": {"partly": []},
        })
    );
    assert_eq!((&answer["time"], &answer["linux"]), (&"2026-12-31T12:00:00.000Z".into(), &"start-1".into()));
    assert_eq!(answer["slot"]["empty"], false);
    world.ends(&of, 3, false);
    let answer = order(&program, &look(&of));
    let attempt = &answer["attempt"];
    assert_eq!(
        (&attempt["running"], &attempt["end"]),
        (&false.into(), &json!({"by": "the command itself", "exit": 3}))
    );
    assert_eq!(
        (&attempt["output"], &attempt["log"]),
        (&json!({"content": "done"}), &canonical::digest("printed").into())
    );
    let answer = order(&program, &empty(&of));
    assert_eq!((&answer["class"], &answer["slot"]), (&"done".into(), &json!({"empty": true, "left": []})));
    let attempt = &answer["attempt"];
    assert_eq!(
        (&attempt["state"], &attempt["command"], &attempt["end"]["exit"]),
        (&"closed".into(), &"ran".into(), &3.into())
    );
    assert_eq!((world.started(&of), world.ran(&of)), (1, 1));
}

#[test]
fn the_line_is_on_the_disk_before_the_start_with_its_time_to_stop() {
    let (world, of) = (World::new(), job(1));
    let program = prepared(&world);
    let meeting = Meeting::new();
    world.is().hold = Some(("start", meeting.clone()));
    thread::scope(|scope| {
        scope.spawn(|| order(&program, &start(&of)));
        meeting.wait();
        let line = kept(&world).remove(0);
        assert_eq!((line.state, line.begin, line.stop_at), (State::Started, Begin::Ordered, Some(NOON + 600_000)));
        meeting.wait();
    });
}

fn gone(_: Option<Shown>) {}

/// A name for the case, and what happens in it.
type Case = (&'static str, fn(&World, &Program));

/// The same, and what the refusal has to name.
type Reason = (&'static str, fn(&World, &Program), &'static str);

#[test]
fn a_start_is_refused_for_each_reason() {
    let reasons: [Reason; 13] = [
        ("closed by an order to stop", |_, program| drop(order(program, &stop(&job(1)))), "closed"),
        ("closed by an order to empty", |_, program| drop(order(program, &empty(&job(1)))), "closed"),
        ("the engine shows that it ran", |world, _| world.ends(&job(1), 0, false), "started already"),
        (
            "its container ended without its command",
            |world, _| gone(world.is().containers.insert(job(1), Shown::Dropped)),
            "closed",
        ),
        ("its container is gone", |world, _| gone(world.is().containers.remove(&job(1))), "not there"),
        ("the deadline is now", |world, _| world.is().now = NOON + 60_000, "deadline"),
        ("the deadline has passed", |world, _| world.is().now = NOON + 60_001, "deadline"),
        ("its time to stop has passed", |world, _| world.is().now = NOON + 600_000, "passed"),
        ("a setting differs", |world, _| world.is().setting = Some("it has a network"), "it has a network"),
        ("Linux shows another limit", |world, _| world.is().limit = Some("no limit on memory"), "no limit on memory"),
        ("the machine is not fit", |world, _| world.is().not_fit.push("a Windows folder".into()), "a Windows folder"),
        ("the engine gives no answer", |world, _| world.is().deaf = true, "no answer"),
        ("the line cannot be written", |world, _| world.is().full = true, "the disk is full"),
    ];
    for (name, change, why) in reasons {
        let world = World::new();
        let program = prepared(&world);
        change(&world, &program);
        let before = world.ran(&job(1));
        let answer = order(&program, &start(&job(1)));
        assert_eq!(answer["class"], "refused", "{name}: {answer}");
        assert!(reason(&answer).contains(why), "{name}: {answer}");
        assert_eq!(world.ran(&job(1)), before, "{name}");
        // Whatever it was, once it is over nothing of this attempt runs.
        assert_ne!(answer["attempt"]["running"], true, "{name}");
    }
}

#[test]
fn a_start_is_refused_after_another_start_of_linux() {
    let (world, of) = (World::new(), job(1));
    drop(prepared(&world));
    world.restart_linux(false);
    let program = world.program();
    let answer = order(&program, &start(&of));
    assert_eq!((&answer["class"], &answer["attempt"]["command"]), (&"refused".into(), &"did not run".into()));
    assert!(reason(&answer).contains("Linux has started again"), "{answer}");
    assert_eq!(world.started(&of), 0);
    assert_eq!(order(&program, &prepare(&of))["class"], "done", "it can be prepared again");
    assert_eq!(order(&program, &start(&of))["class"], "done");
    assert_eq!(world.ran(&of), 1);
}

#[test]
fn a_second_start_is_refused_and_the_first_one_goes_on() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    for again in [start(&of), prepare(&of)] {
        let answer = order(&program, &again);
        assert_eq!((&answer["class"], &answer["attempt"]["running"]), (&"refused".into(), &true.into()), "{answer}");
    }
    assert_eq!((world.started(&of), world.ran(&of)), (1, 1));
}

#[test]
fn a_limit_that_differs_closes_the_attempt_before_its_command_begins() {
    let (world, of) = (World::new(), job(1));
    let program = prepared(&world);
    world.is().limit = Some("no limit on processes");
    let attempt = order(&program, &start(&of))["attempt"].clone();
    assert_eq!((&attempt["state"], &attempt["command"]), (&"closed".into(), &"did not run".into()));
    assert_eq!(attempt["end"], json!({"by": "an unfinished start"}));
    assert_eq!((world.started(&of), world.ran(&of)), (1, 0));
    world.is().limit = None;
    assert_eq!(order(&program, &start(&of))["class"], "refused");
    assert_eq!(world.ran(&of), 0);
}

#[test]
fn a_setting_that_differs_is_noticed_while_the_sandbox_is_prepared() {
    let world = World::new();
    world.is().setting = Some("it starts again by itself");
    let program = world.program();
    let answer = order(&program, &prepare(&job(1)));
    assert_eq!((&answer["class"], &answer["attempt"]["state"]), (&"failed".into(), &"preparing".into()));
    assert!(reason(&answer).contains("it starts again by itself"));
    assert!(reason(&order(&program, &start(&job(1)))).contains("not prepared"));
}

#[test]
fn an_attempt_that_nobody_knew_is_closed_for_good() {
    for close in [stop, empty] {
        let (world, of) = (World::new(), job(1));
        let program = world.program();
        let answer = order(&program, &close(&of));
        assert_eq!((&answer["class"], &answer["attempt"]["state"]), (&"done".into(), &"closed".into()), "{answer}");
        assert_eq!(answer["attempt"]["command"], "did not run");
        let program = world.program();
        for late in [prepare(&of), start(&of), extend(&of, NOON + 700_000)] {
            assert_eq!(order(&program, &late)["class"], "refused", "{late}");
        }
        for known in [look(&of), stop(&of), empty(&of)] {
            assert_eq!(order(&program, &known)["class"], "done", "{known}");
        }
        assert_eq!(world.started(&of), 0);
    }
}

#[test]
fn only_an_order_to_extend_moves_the_time_to_stop_and_only_to_a_later_one() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    let time = |answer: &Value| (answer["class"].as_str().unwrap().to_owned(), answer["attempt"]["stop_at"].clone());
    let (first, later) = (json!("2026-12-31T12:10:00Z"), json!("2026-12-31T12:20:00Z"));
    assert_eq!(time(&order(&program, &extend(&of, NOON + 599_000))), ("refused".into(), first.clone()));
    assert_eq!(time(&order(&program, &extend(&of, NOON + 600_000))), ("done".into(), first.clone()));
    let mut more = extend(&of, NOON + 1_200_000);
    more["extend"]["memory"] = json!(1 << 30);
    assert_eq!(order(&program, &more)["class"], "refused", "an order that names another limit is none");
    assert_eq!(kept(&world)[0].stop_at, Some(NOON + 600_000));
    world.is().full = true;
    assert_eq!(time(&order(&program, &extend(&of, NOON + 1_200_000))), ("failed".into(), first));
    world.is().full = false;
    assert_eq!(time(&order(&program, &extend(&of, NOON + 1_200_000))), ("done".into(), later));
    assert_eq!(kept(&world)[0].stop_at, Some(NOON + 1_200_000), "it is on the disk before the answer");
    world.is().now = NOON + 1_199_999;
    program.watch();
    assert_eq!(order(&program, &look(&of))["attempt"]["running"], true);
    world.is().now = NOON + 1_200_000;
    assert_eq!(order(&program, &extend(&of, NOON + 9_000_000))["class"], "refused", "it comes too late");
}

#[test]
fn nothing_can_be_extended_that_does_not_run() {
    let cases: [Case; 3] = [
        ("it was not started", |_, _| ()),
        ("it ended", |world, program| {
            order(program, &start(&job(1)));
            world.ends(&job(1), 0, false);
        }),
        ("it was stopped", |_, program| {
            order(program, &start(&job(1)));
            order(program, &stop(&job(1)));
        }),
    ];
    for (name, change) in cases {
        let world = World::new();
        let program = prepared(&world);
        change(&world, &program);
        assert_eq!(order(&program, &extend(&job(1), NOON + 900_000))["class"], "refused", "{name}");
    }
}

#[test]
fn a_command_is_stopped_at_its_time_without_an_order() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    world.is().now = NOON + 599_999;
    program.watch();
    assert_eq!(world.is().containers[&of], Shown::Runs);
    world.is().now = NOON + 600_000;
    program.watch();
    assert_eq!(world.is().containers[&of], Shown::Ended { exit: Some(137), memory: false });
    let answer = order(&program, &look(&of));
    assert_eq!(answer["attempt"]["end"], json!({"by": "its time to stop", "exit": 137}));
    assert_eq!(answer["attempt"].get("output"), None, "nothing of the output is kept");
}

#[test]
fn it_is_stopped_at_its_time_when_the_engine_gives_no_answer() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    world.is().deaf = true;
    program.watch();
    assert_eq!(world.is().containers[&of], Shown::Runs, "a silent engine alone ends no healthy job");
    world.is().now = NOON + 600_000;
    program.watch();
    assert_ne!(world.is().containers[&of], Shown::Runs);
    let answer = order(&program, &stop(&of));
    assert_eq!(
        (&answer["class"], answer["attempt"].get("running")),
        (&"failed".into(), None),
        "nobody shows it yet: {answer}"
    );
    world.is().deaf = false;
    assert_eq!(order(&program, &stop(&of))["attempt"]["end"]["by"], "its time to stop");
}

#[test]
fn it_is_stopped_at_its_time_while_another_order_takes_long() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    let meeting = Meeting::new();
    world.is().hold = Some(("left", meeting.clone()));
    thread::scope(|scope| {
        scope.spawn(|| order(&program, &look(&of)));
        meeting.wait();
        world.is().now = NOON + 600_000;
        program.watch();
        assert_ne!(world.is().containers[&of], Shown::Runs);
        meeting.wait();
    });
}

#[test]
fn a_time_that_passed_while_omnisupervisor_was_down_counts_before_any_order() {
    let (world, of) = (World::new(), job(1));
    drop(running(&world));
    world.is().now = NOON + 603_000;
    let program = world.program();
    let answer = order(&program, &extend(&of, NOON + 900_000));
    assert_eq!((&answer["class"], &answer["attempt"]["running"]), (&"refused".into(), &false.into()));
    assert_eq!(answer["attempt"]["end"]["by"], "its time to stop");
}

#[test]
fn a_healthy_job_survives_ten_ends_of_omnisupervisor() {
    let (world, of) = (World::new(), job(1));
    drop(running(&world));
    for _ in 0..10 {
        world.program().watch();
        assert_eq!(world.is().containers[&of], Shown::Runs);
    }
    assert_eq!((world.started(&of), world.ran(&of)), (1, 1));
    let answer = order(&world.program(), &look(&of));
    assert_eq!((&answer["attempt"]["running"], &answer["not_fit"]), (&true.into(), &json!([])));
}

#[test]
fn an_order_to_stop_waits_for_no_other_order() {
    // While the container starts, while its limits are read, and while a sandbox is prepared.
    for (held, slow) in [("start", start(&job(1))), ("differs", start(&job(1))), ("make", prepare(&job(1)))] {
        let (world, of) = (World::new(), job(1));
        let program = prepared(&world);
        let meeting = Meeting::new();
        world.is().hold = Some((held, meeting.clone()));
        thread::scope(|scope| {
            let slow = scope.spawn(|| order(&program, &slow));
            meeting.wait();
            let answer = order(&program, &stop(&of));
            assert_eq!(
                (&answer["class"], &answer["attempt"]["state"]),
                (&"done".into(), &"closed".into()),
                "{held}: {answer}"
            );
            program.watch();
            meeting.wait();
            assert_eq!(slow.join().unwrap()["class"], "refused", "{held}");
        });
        assert_eq!(world.ran(&of), 0, "{held}: its command never begins");
        let answer = order(&program, &empty(&of));
        assert_eq!(
            (&answer["class"], &answer["attempt"]["command"]),
            (&"done".into(), &"did not run".into()),
            "{held}: {answer}"
        );
        assert_eq!(answer["slot"]["empty"], true, "{held}");
    }
}

#[test]
fn a_look_during_a_start_ends_nothing() {
    for held in ["start", "differs", "let go"] {
        let (world, of) = (World::new(), job(1));
        let program = prepared(&world);
        if held == "differs" {
            // The first one is before the line, and the second one while the container waits.
            let meeting = Meeting::new();
            world.is().hold = Some(("differs", meeting.clone()));
            thread::scope(|scope| {
                let slow = scope.spawn(|| order(&program, &start(&of)));
                meeting.wait();
                program.watch();
                world.is().hold = Some(("differs", meeting.clone()));
                meeting.wait();
                meeting.wait();
                assert_eq!(world.is().containers[&of], Shown::Waits);
                program.watch();
                meeting.wait();
                assert_eq!(slow.join().unwrap()["class"], "done");
            });
        } else if held == "start" {
            let meeting = Meeting::new();
            world.is().hold = Some((held, meeting.clone()));
            thread::scope(|scope| {
                let slow = scope.spawn(|| order(&program, &start(&of)));
                meeting.wait();
                program.watch();
                meeting.wait();
                assert_eq!(slow.join().unwrap()["class"], "done");
            });
        } else {
            assert_eq!(order(&program, &start(&of))["class"], "done");
            program.watch();
        }
        assert_eq!(world.is().containers[&of], Shown::Runs, "{held}");
    }
}

#[test]
fn an_old_look_ends_no_job_that_began_in_the_meantime() {
    let (world, of) = (World::new(), job(1));
    let program = prepared(&world);
    let meeting = Meeting::new();
    // The answer of the engine is on its way, and says that the container was never started.
    world.is().hold = Some(("shown", meeting.clone()));
    thread::scope(|scope| {
        let watch = scope.spawn(|| program.watch());
        meeting.wait();
        assert_eq!(order(&program, &start(&of))["class"], "done");
        meeting.wait();
        watch.join().unwrap();
    });
    assert_eq!(kept(&world)[0].end, None);
    program.watch();
    assert_eq!(world.is().containers[&of], Shown::Runs);
}

#[test]
fn an_order_waits_until_the_one_before_it_is_done() {
    let world = World::new();
    let program = world.program();
    let meeting = Meeting::new();
    world.is().hold = Some(("make", meeting.clone()));
    thread::scope(|scope| {
        let first = scope.spawn(|| order(&program, &prepare(&job(1))));
        meeting.wait();
        let second = scope.spawn(|| order(&program, &json!({"look": {}})));
        thread::sleep(Duration::from_millis(100));
        assert!(!second.is_finished());
        meeting.wait();
        assert_eq!(first.join().unwrap()["class"], "done");
        assert_eq!(second.join().unwrap()["slot"]["left"], json!(["the container of attempt 1 of job-1"]));
    });
}

#[test]
fn a_time_that_passes_during_an_order_to_extend_still_counts() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    let meeting = Meeting::new();
    // Nothing is late when the engine looks. The next question to it is how the command is now.
    world.is().hold = Some(("shown", meeting.clone()));
    world.is().ticks = vec![NOON + 599_999, NOON + 600_000];
    thread::scope(|scope| {
        let slow = scope.spawn(|| order(&program, &extend(&of, NOON + 900_000)));
        meeting.wait();
        meeting.wait();
        assert_eq!(slow.join().unwrap()["class"], "refused");
    });
}

#[test]
fn a_container_that_ran_and_that_the_list_does_not_know_stays_as_it_is() {
    let (world, of) = (World::new(), job(1));
    world.ends(&of, 0, false);
    let program = world.program();
    let answer = order(&program, &prepare(&of));
    assert_eq!((&answer["class"], &answer["attempt"]["command"]), (&"refused".into(), &"ran".into()), "{answer}");
    assert!(world.is().containers.contains_key(&of), "it is all that shows that the command ran");
}

#[test]
fn a_command_that_began_although_its_start_failed_is_ended() {
    let (world, of) = (World::new(), job(1));
    let program = prepared(&world);
    world.is().next = Some(("let go", Trick::FaultAfter));
    let answer = order(&program, &start(&of));
    let attempt = &answer["attempt"];
    assert_eq!((&answer["class"], &attempt["state"]), (&"failed".into(), &"closed".into()), "{answer}");
    assert_eq!((&attempt["command"], &attempt["running"]), (&"ran".into(), &false.into()));
    assert_eq!(attempt["end"]["by"], "an unfinished start");
}

#[test]
fn a_start_that_nothing_shows_any_more_may_have_let_the_command_run() {
    let (world, of) = (World::new(), job(1));
    let program = prepared(&world);
    world.is().next = Some(("start", Trick::EndsAfter));
    assert!(unless_ended(|| order(&program, &start(&of))).is_none());
    world.is().containers.clear();
    let answer = order(&world.program(), &look(&of));
    let attempt = &answer["attempt"];
    assert_eq!((&attempt["state"], &attempt["command"]), (&"closed".into(), &"may have run".into()));
    assert_eq!(attempt["end"]["by"], "not known");
}

#[test]
fn a_list_that_cannot_be_read_ends_what_runs_and_refuses_every_start() {
    for damage in [None, Some(b"{}".to_vec())] {
        let (world, of) = (World::new(), job(1));
        drop(running(&world));
        world.is().disk = damage.clone();
        let program = world.program();
        program.watch();
        assert_ne!(world.is().containers[&of], Shown::Runs, "nobody knows its time to stop");
        for late in [prepare(&job(2)), start(&job(2)), start(&of), extend(&of, NOON + 900_000)] {
            let answer = order(&program, &late);
            assert_eq!(answer["class"], "refused", "{answer}");
            assert!(answer["not_fit"][0].as_str().unwrap().contains("cannot be read"), "{answer}");
        }
        for close in [stop, empty] {
            let answer = order(&program, &close(&of));
            assert_eq!(
                (&answer["class"], &answer["attempt"]["command"]),
                (&"failed".into(), &"ran".into()),
                "{answer}"
            );
            assert!(world.is().containers.contains_key(&of), "its container is all that shows that it ran");
        }
        // Without the list nobody can say that another attempt never ran.
        assert_eq!(order(&program, &stop(&job(2)))["attempt"]["command"], "may have run");
        assert_eq!(world.is().disk, damage, "it is not replaced by a new one");
    }
}

#[test]
fn what_ended_a_command_is_named() {
    let cases: [Case; 3] = [
        ("the command itself", |world, _| world.ends(&job(1), 137, false)),
        ("the memory limit", |world, _| world.ends(&job(1), 1, true)),
        ("not known", |world, _| gone(world.is().containers.remove(&job(1)))),
    ];
    for (by, change) in cases {
        // Each order is the first one that notices the end.
        for step in [look, stop, empty] {
            let world = World::new();
            let program = running(&world);
            change(&world, &program);
            for step in [step, stop, empty] {
                let answer = order(&program, &step(&job(1)));
                let (end, command) = (&answer["attempt"]["end"]["by"], &answer["attempt"]["command"]);
                assert_eq!((end, command), (&by.into(), &"ran".into()), "{answer}");
            }
        }
    }
    let world = World::new();
    let program = running(&world);
    let answer = order(&program, &stop(&job(1)));
    assert_eq!(
        (&answer["class"], &answer["attempt"]["end"]),
        (&"done".into(), &json!({"by": "an order", "exit": 137}))
    );
}

#[test]
fn the_end_of_linux_is_no_outcome_and_the_engine_starts_nothing_again() {
    for revived in [false, true] {
        let (world, of) = (World::new(), job(1));
        drop(running(&world));
        world.restart_linux(false);
        if revived {
            world.is().containers.insert(of.clone(), Shown::Runs);
        }
        let program = world.program();
        program.watch();
        assert_ne!(world.is().containers[&of], Shown::Runs, "a second start by the engine is ended at once");
        let answer = order(&program, &look(&of));
        assert_eq!(
            (&answer["attempt"]["end"]["by"], &answer["attempt"]["command"]),
            (&"the end of Linux".into(), &"ran".into())
        );
        assert_eq!(answer["attempt"].get("output"), None);
    }
}

#[test]
fn a_container_that_no_list_names_is_ended_at_the_start() {
    let world = World::new();
    world.is().containers.insert(job(9), Shown::Runs);
    let program = world.program();
    program.watch();
    assert_ne!(world.is().containers[&job(9)], Shown::Runs);
    let answer = order(&program, &prepare(&job(1)));
    assert!(reason(&answer).contains("attempt 9"), "the slot is not empty: {answer}");
}

#[test]
fn a_command_that_cannot_be_ended_is_not_said_to_have_ended() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    world.is().stubborn = true;
    for step in [stop, empty] {
        let answer = order(&program, &step(&of));
        assert_eq!((&answer["class"], &answer["attempt"]["running"]), (&"failed".into(), &true.into()), "{answer}");
        assert_eq!(answer["attempt"].get("end"), None);
    }
    program.watch();
    assert_eq!(order(&program, &look(&job(2)))["not_fit"], json!(["it still runs"]));
    world.is().stubborn = false;
    program.watch();
    let answer = order(&program, &empty(&of));
    assert_eq!(
        (&answer["class"], &answer["attempt"]["end"]["by"], &answer["not_fit"]),
        (&"done".into(), &"an order".into(), &json!([]))
    );
}

#[test]
fn the_slot_counts_as_empty_only_after_a_look_that_found_nothing() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    world.is().sticky = true;
    let answer = order(&program, &empty(&of));
    assert_eq!((&answer["class"], &answer["slot"]["empty"]), (&"failed".into(), &false.into()), "{answer}");
    world.is().sticky = false;
    // A process that belongs to nobody any more.
    world.is().others.push(Left { of: None, what: "a process\n".into() });
    let answer = order(&program, &empty(&of));
    assert_eq!(
        (&answer["class"], &answer["slot"]),
        (&"failed".into(), &json!({"empty": false, "left": ["a process"]})),
        "{answer}"
    );
    assert!(reason(&order(&program, &prepare(&job(2)))).contains("a process"));
    world.is().deaf = true;
    assert_eq!(order(&program, &empty(&of))["slot"]["empty"], false, "without an answer nothing is empty");
    world.is().deaf = false;
    world.is().others.clear();
    let answer = order(&program, &empty(&of));
    assert_eq!(
        (&answer["class"], &answer["slot"]["empty"], &answer["attempt"]["command"]),
        (&"done".into(), &true.into(), &"ran".into())
    );
    assert_eq!(order(&program, &prepare(&job(2)))["class"], "done");
}

#[test]
fn an_end_that_is_not_on_the_disk_is_not_confirmed() {
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    world.is().full = true;
    for step in [stop(&of), empty(&of)] {
        let answer = order(&program, &step);
        assert_eq!((&answer["class"], &answer["attempt"]["running"]), (&"failed".into(), &false.into()), "{answer}");
    }
    let answer = order(&program, &look(&of));
    assert!(world.is().containers.contains_key(&of), "the container stays, because the disk does not know the end");
    assert!(answer["not_fit"][0].as_str().unwrap().contains("the disk is full"));
    world.is().full = false;
    program.watch();
    assert_eq!(kept(&world)[0].state, State::Closed, "the list is written as soon as the disk takes it");
    assert_eq!(order(&program, &empty(&of))["class"], "done");
}

#[test]
fn one_slot_holds_one_attempt() {
    let world = World::new();
    let program = prepared(&world);
    assert!(reason(&order(&program, &prepare(&job(2)))).contains("attempt 1 of job-1 is still open"));
    order(&program, &stop(&job(1)));
    assert!(reason(&order(&program, &prepare(&job(2)))).contains("the slot is not empty"));
    order(&program, &empty(&job(1)));
    assert_eq!(order(&program, &prepare(&job(2)))["class"], "done");
}

#[test]
fn preparing_again_takes_the_place_of_the_earlier_preparation() {
    let (world, of) = (World::new(), job(1));
    let program = prepared(&world);
    let mut other = prepare(&of);
    other["prepare"]["command"]["run"] = json!(["/bin/other"]);
    assert_eq!(order(&program, &other)["class"], "done");
    assert_eq!(kept(&world)[0].command, Some(other["prepare"]["command"].clone()));
    assert_eq!(kept(&world).len(), 1);
    assert_eq!(order(&program, &start(&of))["class"], "done");
}

#[test]
fn the_inputs_are_those_that_the_command_names() {
    let program = World::new().program();
    for inputs in [json!({}), json!({"other": "a"}), json!({"brief": "a", "other": "b"})] {
        let mut order_ = prepare(&job(1));
        order_["prepare"]["inputs"] = inputs;
        let answer = order(&program, &order_);
        assert_eq!((&answer["class"], &answer["attempt"]["state"]), (&"refused".into(), &"not known".into()));
        assert!(reason(&answer).contains("inputs"));
    }
}

#[test]
fn an_output_that_cannot_be_used_is_not_passed_on() {
    for (text, why) in [
        (Err("it is a link".to_owned()), "a link"),
        (Ok("a\0b".to_owned()), "NUL"),
        (Ok("é".repeat(1_000_001)), "1000000"),
    ] {
        let (world, of) = (World::new(), job(1));
        let program = running(&world);
        world.is().text = text;
        world.ends(&of, 0, false);
        let answer = order(&program, &look(&of));
        assert_eq!(answer["class"], "done");
        assert!(answer["attempt"]["output"]["unusable"].as_str().unwrap().contains(why), "{answer}");
    }
    let (world, of) = (World::new(), job(1));
    let program = running(&world);
    world.is().text = Ok("é".repeat(1_000_000));
    world.ends(&of, 0, false);
    assert_eq!(
        order(&program, &look(&of))["attempt"]["output"]["content"].as_str().unwrap().chars().count(),
        1_000_000
    );
}

#[test]
fn what_is_no_order_is_refused_and_changes_nothing() {
    let world = World::new();
    let program = prepared(&world);
    let steps = world.is().steps.len();
    let attempt = json!({"job": "job-1", "number": 1});
    let wrong = [
        json!({}),
        json!([]),
        json!({"restart": {"attempt": attempt}}),
        json!({"stop": {"attempt": attempt}, "look": {}}),
        json!({"stop": {}}),
        json!({"stop": {"attempt": {"job": "job-1", "number": 0}}}),
        json!({"start": {"attempt": attempt, "start_by": "2026-12-31T12:01:00Z"}}),
        json!({"start": {"attempt": attempt, "start_by": "2026-12-31T12:01:00Z", "stop_at": "2026-12-31T25:00:00Z"}}),
        json!({"empty": {"attempt": attempt, "force": true}}),
    ];
    for wrong in &wrong {
        assert!(reason(&order(&program, wrong)).contains("this is no order"), "{wrong}");
    }
    for raw in [&b""[..], b"stop", b" {\"look\":{}}", b"{\"look\":{}}\n", b"\xff"] {
        let answer = canonical::read(&program.carry_out(raw)).unwrap();
        assert_eq!(answer["class"], "refused", "{raw:?}");
    }
    assert_eq!(world.is().steps.len(), steps, "neither the engine nor the disk was asked");
}

#[test]
fn a_look_at_the_machine_needs_no_attempt() {
    let world = World::new();
    let program = world.program();
    let answer = order(&program, &json!({"look": {}}));
    assert_eq!(
        (&answer["class"], &answer["slot"]["empty"], answer.get("attempt")),
        (&"done".into(), &true.into(), None)
    );
    let answer = order(&program, &look(&job(1)));
    assert_eq!(
        (&answer["attempt"]["state"], &answer["attempt"]["command"]),
        (&"not known".into(), &"did not run".into())
    );
    assert_eq!(kept(&world), [], "a look adds nothing to the list");
}

#[test]
fn a_time_that_passes_while_the_container_starts_still_counts() {
    for (time, why) in [(NOON + 60_000, "the start deadline"), (NOON + 600_000, "deadline")] {
        let (world, of) = (World::new(), job(1));
        let program = prepared(&world);
        let meeting = Meeting::new();
        world.is().hold = Some(("start", meeting.clone()));
        let answer = thread::scope(|scope| {
            let slow = scope.spawn(|| order(&program, &start(&of)));
            meeting.wait();
            world.is().now = time;
            meeting.wait();
            slow.join().unwrap()
        });
        assert!(answer["class"] == "refused" && reason(&answer).contains(why), "{answer}");
        assert_eq!((world.ran(&of), &answer["attempt"]["command"]), (0, &"did not run".into()));
    }
}

#[test]
fn a_command_without_a_list_and_without_the_engine_is_ended_by_linux() {
    let (world, of) = (World::new(), job(1));
    drop(running(&world));
    world.is().disk = None;
    world.is().deaf = true;
    let program = world.program();
    program.watch();
    assert_ne!(world.is().containers[&of], Shown::Runs);
    let answer = order(&program, &json!({"look": {}}));
    assert_eq!((&answer["class"], &answer["slot"]["empty"]), (&"failed".into(), &false.into()));
    assert!(answer["not_fit"].as_array().unwrap().iter().any(|why| why.as_str().unwrap().contains("not compared")));
}

#[test]
fn a_watch_that_never_rests_ends_no_healthy_job() {
    let world = World::new();
    let program = world.program();
    let done = AtomicBool::new(false);
    thread::scope(|scope| {
        for _ in 0..3 {
            scope.spawn(|| {
                while !done.load(Ordering::Relaxed) {
                    program.watch();
                }
            });
        }
        let rounds = || {
            for number in 1..=60 {
                let of = job(number);
                for (step, runs) in [(prepare(&of), false), (start(&of), true), (look(&of), true), (empty(&of), false)]
                {
                    let answer = order(&program, &step);
                    if answer["class"] != "done" || answer["attempt"]["running"] != runs {
                        return Some(answer);
                    }
                }
            }
            None
        };
        let wrong = rounds();
        done.store(true, Ordering::Relaxed);
        assert_eq!(wrong, None);
    });
    let runs = world.is().runs.clone();
    assert!(runs.len() == 60 && runs.is_sorted_by(|one, next| one < next), "each command began once");
}
