//! omniSupervisor is ended before and after each single step, or the step gives a fault. After that
//! the same orders come again. The stand-in counts what really started.

use crate::world::*;
use serde_json::Value;
use supervisor::engine::Shown;

/// An answer may know less than what happened, and never says something else.
fn honest(world: &World, answer: &Value, when: &str) {
    let of = job(1);
    let said = &answer["attempt"]["command"];
    let ran = world.ran(&of) > 0;
    assert!(said != "did not run" || !ran, "{when}: the command ran, and the answer is {answer}");
    assert!(said != "ran" || ran, "{when}: the command did not run, and the answer is {answer}");
    let own = answer["attempt"]["end"]["by"] == "the command itself";
    assert!(!own || world.is().itself, "{when}: something else ended it, and the answer is {answer}");
}

fn at_most_once(world: &World, when: &str) {
    let of = job(1);
    let (started, ran) = (world.started(&of), world.ran(&of));
    assert!(started <= 1 && ran <= 1, "{when}: its container started {started} times and its command ran {ran} times");
}

/// One attempt from its preparation to the empty slot. The command ends by itself on the way.
fn whole(world: &World) {
    let of = job(1);
    let program = world.program();
    program.watch();
    for step in [Some(prepare(&of)), Some(start(&of)), None, Some(look(&of)), Some(empty(&of))] {
        match step {
            Some(step) => honest(world, &order(&program, &step), "on the way"),
            None => {
                let mut things = world.is();
                if things.containers.get(&of) == Some(&Shown::Runs) {
                    things.containers.insert(of.clone(), Shown::Ended { exit: Some(0), memory: false });
                    things.itself = true;
                }
            }
        }
        program.measure();
        program.watch();
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum Then {
    /// Only omniSupervisor starts again.
    Goes,
    /// Linux starts again.
    Restarts,
    /// Linux starts again after a power cut, and the newest files are gone.
    Forgets,
    /// Linux starts again, and the engine starts the container by itself.
    Revives,
}

#[test]
fn no_interruption_leads_to_a_second_start_or_a_wrong_word() {
    let steps = {
        let world = World::new();
        whole(&world);
        assert_eq!((world.started(&job(1)), world.ran(&job(1))), (1, 1));
        world.is().steps.len()
    };
    assert!(steps > 25, "only {steps} steps were found");
    let mut never = 0;
    for at in 1..=steps {
        for trick in TRICKS {
            for then in [Then::Goes, Then::Restarts, Then::Forgets, Then::Revives] {
                let world = World::new();
                world.is().trick = Some((at, trick));
                let ended = unless_ended(|| whole(&world)).is_none();
                let when = {
                    let things = world.is();
                    format!("{trick:?} at step {at} ({}), then {then:?}", things.steps[at - 1])
                };
                assert_eq!(ended, matches!(trick, Trick::EndsBefore | Trick::EndsAfter), "{when}");
                match then {
                    Then::Goes => {}
                    Then::Restarts | Then::Revives => world.restart_linux(false),
                    Then::Forgets => world.restart_linux(true),
                }
                let of = job(1);
                if then == Then::Revives {
                    let mut things = world.is();
                    if let Some(shown @ Shown::Ended { .. }) = things.containers.get_mut(&of) {
                        *shown = Shown::Runs;
                    }
                }
                let program = world.program();
                program.watch();
                if then != Then::Goes {
                    let shown = world.is().containers.get(&of).copied();
                    assert!(!matches!(shown, Some(Shown::Runs | Shown::Waits)), "{when}: it runs in another Linux");
                }
                honest(&world, &order(&program, &look(&of)), &when);
                // The same orders again, as if nobody had noticed anything.
                let again = order(&program, &start(&of));
                honest(&world, &again, &when);
                at_most_once(&world, &when);
                honest(&world, &order(&program, &prepare(&of)), &when);
                honest(&world, &order(&program, &start(&of)), &when);
                at_most_once(&world, &when);
                let emptied = order(&program, &empty(&of));
                honest(&world, &emptied, &when);
                assert_eq!(
                    (&emptied["class"], &emptied["slot"]["empty"]),
                    (&"done".into(), &true.into()),
                    "{when}: {emptied}"
                );
                assert_eq!(emptied["not_fit"], serde_json::json!([]), "{when}");
                assert!(world.is().containers.is_empty(), "{when}");
                for late in [prepare(&of), start(&of)] {
                    assert_eq!(order(&program, &late)["class"], "refused", "{when}");
                }
                at_most_once(&world, &when);
                never += usize::from(world.ran(&of) == 0);
                // The next attempt finds nothing of this one.
                let next = job(2);
                assert_eq!(order(&program, &prepare(&next))["class"], "done", "{when}");
                assert_eq!(order(&program, &start(&next))["attempt"]["running"], true, "{when}");
                assert_eq!(world.ran(&next), 1, "{when}");
            }
        }
    }
    assert!(never > 0, "some interruptions keep the command from beginning");
}

#[test]
fn an_interrupted_preparation_is_made_again_and_the_job_runs() {
    let of = job(1);
    let steps = {
        let world = World::new();
        order(&world.program(), &prepare(&of));
        world.is().steps.len()
    };
    for at in 1..=steps {
        for trick in TRICKS {
            let world = World::new();
            world.is().trick = Some((at, trick));
            let _ = unless_ended(|| order(&world.program(), &prepare(&of)));
            let program = world.program();
            assert_eq!(order(&program, &prepare(&of))["attempt"]["state"], "prepared", "{trick:?} at step {at}");
            let started = order(&program, &start(&of));
            assert_eq!((&started["class"], world.ran(&of)), (&"done".into(), 1), "{trick:?} at step {at}: {started}");
        }
    }
}
