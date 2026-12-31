//! The six orders, and what holds without any order: a command never runs past its time to stop.
//!
//! Two rules carry the rest. The line for a start is on the disk before the container starts. And the
//! container starts with a small program of ours that waits, so the command begins only after its
//! limits were read back, and never once its attempt was closed.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Mutex, MutexGuard};
use std::time::Duration;

use messages::formats::{Format, problem};
use messages::{canonical, moments};
use serde_json::{Map, Value, json};

use crate::engine::{Engine, Fault, Host, Left, Output, Shown};
use crate::life::Life;
use crate::list::{self, Attempt, Begin, By, Disk, End, Entry, State};
use crate::used::{Line, Used};

/// The most characters that the output of a command may have.
const LONGEST: usize = 1_000_000;

/// The longest time between two looks at what a command uses. The rule allows twice as much.
const ROUND: i64 = 1000;

const STILL: &str = "it still runs";
const MEANTIME: &str = "the attempt was closed in the meantime";

pub struct Supervisor<E, H, D> {
    engine: E,
    host: H,
    /// This start of Linux. omniSupervisor ends with it, so it cannot change here.
    linux: String,
    /// Held for a moment only, and never while the container engine is asked something.
    kept: Mutex<Kept<D>>,
    /// Held by the one order that is carried out. An order to stop does not need it.
    turn: Mutex<()>,
    /// What each command uses, as far as its record was read or written. Locked after `kept`.
    uses: Mutex<BTreeMap<Attempt, Used>>,
    pub life: Life,
}

struct Kept<D> {
    disk: D,
    /// Why it cannot be read, when it cannot.
    list: Result<Vec<Entry>, String>,
    /// Why the newest list may not be on the disk.
    behind: Option<String>,
    /// The list was compared with the container engine since omniSupervisor started.
    compared: bool,
    /// The attempt whose start is under way. Until that is over, only the order itself judges it.
    starting: Option<Attempt>,
    /// Another number after each change, to notice what the engine showed before it.
    version: u64,
    /// What went wrong when omniSupervisor last looked by itself.
    trouble: Option<String>,
    /// Why the record of what a command uses has a gap.
    unrecorded: Option<String>,
}

/// Why an order was not carried out.
enum Not {
    Refused(String),
    Failed(String),
}

use Not::{Failed, Refused};

enum Step {
    Done(Shown),
    Kill,
    Fault(Fault),
}

impl<D: Disk> Kept<D> {
    fn entry(&self, of: &Attempt) -> Option<&Entry> {
        self.list.as_ref().ok()?.iter().find(|entry| entry.of == *of)
    }

    fn save(&mut self) -> Result<(), String> {
        self.version += 1;
        let raw = self.list.as_deref().map_err(|why| unreadable(why)).and_then(list::write);
        let saved = raw.and_then(|raw| self.disk.write(&raw).map_err(|fault| fault.to_string()));
        let saved = saved.map_err(|why| format!("the list of attempts cannot be written: {why}"));
        self.behind = saved.clone().err();
        saved
    }

    /// A change that must be on the disk before the next step. When it may not be, it did not happen.
    fn before(&mut self, of: &Attempt, change: impl FnOnce(&mut Entry)) -> Result<(), String> {
        let old = self.list.clone();
        self.change(of, change);
        self.save().inspect_err(|_| self.list = old)
    }

    /// A change that says what was seen or makes omniSupervisor more careful. It counts at once,
    /// also when the disk does not take it.
    fn note(&mut self, of: &Attempt, change: impl FnOnce(&mut Entry)) {
        let old = self.entry(of).cloned();
        self.change(of, change);
        if self.entry(of) != old.as_ref() || self.behind.is_some() {
            // `behind` keeps the reason, and every save writes the whole list.
            let _ = self.save();
        }
    }

    fn change(&mut self, of: &Attempt, change: impl FnOnce(&mut Entry)) {
        let Ok(entries) = &mut self.list else {
            return;
        };
        let at = entries.iter().position(|entry| entry.of == *of).unwrap_or_else(|| {
            entries.push(Entry::new(of.clone(), State::Closed));
            entries.len() - 1
        });
        change(&mut entries[at]);
    }

    /// Compares one attempt with what the engine shows, writes down what follows, and says whether
    /// it has to be ended. `killed` says that this was tried a moment ago.
    fn judge(&mut self, of: &Attempt, shown: Result<Shown, Fault>, now: i64, linux: &str, killed: bool) -> Step {
        let end = |by: By| if killed { (Step::Fault(STILL.to_owned()), None) } else { (Step::Kill, Some(by)) };
        let starting = self.starting.as_ref() == Some(of);
        let Some(entry) = self.entry(of) else {
            // Nobody knows until when it may run.
            return match shown {
                Ok(Shown::Runs | Shown::Waits) => end(By::Time).0,
                Ok(shown) => Step::Done(shown),
                Err(_) if !killed => Step::Kill,
                Err(why) => Step::Fault(why),
            };
        };
        let mut new = entry.clone();
        let other = new.linux.as_deref().is_some_and(|found| found != linux);
        // Why it must not go on, if it runs.
        let why = new
            .stopping
            .or(other.then_some(By::Linux))
            .or((new.state == State::Closed).then_some(By::Order))
            .or(new.stop_at.is_none_or(|moment| moment <= now).then_some(By::Time))
            .or(new.end.is_some().then_some(By::NotKnown));
        let (step, stopping) = match shown {
            Err(fault) => match why {
                // Linux can end it, also when the engine gives no answer.
                Some(by) if !killed && new.begin != Begin::No && new.end.is_none() => (Step::Kill, Some(by)),
                _ => (Step::Fault(fault), None),
            },
            Ok(shown @ Shown::Runs) => {
                new.begin = Begin::Seen;
                new.state = new.state.max_started();
                why.map_or((Step::Done(shown), None), end)
            }
            Ok(shown @ Shown::Ended { exit, memory }) => {
                let by = match new.begin {
                    _ if other => By::Linux,
                    // The list does not know this start.
                    Begin::No => By::NotKnown,
                    _ if memory => By::Memory,
                    _ => By::Itself,
                };
                new.begin = Begin::Seen;
                new.state = new.state.max_started();
                new.end = new.end.or(Some(End { by: new.stopping.unwrap_or(by), exit }));
                (Step::Done(shown), None)
            }
            Ok(shown @ Shown::Waits) if starting && new.state != State::Closed => (Step::Done(shown), None),
            Ok(Shown::Waits) => {
                // Nobody will let it go any more.
                if !starting {
                    new.state = State::Closed;
                }
                end(if other { By::Linux } else { By::Unfinished })
            }
            Ok(shown) if starting => (Step::Done(shown), None),
            Ok(shown @ (Shown::Nothing | Shown::Made | Shown::Dropped)) => {
                let by = match shown {
                    _ if other => By::Linux,
                    Shown::Nothing => By::NotKnown,
                    _ => By::Unfinished,
                };
                if new.begin != Begin::No && new.end.is_none() {
                    new.end = Some(End { by: new.stopping.unwrap_or(by), exit: None });
                }
                if new.begin == Begin::Ordered || shown == Shown::Dropped {
                    new.state = State::Closed;
                }
                // Only within one start of Linux it is certain that the engine forgot nothing.
                if new.begin == Begin::Ordered && !other && shown != Shown::Nothing {
                    new.begin = Begin::No;
                }
                (Step::Done(shown), None)
            }
        };
        new.stopping = new.stopping.or(stopping);
        self.note(of, |entry| *entry = new);
        step
    }
}

impl State {
    /// A command that runs or has run was started, whatever the list said before.
    fn max_started(self) -> State {
        if self == State::Closed { State::Closed } else { State::Started }
    }
}

impl<E: Engine, H: Host, D: Disk> Supervisor<E, H, D> {
    /// Reads the list. Nothing is compared yet, so `watch` has to come next.
    pub fn new(engine: E, host: H, disk: D) -> Self {
        let raw = disk.read().map_err(|fault| fault.to_string());
        let list = raw.and_then(|raw| list::read(&raw));
        let linux = host.linux();
        let (behind, compared, starting, version, trouble, unrecorded) = (None, false, None, 0, None, None);
        let kept = Mutex::new(Kept { disk, list, behind, compared, starting, version, trouble, unrecorded });
        Supervisor { engine, host, linux, kept, turn: Mutex::new(()), uses: Mutex::default(), life: Life::default() }
    }

    fn kept(&self) -> MutexGuard<'_, Kept<D>> {
        self.kept.lock().expect("a fault ends the whole program")
    }

    /// What omniSupervisor does by itself, again and again: it notices what ended, and stops what
    /// has to stop. It waits for no order.
    pub fn watch(&self) {
        self.host.check();
        let (compared, open) = {
            let mut kept = self.kept();
            if kept.behind.is_some() {
                let _ = kept.save();
            }
            (kept.compared, open(&kept))
        };
        let trouble = if compared { self.follow_all(open) } else { self.compare() }.err();
        self.kept().trouble = trouble;
    }

    /// Tries what has to be tried once after each start of Linux.
    pub fn try_once(&self) {
        self.host.try_once();
    }

    /// Measures each command that runs, and stops it at its time. This never asks the container engine
    /// and waits for nothing else, so it comes in time whatever happens there. It gives the time until
    /// it has to come again.
    pub fn measure(&self) -> Duration {
        let running: Vec<_> = {
            let kept = self.kept();
            let running = |entry: &&Entry| entry.begin != Begin::No && entry.end.is_none();
            // Until a start is over, only the order itself judges it. And nothing outlives its Linux.
            let ours =
                |entry: &&Entry| kept.starting.as_ref() != Some(&entry.of) && entry.linux.as_ref() == Some(&self.linux);
            let entries = kept.list.iter().flatten().filter(running).filter(ours);
            entries.map(|entry| (entry.of.clone(), entry.stop_at)).collect()
        };
        let mut next = ROUND;
        for (of, stop_at) in running {
            let seen = self.engine.measure(&of);
            if matches!(seen, Ok(None)) {
                // It has ended. What that means is for the look at the engine.
                continue;
            }
            let now = self.host.now();
            if let Ok(Some(seen)) = seen {
                self.record(&of, &Line::Looked(now, seen));
            }
            match stop_at {
                Some(stop_at) if stop_at > now => next = next.min(stop_at - now),
                _ => {
                    // It may have got more time in the meantime.
                    let mut late = false;
                    self.kept().note(&of, |entry| {
                        late = entry.stop_at.is_none_or(|stop_at| stop_at <= now) && entry.end.is_none();
                        entry.stopping = entry.stopping.or(late.then_some(By::Time));
                    });
                    if late {
                        // A fault here is no answer. The next look says what is true.
                        let _ = self.engine.kill(&of);
                    }
                }
            }
        }
        Duration::from_millis(next.max(1).unsigned_abs())
    }

    fn uses(&self) -> MutexGuard<'_, BTreeMap<Attempt, Used>> {
        self.uses.lock().expect("a fault ends the whole program")
    }

    /// Adds a line to the record. Work goes on without it, but no other work starts then.
    fn record(&self, of: &Attempt, line: &Line) {
        // What an earlier omniSupervisor wrote counts too. When it cannot be read now, it is read later.
        let known = self.load(of);
        let written = self.engine.record(of, &line.write());
        if let (Ok(()), Some(used)) = (known, self.uses().get_mut(of)) {
            used.add(line);
        }
        self.kept().unrecorded = written.err().map(|why| format!("what a command uses cannot be recorded: {why}"));
    }

    fn load(&self, of: &Attempt) -> Result<(), Fault> {
        if !self.uses().contains_key(of) {
            let used = Used::read(&self.engine.recorded(of)?);
            self.uses().entry(of.clone()).or_insert(used);
        }
        Ok(())
    }

    /// For an answer: what the command of an attempt has used, when the engine showed that it began.
    fn used(&self, of: &Attempt) -> Option<Value> {
        let entry = self.kept().entry(of).cloned()?;
        if entry.used.is_some() || entry.begin != Begin::Seen {
            return entry.used;
        }
        let known = self.load(of);
        let used = self.uses().get(of).cloned();
        Some(known.ok().and(used).unwrap_or_default().write(self.host.now()))
    }

    /// Writes down when the command ended. Without that moment nobody can say how long it ran, and
    /// nothing else depends on it.
    fn ended(&self, of: &Attempt) {
        let ours = self
            .kept()
            .entry(of)
            .is_some_and(|entry| entry.linux.as_ref() == Some(&self.linux) && entry.used.is_none());
        let missing = || self.load(of).is_ok() && self.uses().get(of).is_some_and(|used| !used.ended());
        // After an end of Linux the engine names the moment when it noticed that, and not the end.
        if ours
            && missing()
            && let Ok(Some(at)) = self.engine.ended(of)
        {
            self.record(of, &Line::Ended(at));
        }
    }

    /// The first thing after a start of omniSupervisor: the list, the engine and the time.
    fn compare(&self) -> Result<(), Fault> {
        let (mut open, readable) = {
            let kept = self.kept();
            (open(&kept), kept.list.is_ok())
        };
        let ended = if readable { Ok(()) } else { self.engine.kill_all() };
        let all = self.engine.all();
        for of in all.iter().flatten() {
            if !open.contains(of) {
                open.push(of.clone());
            }
        }
        // Each one gets its turn, whatever went wrong with another one.
        let followed = self.follow_all(open);
        ended.and(all.map(drop)).and(followed)?;
        self.kept().compared = true;
        Ok(())
    }

    fn follow_all(&self, attempts: Vec<Attempt>) -> Result<(), Fault> {
        attempts.iter().map(|of| self.follow(of).map(drop)).fold(Ok(()), Result::and)
    }

    /// Looks at one attempt, writes down what that shows, and ends what must not go on.
    fn follow(&self, of: &Attempt) -> Result<Shown, Fault> {
        let mut killed = false;
        loop {
            let version = self.kept().version;
            let shown = self.engine.show(of);
            let step = {
                let mut kept = self.kept();
                if kept.version != version {
                    // It was shown before the last change, for example before a start.
                    continue;
                }
                kept.judge(of, shown, self.host.now(), &self.linux, killed)
            };
            match step {
                Step::Done(shown) => {
                    if matches!(shown, Shown::Ended { .. }) {
                        self.ended(of);
                    }
                    return Ok(shown);
                }
                Step::Fault(fault) => return Err(fault),
                // A fault here is no answer. The next look says what is true.
                Step::Kill => drop(self.engine.kill(of)),
            }
            killed = true;
        }
    }

    /// Carries out one order and gives the answer. Orders wait for each other, except one to stop.
    pub fn carry_out(&self, raw: &[u8]) -> Vec<u8> {
        let read = canonical::read(raw).map_err(|fault| fault.0.to_owned());
        let order = read.and_then(|order| match problem(Format::Orders, &order) {
            None => Ok(order),
            Some(fault) => Err(format!("{}: {}", fault.at, fault.why)),
        });
        let order = match order {
            Ok(order) => order,
            Err(why) => return self.answer(None, Err(Refused(format!("this is no order: {why}"))), Map::new()),
        };
        let one = order.as_object().and_then(|order| order.iter().next());
        let (name, body) = one.map_or(("", &Value::Null), |(name, body)| (name.as_str(), body));
        let of = Attempt::read(&body["attempt"]);
        let turn = (name != "stop").then(|| self.turn.lock().expect("a fault ends the whole program"));
        // While an order waits for its turn, it is not stuck.
        let _part = self.life.part("the order that is carried out");
        if turn.is_some() && !self.kept().compared {
            let trouble = self.compare().err();
            self.kept().trouble = trouble;
        }
        let mut more = Map::new();
        let said = match (name, &of) {
            ("prepare", Some(of)) => self.prepare(of, body),
            ("start", Some(of)) => self.start(of, body),
            ("extend", Some(of)) => self.extend(of, body),
            ("stop", Some(of)) => self.close(of),
            ("empty", Some(of)) => self.empty(of, &mut more),
            ("look", of) => self.look(of.as_ref(), &mut more),
            _ => Err(Refused("this order is not known".to_owned())),
        };
        self.answer(of.as_ref(), said, more)
    }

    /// Makes the sandbox ready.
    fn prepare(&self, of: &Attempt, body: &Value) -> Result<(), Not> {
        self.ready()?;
        let (command, none) = (&body["command"], Map::new());
        let inputs = body["inputs"].as_object().unwrap_or(&none);
        let names: BTreeSet<_> = command["inputs"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
        if !names.into_iter().eq(inputs.keys().map(String::as_str)) {
            return Err(Refused("the inputs are not those that the command names".to_owned()));
        }
        self.untouched(of)?;
        if let Some(entry) =
            self.kept().list.iter().flatten().find(|entry| entry.of != *of && entry.state != State::Closed)
        {
            return Err(Refused(format!("{} is still open", entry.of)));
        }
        let left = self.engine.left().map_err(Refused)?;
        if let Some(left) = left.iter().find(|left| left.of.as_ref() != Some(of)) {
            return Err(Refused(format!("the slot is not empty: {}", left.what)));
        }
        let line = Entry {
            linux: Some(self.linux.clone()),
            command: Some(command.clone()),
            ..Entry::new(of.clone(), State::Preparing)
        };
        {
            let mut kept = self.kept();
            self.open(&kept, of)?;
            kept.before(of, |entry| *entry = line).map_err(Refused)?;
        }
        self.make(of, command, inputs).map_err(Failed)?;
        let mut kept = self.kept();
        self.open(&kept, of)?;
        kept.before(of, |entry| entry.state = State::Prepared).map_err(Failed)
    }

    fn make(&self, of: &Attempt, command: &Value, inputs: &Map<String, Value>) -> Result<(), Fault> {
        self.engine.remove(of)?;
        if let Some(left) = self.engine.left()?.first() {
            return Err(format!("something is left of an earlier preparation: {}", left.what));
        }
        self.engine.make(of, command, inputs)?;
        self.same(of, command)
    }

    fn same(&self, of: &Attempt, command: &Value) -> Result<(), Fault> {
        match self.engine.differs(of, command)? {
            None => Ok(()),
            Some(what) => Err(format!("this is not as it has to be: {what}")),
        }
    }

    /// Whether work may start here at all.
    fn ready(&self) -> Result<(), Not> {
        match self.not_fit().as_slice() {
            [] => Ok(()),
            why => Err(Refused(format!("this machine is not fit: {}", why.join(", ")))),
        }
    }

    /// Refuses an attempt that was started or closed, by the list or by the engine.
    fn untouched(&self, of: &Attempt) -> Result<Shown, Not> {
        let shown = self.follow(of).map_err(Refused)?;
        self.open(&self.kept(), of)?;
        if !matches!(shown, Shown::Nothing | Shown::Made) {
            return Err(Refused("the container engine shows that its container has run".to_owned()));
        }
        Ok(shown)
    }

    fn open(&self, kept: &Kept<D>, of: &Attempt) -> Result<(), Not> {
        match kept.entry(of).map(|entry| entry.state) {
            Some(State::Started) => Err(Refused("the attempt was started already".to_owned())),
            Some(State::Closed) => Err(Refused("the attempt is closed".to_owned())),
            _ => Ok(()),
        }
    }

    /// Lets the command begin, once for each attempt.
    fn start(&self, of: &Attempt, body: &Value) -> Result<(), Not> {
        self.ready()?;
        let moment = |name: &str| body[name].as_str().and_then(moments::read).unwrap_or(i64::MIN);
        let (start_by, stop_at) = (moment("start_by"), moment("stop_at"));
        let shown = self.untouched(of)?;
        let entry = self.kept().entry(of).cloned();
        let Some(Entry { state: State::Prepared, command: Some(command), linux, .. }) = entry else {
            return Err(Refused("the sandbox is not prepared".to_owned()));
        };
        if linux.as_ref() != Some(&self.linux) {
            return Err(Refused("Linux has started again since the sandbox was prepared".to_owned()));
        }
        if shown != Shown::Made {
            return Err(Refused("its container is not there any more".to_owned()));
        }
        self.same(of, &command).map_err(Refused)?;
        {
            let mut kept = self.kept();
            self.open(&kept, of)?;
            in_time(self.host.now(), start_by, stop_at).map_err(Refused)?;
            let line = |entry: &mut Entry| {
                (entry.state, entry.begin, entry.stop_at) = (State::Started, Begin::Ordered, Some(stop_at));
            };
            kept.before(of, line).map_err(Refused)?;
            kept.starting = Some(of.clone());
        }
        let begun = self.begin(of, &command, start_by, stop_at);
        {
            let mut kept = self.kept();
            kept.starting = None;
            kept.version += 1;
            if begun.is_err() {
                kept.note(of, |entry| {
                    entry.state = State::Closed;
                    entry.stopping = entry.stopping.or(Some(By::Unfinished));
                });
            }
        }
        let shown = self.follow(of);
        match (begun, shown) {
            (Ok(()), Ok(shown)) if shown.ran() => Ok(()),
            (Ok(()), Ok(_)) => Err(Failed("the container engine does not show that the command began".to_owned())),
            (Ok(()), Err(why)) => Err(Failed(why)),
            (Err(why), _) => {
                let kept = self.kept();
                let never = kept.entry(of).is_some_and(|entry| entry.begin == Begin::No) && kept.behind.is_none();
                Err(if never { Refused(why) } else { Failed(why) })
            }
        }
    }

    /// From the line on the disk to the moment when the command begins.
    fn begin(&self, of: &Attempt, command: &Value, start_by: i64, stop_at: i64) -> Result<(), Fault> {
        self.engine.start(of)?;
        self.same(of, command)?;
        self.record(of, &Line::Began(self.host.now()));
        // Under the lock an order to stop comes either before this or after it.
        let kept = self.kept();
        if !kept.entry(of).is_some_and(|entry| entry.state == State::Started && entry.stopping.is_none()) {
            return Err(MEANTIME.to_owned());
        }
        in_time(self.host.now(), start_by, stop_at)?;
        self.engine.let_go(of)
    }

    /// Moves the time to stop to a later one.
    fn extend(&self, of: &Attempt, body: &Value) -> Result<(), Not> {
        // The engine may give no answer here. Then the list says what is known.
        let _ = self.follow(of);
        let mut kept = self.kept();
        let runs = |entry: &&Entry| entry.state == State::Started && entry.stopping.is_none() && entry.end.is_none();
        let old = kept.entry(of).filter(runs).and_then(|entry| entry.stop_at);
        let (Some(old), Some(new)) = (old, body["stop_at"].as_str().and_then(moments::read)) else {
            return Err(Refused("its command does not run".to_owned()));
        };
        if !kept.compared || old <= self.host.now() {
            return Err(Refused("its time to stop has come".to_owned()));
        }
        if new < old {
            return Err(Refused("this time to stop is earlier than the one that it has".to_owned()));
        }
        if new > old {
            kept.before(of, |entry| entry.stop_at = Some(new)).map_err(Failed)?;
        }
        Ok(())
    }

    /// Closes an attempt for good, whether it is known or not, and ends what runs of it.
    fn close(&self, of: &Attempt) -> Result<(), Not> {
        // A command that ended by itself a moment ago has an outcome, also when nobody saw it yet.
        let _ = self.follow(of);
        self.kept().note(of, |entry| {
            entry.state = State::Closed;
            if entry.begin != Begin::No && entry.end.is_none() {
                entry.stopping = entry.stopping.or(Some(By::Order));
            }
        });
        self.follow(of).map_err(Failed)?;
        let kept = self.kept();
        match (&kept.list, &kept.behind) {
            (Err(why), _) => Err(Failed(unreadable(why))),
            (_, Some(why)) => Err(Failed(why.clone())),
            _ => Ok(()),
        }
    }

    /// Closes an attempt and removes everything of it.
    fn empty(&self, of: &Attempt, more: &mut Map<String, Value>) -> Result<(), Not> {
        // Until the end is on the disk, the container stays. It alone shows whether the command ran.
        // The same holds for what it used, because the record of that goes with it.
        let closed = self.close(of).and_then(|()| {
            let used = self.used(of);
            let mut kept = self.kept();
            kept.note(of, |entry| entry.used = used);
            kept.behind.clone().map_or(Ok(()), |why| Err(Failed(why)))
        });
        let removed = closed.and_then(|()| self.engine.remove(of).map_err(Failed));
        if removed.is_ok() {
            self.kept().note(of, |entry| entry.command = None);
            self.uses().remove(of);
        }
        let left = self.slot(more)?;
        removed?;
        match left.iter().find(|left| left.of.as_ref().is_none_or(|found| found == of)) {
            None => Ok(()),
            Some(left) => Err(Failed(format!("something is left: {}", left.what))),
        }
    }

    fn look(&self, of: Option<&Attempt>, more: &mut Map<String, Value>) -> Result<(), Not> {
        let slot = self.slot(more);
        if let Some(of) = of {
            self.follow(of).map_err(Failed)?;
            let entry = self.kept().entry(of).cloned();
            if let Some(Entry { end: Some(End { by: By::Itself, .. }), command: Some(command), .. }) = entry {
                let Output { text, log } = self.engine.output(of, &command).map_err(Failed)?;
                let output = match text.and_then(usable) {
                    Ok(text) => json!({"content": text}),
                    Err(why) => json!({"unusable": words(&why)}),
                };
                more.insert("output".to_owned(), output);
                if let Some(log) = log {
                    more.insert("log".to_owned(), log.into());
                }
            }
        }
        slot.map(drop)
    }

    /// Looks at the slot and says what is or may be there.
    fn slot(&self, more: &mut Map<String, Value>) -> Result<Vec<Left>, Not> {
        let found = self.engine.left();
        let left: Vec<_> = match &found {
            Ok(left) => left.iter().take(100).map(|left| words(&left.what)).collect(),
            Err(why) => vec![words(why)],
        };
        more.insert("slot".to_owned(), json!({"empty": left.is_empty(), "left": left}));
        found.map_err(Failed)
    }

    /// Everything that speaks against work here now.
    fn not_fit(&self) -> Vec<String> {
        let kept = self.kept();
        let list = kept.list.as_ref().err().map(|why| unreadable(why));
        let compared = (!kept.compared).then(|| "the list was not compared with the container engine yet".to_owned());
        [list, kept.behind.clone(), compared, kept.trouble.clone(), kept.unrecorded.clone()]
            .into_iter()
            .flatten()
            .chain(self.host.not_fit())
            .collect()
    }

    fn answer(&self, of: Option<&Attempt>, said: Result<(), Not>, mut more: Map<String, Value>) -> Vec<u8> {
        let not_fit: Vec<_> = self.not_fit().iter().take(20).map(|why| words(why)).collect();
        let (class, reason) = match said {
            Ok(()) => ("done", None),
            Err(Refused(why)) => ("refused", Some(why)),
            Err(Failed(why)) => ("failed", Some(why)),
        };
        let mut answer = json!({"class": class, "linux": self.linux, "not_fit": not_fit});
        if let Some(why) = reason {
            answer["reason"] = words(&why).into();
        }
        if let Some(slot) = more.remove("slot") {
            answer["slot"] = slot;
        }
        if let Some(of) = of {
            let mut attempt = self.attempt(of);
            attempt.append(&mut more);
            answer["attempt"] = attempt.into();
        }
        answer["time"] = moments::exact(self.host.now()).into();
        canonical::write(&answer).expect("every text in an answer can be written")
    }

    /// What is known of one attempt. It says that the command ran only when the engine shows that or
    /// has shown it, and that it did not run only when the list can show that.
    fn attempt(&self, of: &Attempt) -> Map<String, Value> {
        let (shown, used) = (self.engine.show(of), self.used(of));
        let kept = self.kept();
        let entry = kept.entry(of);
        let begin = match entry {
            _ if shown.as_ref().is_ok_and(|shown| shown.ran()) => Begin::Seen,
            None if kept.list.is_err() => Begin::Ordered,
            None => Begin::No,
            Some(entry) => entry.begin,
        };
        let command = match begin {
            Begin::No => "did not run",
            Begin::Ordered => "may have run",
            Begin::Seen => "ran",
        };
        let state = entry.map_or("not known", |entry| entry.state.word());
        let item = json!({"job": of.job, "number": of.number, "state": state, "command": command});
        let Value::Object(mut item) = item else { unreachable!("this is an object") };
        if let Ok(shown) = shown {
            item.insert("running".to_owned(), (shown == Shown::Runs).into());
        }
        if let Some(moment) = entry.and_then(|entry| entry.stop_at) {
            item.insert("stop_at".to_owned(), moments::seconds(moment).into());
        }
        if let Some(end) = entry.and_then(|entry| entry.end.as_ref()) {
            item.insert("end".to_owned(), end.write());
        }
        if let Some(used) = used {
            item.insert("used".to_owned(), used);
        }
        item
    }
}

/// The attempts that omniSupervisor still has to watch.
fn open<D>(kept: &Kept<D>) -> Vec<Attempt> {
    let open = |entry: &&Entry| entry.state != State::Closed || entry.begin != Begin::No && entry.end.is_none();
    kept.list.iter().flatten().filter(open).map(|entry| entry.of.clone()).collect()
}

fn in_time(now: i64, start_by: i64, stop_at: i64) -> Result<(), String> {
    match () {
        () if start_by <= now => Err("the start deadline has passed".to_owned()),
        () if stop_at <= now => Err("its time to stop has passed".to_owned()),
        () => Ok(()),
    }
}

fn unreadable(why: &str) -> String {
    format!("the list of attempts cannot be read: {why}")
}

fn usable(text: String) -> Result<String, String> {
    if text.chars().count() > LONGEST {
        return Err(format!("the text has more than {LONGEST} characters"));
    }
    match canonical::write(&text.as_str().into()) {
        Ok(_) => Ok(text),
        Err(fault) => Err(fault.0.to_owned()),
    }
}

/// A short text for people, whatever a program printed.
fn words(text: &str) -> String {
    let plain: String = text.trim().chars().take(1000).map(|c| if c.is_control() { ' ' } else { c }).collect();
    if plain.is_empty() { "no reason was given".to_owned() } else { plain }
}
