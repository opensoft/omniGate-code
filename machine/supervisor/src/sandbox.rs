//! The one fixed sandbox. No order, permit or input can change a setting in here.

use serde_json::{Map, Value, json};

use crate::list::Attempt;

/// Billionths of one processor, as the container engine counts them.
pub const PROCESSORS: i64 = 1_000_000_000;
pub const MEMORY: i64 = 512 << 20;
pub const PROCESSES: i64 = 64;
/// The output folder is a file system of its own in memory with this size and this many files.
pub const OUTPUT: i64 = 16 << 20;
pub const FILES: i64 = 1024;
/// The engine keeps two files of this size of what the command prints.
pub const PRINTED: &str = "1m";

/// Around everything that the job's account runs, so it leaves room for the engine itself.
pub const FENCE_PROCESSORS: i64 = 150; // hundredths of one processor
pub const FENCE_MEMORY: i64 = 1536 << 20;
pub const FENCE_PROCESSES: i64 = 400;

/// Where the command finds its folders.
pub const INPUT_AT: &str = "/in";
pub const OUTPUT_AT: &str = "/out";
pub const GATE_AT: &str = "/omni";

/// Our program in the container. It waits until the file beside it is there, and then becomes the command.
pub const WAITING: &str = "omnisupervisor";
pub const GO: &str = "go";

/// The folders of one attempt as Linux knows them.
#[derive(Debug, Clone)]
pub struct Folders {
    pub gate: String,
    pub input: String,
    pub output: String,
}

/// What the engine is asked for. The account in the container is nobody's outside.
pub fn container(of: &Attempt, command: &Value, folders: &Folders) -> Value {
    let read = |from: &str, to: &str| json!({"Type": "bind", "Source": from, "Target": to, "ReadOnly": true});
    json!({
        "Image": command["image"],
        "Entrypoint": [format!("{GATE_AT}/{WAITING}"), "wait"],
        "Cmd": command["run"],
        "User": "1000:1000",
        "WorkingDir": "/",
        "NetworkDisabled": true,
        "Healthcheck": {"Test": ["NONE"]},
        "Labels": {"omnigate.job": of.job, "omnigate.number": of.number.to_string()},
        "HostConfig": {
            "NetworkMode": "none",
            "IpcMode": "none",
            "CgroupnsMode": "private",
            "ReadonlyRootfs": true,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "NanoCpus": PROCESSORS,
            "Memory": MEMORY,
            "MemorySwap": MEMORY,
            "PidsLimit": PROCESSES,
            // Without this the command could keep something in message queues.
            "Ulimits": [{"Name": "msgqueue", "Hard": 0, "Soft": 0}],
            "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0},
            // The engine may add a program of its own by default, and shows that nowhere.
            "Init": false,
            "LogConfig": {"Type": "json-file", "Config": {"max-size": PRINTED, "max-file": "2"}},
            "Mounts": [
                read(&folders.gate, GATE_AT),
                read(&folders.input, INPUT_AT),
                {"Type": "bind", "Source": folders.output, "Target": OUTPUT_AT},
            ],
        },
    })
}

/// What the engine hides from every container. It may hide more, and never less.
const HIDDEN: [&str; 12] = [
    "/proc/acpi",
    "/proc/asound",
    "/proc/interrupts",
    "/proc/kcore",
    "/proc/keys",
    "/proc/latency_stats",
    "/proc/sched_debug",
    "/proc/scsi",
    "/proc/timer_list",
    "/proc/timer_stats",
    "/sys/devices/virtual/powercap",
    "/sys/firmware",
];
const FIXED: [&str; 5] = ["/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"];

/// What an image may bring along, because it changes nothing about the sandbox.
const FROM_THE_IMAGE: [&str; 8] =
    ["Hostname", "Env", "ExposedPorts", "StopSignal", "StopTimeout", "Shell", "OnBuild", "ArgsEscaped"];

/// The first setting that the engine shows and that was not asked for. A setting that nobody here
/// knows counts as one, unless it is empty.
pub fn differs(shown: &Value, asked: &Value) -> Option<String> {
    let mut host = asked["HostConfig"].as_object()?.clone();
    host.insert("ShmSize".to_owned(), (64 << 20).into());
    host.insert("Runtime".to_owned(), "runc".into());
    let mut found = shown["HostConfig"].as_object().cloned().unwrap_or_default();
    for (name, least) in [("MaskedPaths", &HIDDEN[..]), ("ReadonlyPaths", &FIXED[..])] {
        let paths = found.remove(name).unwrap_or_default();
        let has = |path: &&str| paths.as_array().is_some_and(|paths| paths.iter().any(|found| found == *path));
        if let Some(path) = least.iter().find(|path| !has(path)) {
            return Some(format!("{name} does not name {path}"));
        }
    }
    let mut settings = asked.as_object()?.clone();
    settings.remove("HostConfig");
    let mut config = shown["Config"].as_object().cloned().unwrap_or_default();
    config.retain(|name, _| !FROM_THE_IMAGE.contains(&name.as_str()));
    // An image has labels too. Only ours have to be right.
    let labels = settings.remove("Labels").unwrap_or_default();
    let own = config.remove("Labels").unwrap_or_default();
    if labels.as_object()?.iter().any(|(name, value)| own.get(name) != Some(value)) {
        return Some("it belongs to another attempt".to_owned());
    }
    other(&found, &host).or_else(|| other(&config, &settings)).or_else(|| folders(shown, asked))
}

/// The first field that is not the same, or that is there although nobody asked for it.
fn other(found: &Map<String, Value>, asked: &Map<String, Value>) -> Option<String> {
    let name = asked.iter().find(|(name, value)| found.get(*name) != Some(value)).map(|(name, _)| name);
    let name = name.or_else(|| {
        let more = found.iter().find(|(name, value)| !asked.contains_key(*name) && !nothing(value));
        more.map(|(name, _)| name)
    })?;
    Some(format!("{name} is {}", found.get(name).unwrap_or(&Value::Null)))
}

/// Whether a setting says that there is none.
fn nothing(value: &Value) -> bool {
    match value {
        Value::Null | Value::Bool(false) => true,
        Value::Bool(true) => false,
        Value::Number(number) => number.as_i64() == Some(0),
        Value::String(text) => text.is_empty(),
        Value::Array(items) => items.iter().all(nothing),
        Value::Object(fields) => fields.values().all(nothing),
    }
}

/// The folders that the container really gets. An image could bring one of its own.
fn folders(shown: &Value, asked: &Value) -> Option<String> {
    let mut wanted: Vec<_> = asked["HostConfig"]["Mounts"].as_array()?.iter().collect();
    for found in shown["Mounts"].as_array().into_iter().flatten() {
        let same = |asked: &&Value| {
            let writable = asked["ReadOnly"] != true;
            found["Type"] == asked["Type"]
                && found["Source"] == asked["Source"]
                && found["Destination"] == asked["Target"]
                && found["RW"] == writable
        };
        match wanted.iter().position(same) {
            Some(at) => drop(wanted.swap_remove(at)),
            None => return Some(format!("it has another folder at {}", found["Destination"])),
        }
    }
    wanted.first().map(|missing| format!("it has no folder at {}", missing["Target"]))
}
