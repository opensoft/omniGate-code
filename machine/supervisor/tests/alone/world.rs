//! A stand-in for Docker, for Linux and for the disk. It counts what really happened, and it can end
//! omniSupervisor or give a fault before or after each single step.

use std::collections::BTreeMap;
use std::io;
use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use messages::formats::{Format, problem};
use messages::{canonical, moments};
use serde_json::{Map, Value, json};
use supervisor::engine::{Engine, Fault, Host, Left, Output, Shown};
use supervisor::list::{self, Attempt, Disk};
use supervisor::orders::Supervisor;
use supervisor::used::{Found, Seen};

pub type Program = Supervisor<World, World, World>;

/// 2026-12-31T12:00:00Z
pub const NOON: i64 = 1_798_718_400_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Trick {
    /// omniSupervisor ends by force before the step has any effect, or right after it.
    EndsBefore,
    EndsAfter,
    /// The step gives a fault, and nothing happened or it happened all the same.
    FaultBefore,
    FaultAfter,
}

pub const TRICKS: [Trick; 4] = [Trick::EndsBefore, Trick::EndsAfter, Trick::FaultBefore, Trick::FaultAfter];

/// Where two threads meet. A test whose other thread never comes fails, and does not wait for ever.
#[derive(Default)]
pub struct Meeting(Mutex<usize>, Condvar);

impl Meeting {
    pub fn new() -> Arc<Self> {
        Arc::default()
    }

    pub fn wait(&self) {
        let mut came = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        *came += 1;
        let both = (*came).next_multiple_of(2);
        self.1.notify_all();
        let (came, _) = self.1.wait_timeout_while(came, Duration::from_secs(5), |came| *came < both).unwrap();
        let met = *came >= both;
        drop(came);
        assert!(met, "nobody came");
    }
}

/// What a panic carries when the test ended omniSupervisor on purpose.
struct Ended;

pub struct Things {
    pub now: i64,
    /// What the next looks at the clock show, before `now` counts again.
    pub ticks: Vec<i64>,
    pub linux: u32,
    pub disk: Option<Vec<u8>>,
    pub containers: BTreeMap<Attempt, Shown>,
    /// The engine's own events: each container that started, and each command that began.
    pub starts: Vec<Attempt>,
    pub runs: Vec<Attempt>,
    /// A command ended by itself.
    pub itself: bool,
    /// Every step so far, and the trick for one of them.
    pub steps: Vec<&'static str>,
    pub trick: Option<(usize, Trick)>,
    /// The engine gives no answer. Linux can still end a container.
    pub deaf: bool,
    /// The disk takes nothing.
    pub full: bool,
    /// This cannot be ended, not even by Linux.
    pub stubborn: bool,
    /// The files of a container cannot be removed.
    pub sticky: bool,
    /// What differs before the container runs, and what Linux shows once it does.
    pub setting: Option<&'static str>,
    pub limit: Option<&'static str>,
    pub not_fit: Vec<String>,
    /// How often omniSupervisor looked at the machine again.
    pub checks: usize,
    pub others: Vec<Left>,
    /// What Linux shows of a command that runs, and the record of that for each container.
    pub seen: Seen,
    pub records: BTreeMap<Attempt, String>,
    pub text: Result<String, String>,
    /// The step with this name says that it was reached, and then waits. `shown` is the moment after
    /// the engine has looked and before its answer arrives.
    pub hold: Option<(&'static str, Arc<Meeting>)>,
    /// The trick for the next step with this name.
    pub next: Option<(&'static str, Trick)>,
}

#[derive(Clone)]
pub struct World(Arc<Mutex<Things>>);

pub fn job(number: i64) -> Attempt {
    Attempt { job: "job-1".to_owned(), number }
}

impl World {
    pub fn new() -> Self {
        let things = Things {
            now: NOON,
            ticks: vec![],
            linux: 1,
            disk: Some(list::write(&[]).unwrap()),
            containers: BTreeMap::new(),
            starts: vec![],
            runs: vec![],
            itself: false,
            steps: vec![],
            trick: None,
            deaf: false,
            full: false,
            stubborn: false,
            sticky: false,
            setting: None,
            limit: None,
            not_fit: vec![],
            checks: 0,
            others: vec![],
            seen: seen(10, 1000),
            records: BTreeMap::new(),
            text: Ok("done".to_owned()),
            hold: None,
            next: None,
        };
        World(Arc::new(Mutex::new(things)))
    }

    pub fn is(&self) -> MutexGuard<'_, Things> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// omniSupervisor after a start of its own, before it took an order.
    pub fn program(&self) -> Program {
        Supervisor::new(self.clone(), self.clone(), self.clone())
    }

    fn step<T>(&self, name: &'static str, effect: impl FnOnce(&mut Things) -> Result<T, Fault>) -> Result<T, Fault> {
        self.wait_at(name);
        let mut things = self.is();
        things.steps.push(name);
        let numbered = things.trick.filter(|(at, _)| *at == things.steps.len()).map(|(_, trick)| trick);
        let trick = numbered.or(things.next.take_if(|(next, _)| *next == name).map(|(_, trick)| trick));
        let done = match trick {
            Some(Trick::EndsBefore | Trick::FaultBefore) => Err("a fault before it".to_owned()),
            _ => effect(&mut things),
        };
        drop(things);
        match trick {
            Some(Trick::EndsBefore | Trick::EndsAfter) => resume_unwind(Box::new(Ended)),
            Some(Trick::FaultAfter) => Err("a fault after it".to_owned()),
            _ => done,
        }
    }

    fn wait_at(&self, name: &str) {
        let hold = {
            let mut things = self.is();
            if things.hold.as_ref().is_some_and(|(held, _)| *held == name) { things.hold.take() } else { None }
        };
        if let Some((_, barrier)) = hold {
            barrier.wait();
            barrier.wait();
        }
    }

    /// The engine, which may give no answer.
    fn ask<T>(&self, name: &'static str, effect: impl FnOnce(&mut Things) -> Result<T, Fault>) -> Result<T, Fault> {
        self.step(
            name,
            |things| if things.deaf { Err("the engine gives no answer".to_owned()) } else { effect(things) },
        )
    }

    /// Linux ends and starts again. Whatever ran has ended. `forgetful` says that the disk lost the
    /// file that let the command go, because the power failed right after it.
    pub fn restart_linux(&self, forgetful: bool) {
        let mut things = self.is();
        things.linux += 1;
        for shown in things.containers.values_mut() {
            *shown = match *shown {
                Shown::Runs if !forgetful => Shown::Ended { exit: Some(255), memory: false },
                Shown::Runs | Shown::Waits => Shown::Dropped,
                other => other,
            };
        }
    }

    pub fn ends(&self, of: &Attempt, exit: i64, memory: bool) {
        let mut things = self.is();
        things.containers.insert(of.clone(), Shown::Ended { exit: Some(exit), memory });
        things.itself = true;
    }

    pub fn ran(&self, of: &Attempt) -> usize {
        self.is().runs.iter().filter(|found| *found == of).count()
    }

    pub fn started(&self, of: &Attempt) -> usize {
        self.is().starts.iter().filter(|found| *found == of).count()
    }
}

/// `None` when the test ended omniSupervisor on the way.
pub fn unless_ended<T>(run: impl FnOnce() -> T) -> Option<T> {
    match catch_unwind(AssertUnwindSafe(run)) {
        Ok(found) => Some(found),
        Err(why) if why.is::<Ended>() => None,
        Err(why) => resume_unwind(why),
    }
}

impl Disk for World {
    fn read(&self) -> io::Result<Vec<u8>> {
        self.is().disk.clone().ok_or_else(|| io::ErrorKind::NotFound.into())
    }

    fn write(&mut self, raw: &[u8]) -> io::Result<()> {
        let take = |things: &mut Things| {
            if things.full {
                return Err("the disk is full".to_owned());
            }
            things.disk = Some(raw.to_owned());
            Ok(())
        };
        self.step("write", take).map_err(io::Error::other)
    }
}

impl Host for World {
    fn now(&self) -> i64 {
        let mut things = self.is();
        if things.ticks.is_empty() { things.now } else { things.ticks.remove(0) }
    }

    fn linux(&self) -> String {
        format!("start-{}", self.is().linux)
    }

    fn check(&self) {
        self.is().checks += 1;
    }

    fn not_fit(&self) -> Vec<String> {
        self.is().not_fit.clone()
    }
}

impl Engine for World {
    fn make(&self, of: &Attempt, _: &Value, _: &Map<String, Value>) -> Result<(), Fault> {
        self.ask("make", |things| {
            assert_eq!(things.containers.insert(of.clone(), Shown::Made), None, "there was a container already");
            Ok(())
        })
    }

    fn differs(&self, of: &Attempt, _: &Value) -> Result<Option<String>, Fault> {
        self.ask("differs", |things| {
            let limit = things.limit.filter(|_| things.containers.get(of) == Some(&Shown::Waits));
            Ok(things.setting.or(limit).map(str::to_owned))
        })
    }

    fn start(&self, of: &Attempt) -> Result<(), Fault> {
        self.ask("start", |things| {
            let shown = things.containers.get_mut(of).ok_or("there is no such container")?;
            assert_eq!(*shown, Shown::Made, "a container was started a second time");
            *shown = Shown::Waits;
            things.starts.push(of.clone());
            Ok(())
        })
    }

    fn let_go(&self, of: &Attempt) -> Result<(), Fault> {
        self.step("let go", |things| {
            let shown = things.containers.get_mut(of).ok_or("there is no such container")?;
            if *shown == Shown::Waits {
                *shown = Shown::Runs;
                things.runs.push(of.clone());
            }
            Ok(())
        })
    }

    fn show(&self, of: &Attempt) -> Result<Shown, Fault> {
        let shown = self.ask("show", |things| Ok(things.containers.get(of).copied().unwrap_or(Shown::Nothing)));
        self.wait_at("shown");
        shown
    }

    fn kill(&self, of: &Attempt) -> Result<(), Fault> {
        self.step("kill", |things| {
            if things.stubborn {
                return Err("it cannot be ended".to_owned());
            }
            things.containers.entry(of.clone()).and_modify(end);
            Ok(())
        })
    }

    fn kill_all(&self) -> Result<(), Fault> {
        self.step("kill all", |things| {
            things.containers.values_mut().for_each(end);
            Ok(())
        })
    }

    fn remove(&self, of: &Attempt) -> Result<(), Fault> {
        self.ask("remove", |things| {
            if things.sticky {
                return Err("a file cannot be removed".to_owned());
            }
            let gone = things.containers.remove(of);
            things.records.remove(of);
            assert!(!matches!(gone, Some(Shown::Runs | Shown::Waits)), "a container was removed while it ran");
            Ok(())
        })
    }

    fn all(&self) -> Result<Vec<Attempt>, Fault> {
        self.ask("all", |things| Ok(things.containers.keys().cloned().collect()))
    }

    fn left(&self) -> Result<Vec<Left>, Fault> {
        self.ask("left", |things| {
            let found = things
                .containers
                .keys()
                .map(|of| Left { of: Some(of.clone()), what: format!("the container of {of}") });
            Ok(found.chain(things.others.iter().cloned()).collect())
        })
    }

    fn output(&self, _: &Attempt, _: &Value) -> Result<Output, Fault> {
        self.ask("output", |things| Ok(Output { text: things.text.clone(), log: Some(canonical::digest("printed")) }))
    }

    fn measure(&self, of: &Attempt) -> Result<Option<Seen>, Fault> {
        self.step("measure", |things| {
            let runs = matches!(things.containers.get(of), Some(Shown::Runs | Shown::Waits));
            Ok(runs.then_some(things.seen))
        })
    }

    fn record(&self, of: &Attempt, line: &str) -> Result<(), Fault> {
        self.step("record", |things| {
            things.records.entry(of.clone()).or_default().push_str(line);
            Ok(())
        })
    }

    fn recorded(&self, of: &Attempt) -> Result<String, Fault> {
        self.step("recorded", |things| Ok(things.records.get(of).cloned().unwrap_or_default()))
    }

    fn ended(&self, _: &Attempt) -> Result<Option<i64>, Fault> {
        self.ask("ended", |things| Ok(Some(things.now)))
    }
}

/// Linux keeps the highest value of all but the output.
pub fn seen(processor: i64, memory: i64) -> Seen {
    let found = |now: i64, most: i64| Found { now: Some(now), most: Some(most) };
    let output = Found { now: Some(memory), most: None };
    [found(processor, processor), found(memory, 2 * memory), found(1, 3), output]
}

fn end(shown: &mut Shown) {
    *shown = match *shown {
        Shown::Runs => Shown::Ended { exit: Some(137), memory: false },
        Shown::Waits => Shown::Dropped,
        other => other,
    };
}

/// Gives an order and checks that the answer has its format.
pub fn order(program: &Program, order: &Value) -> Value {
    let answer = canonical::read(&program.carry_out(&canonical::write(order).unwrap())).unwrap();
    assert_eq!(problem(Format::OrderAnswer, &answer), None, "{answer}");
    answer
}

pub fn named(name: &str, of: &Attempt, more: Value) -> Value {
    let mut body = json!({"attempt": {"job": of.job, "number": of.number}});
    body.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
    json!({name: body})
}

pub fn prepare(of: &Attempt) -> Value {
    let command = json!({
        "version": "provisional.omnigate.command.1", "image": format!("sha256:{}", "a".repeat(64)),
        "run": ["/bin/turn"], "inputs": ["brief"], "output": "answer",
    });
    named("prepare", of, json!({"command": command, "inputs": {"brief": "Turn this around."}}))
}

/// Within a minute, and at most until ten minutes after noon.
pub fn start(of: &Attempt) -> Value {
    named(
        "start",
        of,
        json!({"start_by": moments::seconds(NOON + 60_000), "stop_at": moments::seconds(NOON + 600_000)}),
    )
}

pub fn extend(of: &Attempt, to: i64) -> Value {
    named("extend", of, json!({"stop_at": moments::seconds(to)}))
}

pub fn look(of: &Attempt) -> Value {
    named("look", of, json!({}))
}

pub fn stop(of: &Attempt) -> Value {
    named("stop", of, json!({}))
}

pub fn empty(of: &Attempt) -> Value {
    named("empty", of, json!({}))
}
