//! The real sandbox: the container engine, Linux and the files of the slot together.

use std::path::Path;

use messages::{canonical, moments};
use serde_json::{Map, Value, json};

use crate::docker::{self, Docker};
use crate::engine::{Engine, Fault, Left, Output, Shown};
use crate::linux::Linux;
use crate::list::Attempt;
use crate::sandbox;
use crate::slot::Slot;
use crate::used::{Found, Seen};

pub struct Real {
    pub docker: Docker,
    pub linux: Linux,
    pub slot: Slot,
}

/// The name of the container. The engine does not allow every letter that the name of a job may have.
pub fn name(of: &Attempt) -> String {
    let digest = canonical::digest(format!("{}\n{}", of.number, of.job));
    format!("omnigate-{}", &digest["sha256:".len()..][..32])
}

/// The engine names a moment to the billionth of a second. The year 1 stands for none.
fn moment(text: &str) -> Option<i64> {
    let whole = moments::read(&format!("{}Z", text.get(..19)?))?;
    let digits = text[19..].trim_start_matches('.').trim_end_matches('Z');
    let millis: String = digits.chars().chain("000".chars()).take(3).collect();
    Some(whole + millis.parse::<i64>().ok()?).filter(|moment| *moment > 0)
}

impl Real {
    fn inspect(&self, of: &Attempt) -> Result<Option<Value>, Fault> {
        self.docker.read(&format!("/containers/{}/json", name(of)))
    }

    /// The number of the container. It was written down before the container could start.
    fn id(&self, of: &Attempt) -> Result<Option<String>, Fault> {
        match self.slot.container(of)? {
            Some(id) => Ok(Some(id)),
            None => Ok(self.inspect(of)?.and_then(|shown| shown["Id"].as_str().map(str::to_owned))),
        }
    }

    /// All containers of the engine, also those that nobody here has made.
    fn containers(&self) -> Result<Vec<(Option<Attempt>, String)>, Fault> {
        let found = self.docker.read("/containers/json?all=1")?.ok_or("the container engine lists no containers")?;
        let found = found.as_array().ok_or("the container engine lists no containers")?;
        let attempt = |labels: &Value| {
            let number = labels["omnigate.number"].as_str()?.parse().ok()?;
            Some(Attempt { job: labels["omnigate.job"].as_str()?.to_owned(), number })
        };
        let own = |found: &Value, of: &Attempt| {
            let names = found["Names"].as_array();
            names.is_some_and(|names| names.iter().any(|found| found.as_str() == Some(&format!("/{}", name(of)))))
        };
        Ok(found
            .iter()
            .map(|found| {
                let of = attempt(&found["Labels"]).filter(|of| own(found, of));
                let whose = of.as_ref().map_or_else(|| format!("nobody, {}", found["Id"]), ToString::to_string);
                (of, format!("the container of {whose}"))
            })
            .collect())
    }

    /// What the engine keeps of what the command printed. `None` once it has thrown a part away.
    fn printed(&self, of: &Attempt, shown: &Value) -> Result<Option<String>, Fault> {
        // A second file is there as soon as the first one was full.
        let log = shown["LogPath"].as_str().filter(|path| !path.is_empty()).ok_or("the container has no log")?;
        let full = Path::new(&format!("{log}.1")).try_exists().map_err(|fault| fault.to_string())?;
        if full {
            return Ok(None);
        }
        let (status, raw) =
            self.docker.ask("GET", &format!("/containers/{}/logs?stdout=1&stderr=1", name(of)), None)?;
        if status != 200 {
            return Err(format!("the container engine answers {status} to the question for the log"));
        }
        let printed = docker::printed(&raw).ok_or("the log of the container has another form")?;
        Ok(Some(canonical::digest(printed)))
    }
}

impl Engine for Real {
    fn make(&self, of: &Attempt, command: &Value, inputs: &Map<String, Value>) -> Result<(), Fault> {
        self.slot.make(of, inputs)?;
        let asked = sandbox::container(of, command, &self.slot.folders(of));
        let made = self.docker.tell("POST", &format!("/containers/create?name={}", name(of)), Some(&asked), &[201])?;
        if let Some(warning) = made["Warnings"].as_array().and_then(|warnings| warnings.first()) {
            // For example, that it leaves out a limit that Linux does not offer.
            return Err(format!("the container engine warns: {warning}"));
        }
        self.slot.keep_container(of, made["Id"].as_str().ok_or("the container engine names no container")?)
    }

    fn differs(&self, of: &Attempt, command: &Value) -> Result<Option<String>, Fault> {
        let shown = self.inspect(of)?.ok_or("its container is not there")?;
        if shown["RestartCount"] != json!(0) || !shown["ExecIDs"].is_null() {
            return Ok(Some("something else was started in the container".to_owned()));
        }
        let folders = self.slot.folders(of);
        let differs = sandbox::differs(&shown, &sandbox::container(of, command, &folders));
        let differs = match differs {
            None => self.linux.fence_differs()?,
            found => found,
        };
        let differs = match differs {
            None => self.linux.output_differs(&self.slot.outputs)?,
            found => found,
        };
        match (differs, self.slot.container(of)?, shown["State"]["Running"] == true) {
            (None, Some(id), true) if shown["Id"] == id => self.linux.container_differs(&id),
            (None, Some(id), false) if shown["Id"] == id => Ok(None),
            (None, _, _) => Ok(Some("it is another container".to_owned())),
            (found, _, _) => Ok(found),
        }
    }

    fn start(&self, of: &Attempt) -> Result<(), Fault> {
        self.slot.keep_ended(of, self.linux.out_of_memory()?)?;
        self.docker.tell("POST", &format!("/containers/{}/start", name(of)), None, &[204]).map(drop)
    }

    fn let_go(&self, of: &Attempt) -> Result<(), Fault> {
        self.slot.open_gate(of)
    }

    fn show(&self, of: &Attempt) -> Result<Shown, Fault> {
        let Some(shown) = self.inspect(of)? else {
            return Ok(Shown::Nothing);
        };
        let state = &shown["State"];
        let went = self.slot.is_open(of)?;
        match state["Status"].as_str() {
            Some("created") => Ok(Shown::Made),
            Some("running" | "paused" | "restarting") => Ok(if went { Shown::Runs } else { Shown::Waits }),
            Some("exited" | "dead") if !went => Ok(Shown::Dropped),
            Some("exited" | "dead") => {
                // The engine notices only the end of the first process. Linux counts each one.
                let (before, now) = (self.slot.ended(of)?, self.linux.out_of_memory()?);
                let more = before.is_none_or(|before| now > before);
                Ok(Shown::Ended { exit: state["ExitCode"].as_i64(), memory: state["OOMKilled"] == true || more })
            }
            _ => Err(format!("the container engine shows an unknown state: {}", state["Status"])),
        }
    }

    fn kill(&self, of: &Attempt) -> Result<(), Fault> {
        match self.id(of)? {
            Some(id) => self.linux.end(&id),
            None => Ok(()),
        }
    }

    fn kill_all(&self) -> Result<(), Fault> {
        self.linux.end_all()
    }

    fn remove(&self, of: &Attempt) -> Result<(), Fault> {
        // Without force: a container that still runs has to be ended first.
        self.docker.tell("DELETE", &format!("/containers/{}?v=1", name(of)), None, &[204, 404])?;
        self.slot.remove(of)
    }

    fn all(&self) -> Result<Vec<Attempt>, Fault> {
        Ok(self.containers()?.into_iter().filter_map(|(of, _)| of).collect())
    }

    fn left(&self) -> Result<Vec<Left>, Fault> {
        let mut found = self.containers()?;
        found.extend(self.slot.left()?);
        let busy = self.linux.busy()?;
        found.extend(busy.into_iter().map(|id| (None, format!("processes of the container {id}"))));
        Ok(found.into_iter().map(|(of, what)| Left { of, what }).collect())
    }

    fn output(&self, of: &Attempt, command: &Value) -> Result<Output, Fault> {
        let shown = self.inspect(of)?.ok_or("its container is not there")?;
        let text = self.slot.output(of, command["output"].as_str().ok_or("the command names no output")?)?;
        Ok(Output { text, log: self.printed(of, &shown)? })
    }
    fn measure(&self, of: &Attempt) -> Result<Option<Seen>, Fault> {
        let Some(id) = self.slot.container(of)? else {
            return Ok(None);
        };
        let uses = self.linux.uses(&id)?;
        Ok(uses.map(|[processor, memory, processes]| {
            let output = Found { now: self.slot.output_size(), most: None };
            [processor, memory, processes, output]
        }))
    }

    fn record(&self, of: &Attempt, line: &str) -> Result<(), Fault> {
        self.slot.record(of, line)
    }

    fn recorded(&self, of: &Attempt) -> Result<String, Fault> {
        self.slot.recorded(of)
    }

    fn ended(&self, of: &Attempt) -> Result<Option<i64>, Fault> {
        let shown = self.inspect(of)?.ok_or("its container is not there")?;
        Ok(shown["State"]["FinishedAt"].as_str().and_then(moment))
    }
}
