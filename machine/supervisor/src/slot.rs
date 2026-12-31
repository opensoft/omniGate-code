//! The files of an attempt: its inputs, the gate that lets its command go, and its output.
//!
//! Everything belongs to root. The command can read its inputs and can write into its output folder
//! only, which is a file system of its own with a fixed size.

use std::ffi::CString;
use std::fs::{self, DirBuilder, OpenOptions, Permissions};
use std::io::{self, ErrorKind, Read, Write};
use std::mem::MaybeUninit;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use crate::engine::Fault;
use crate::list::Attempt;
use crate::sandbox::{Folders, GO, WAITING};

/// More bytes than a million characters can have.
const LARGEST: u64 = 4_000_000;

/// The number that the engine gave the container.
const CONTAINER: &str = "container";
/// The record of what the command uses.
const RECORD: &str = "used";
/// How many processes the memory limit had ended before the container started.
const ENDED: &str = "out-of-memory";

pub struct Slot {
    /// One folder for each attempt.
    pub attempts: PathBuf,
    /// The limited file system for outputs, with one folder for each attempt.
    pub outputs: PathBuf,
    /// Our program that waits in the container: this one.
    pub waiting: PathBuf,
}

fn at<T>(path: &Path, done: io::Result<T>) -> Result<T, Fault> {
    done.map_err(|fault| format!("{}: {fault}", path.display()))
}

/// A folder with exactly these rights, whatever the program was started with.
fn folder(path: &Path, mode: u32) -> Result<(), Fault> {
    at(path, DirBuilder::new().mode(0o700).create(path))?;
    at(path, fs::set_permissions(path, Permissions::from_mode(mode)))
}

fn file(path: &Path, raw: &[u8], mode: u32) -> Result<(), Fault> {
    let made = OpenOptions::new().write(true).create_new(true).mode(0o600).open(path);
    let mut file = at(path, made)?;
    at(path, file.write_all(raw))?;
    at(path, file.set_permissions(Permissions::from_mode(mode)))
}

impl Slot {
    /// The two folders that hold everything. They stay, also when an attempt is removed.
    pub fn set_up(&self) -> Result<(), Fault> {
        for path in [&self.attempts, &self.outputs] {
            if !at(path, path.try_exists())? {
                folder(path, 0o711)?;
            }
        }
        Ok(())
    }

    /// The number comes first. The name of a job holds only letters, digits and a few marks.
    fn name(of: &Attempt) -> String {
        format!("{}-{}", of.number, of.job)
    }

    fn attempt(name: &str) -> Option<Attempt> {
        let (number, job) = name.split_once('-')?;
        Some(Attempt { job: job.to_owned(), number: number.parse().ok()? }).filter(|of| Slot::name(of) == name)
    }

    fn own(&self, of: &Attempt) -> PathBuf {
        self.attempts.join(Slot::name(of))
    }

    fn output_folder(&self, of: &Attempt) -> PathBuf {
        self.outputs.join(Slot::name(of))
    }

    fn gate(&self, of: &Attempt) -> PathBuf {
        self.own(of).join("omni")
    }

    pub fn folders(&self, of: &Attempt) -> Folders {
        let text = |path: PathBuf| path.to_string_lossy().into_owned();
        Folders {
            gate: text(self.gate(of)),
            input: text(self.own(of).join("in")),
            output: text(self.output_folder(of)),
        }
    }

    /// The folders with the inputs in them. There must be none yet.
    pub fn make(&self, of: &Attempt, inputs: &Map<String, Value>) -> Result<(), Fault> {
        let own = self.own(of);
        folder(&own, 0o711)?;
        folder(&own.join("in"), 0o755)?;
        for (name, text) in inputs {
            file(&own.join("in").join(name), text.as_str().unwrap_or_default().as_bytes(), 0o444)?;
        }
        folder(&self.gate(of), 0o755)?;
        let program = at(&self.waiting, fs::read(&self.waiting))?;
        file(&self.gate(of).join(WAITING), &program, 0o555)?;
        // The account in the container has another number outside, so everyone may write here.
        folder(&self.output_folder(of), 0o777)
    }

    pub fn keep_container(&self, of: &Attempt, id: &str) -> Result<(), Fault> {
        file(&self.own(of).join(CONTAINER), id.as_bytes(), 0o600)
    }

    /// `None` when none was written down.
    pub fn container(&self, of: &Attempt) -> Result<Option<String>, Fault> {
        self.note(of, CONTAINER)
    }

    pub fn keep_ended(&self, of: &Attempt, count: u64) -> Result<(), Fault> {
        file(&self.own(of).join(ENDED), count.to_string().as_bytes(), 0o600)
    }

    pub fn ended(&self, of: &Attempt) -> Result<Option<u64>, Fault> {
        Ok(self.note(of, ENDED)?.and_then(|count| count.parse().ok()))
    }

    fn note(&self, of: &Attempt, name: &str) -> Result<Option<String>, Fault> {
        let path = self.own(of).join(name);
        match fs::read_to_string(&path) {
            Err(fault) if fault.kind() == ErrorKind::NotFound => Ok(None),
            found => at(&path, found).map(Some),
        }
    }

    /// One write for each line, so that an end of omniSupervisor leaves no half of one.
    pub fn record(&self, of: &Attempt, line: &str) -> Result<(), Fault> {
        let path = self.own(of).join(RECORD);
        let mut file = at(&path, OpenOptions::new().append(true).create(true).mode(0o600).open(&path))?;
        at(&path, file.write_all(line.as_bytes()))
    }

    pub fn recorded(&self, of: &Attempt) -> Result<String, Fault> {
        Ok(self.note(of, RECORD)?.unwrap_or_default())
    }

    /// The bytes in use in the file system for outputs. Only one attempt has something there, and it
    /// cannot hide anything, however deep it puts its files.
    pub fn output_size(&self) -> Option<i64> {
        let path = CString::new(self.outputs.as_os_str().as_bytes()).ok()?;
        let mut found = MaybeUninit::<libc::statvfs>::uninit();
        // SAFETY: the path ends with a zero, and Linux fills the whole answer when it returns 0.
        #[expect(unsafe_code, reason = "Rust itself has no way to ask for this")]
        let found = unsafe {
            if libc::statvfs(path.as_ptr(), found.as_mut_ptr()) != 0 {
                return None;
            }
            found.assume_init()
        };
        i64::try_from((found.f_blocks - found.f_bfree) * found.f_frsize).ok()
    }

    /// Lets the command go. The program in the container sees the file and becomes the command.
    pub fn open_gate(&self, of: &Attempt) -> Result<(), Fault> {
        file(&self.gate(of).join(GO), b"", 0o444)
    }

    pub fn is_open(&self, of: &Attempt) -> Result<bool, Fault> {
        let path = self.gate(of).join(GO);
        at(&path, path.try_exists())
    }

    /// Removes every file of an attempt. It is right when there are none.
    pub fn remove(&self, of: &Attempt) -> Result<(), Fault> {
        // Links in there are removed and never followed.
        let gone = |path: PathBuf| match fs::remove_dir_all(&path) {
            Err(fault) if fault.kind() == ErrorKind::NotFound => Ok(()),
            done => at(&path, done),
        };
        // The number of the container goes last, because Linux ends a container by it.
        gone(self.output_folder(of)).and_then(|()| gone(self.own(of)))
    }

    /// The name of everything that is still there, with its attempt when the name tells it.
    pub fn left(&self) -> Result<Vec<(Option<Attempt>, String)>, Fault> {
        let mut found = Vec::new();
        for (folder, what) in [(&self.attempts, "files"), (&self.outputs, "the output")] {
            for entry in at(folder, fs::read_dir(folder))? {
                let name = at(folder, entry)?.file_name().to_string_lossy().into_owned();
                let of = Slot::attempt(&name);
                let whose = of.as_ref().map_or_else(|| format!("nobody's {name}"), ToString::to_string);
                found.push((of, format!("{what} of {whose}")));
            }
        }
        Ok(found)
    }

    /// The text of the output file, or why it is none that can be used. Whatever the command left
    /// there is opened once, without following a link and without waiting for anyone.
    pub fn output(&self, of: &Attempt, name: &str) -> Result<Result<String, String>, Fault> {
        let path = self.output_folder(of).join(name);
        let opened = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(&path);
        let file = match opened {
            Ok(file) => file,
            Err(fault) if fault.kind() == ErrorKind::NotFound => return Ok(Err("it left no output file".to_owned())),
            Err(fault) if fault.raw_os_error() == Some(libc::ELOOP) => {
                return Ok(Err("its output is a link".to_owned()));
            }
            // A socket, for example.
            Err(fault) if fault.raw_os_error() == Some(libc::ENXIO) => {
                return Ok(Err("its output is no ordinary file".to_owned()));
            }
            Err(fault) => return Err(format!("{}: {fault}", path.display())),
        };
        if !at(&path, file.metadata())?.is_file() {
            return Ok(Err("its output is no ordinary file".to_owned()));
        }
        let mut raw = Vec::new();
        at(&path, file.take(LARGEST + 1).read_to_end(&mut raw))?;
        if raw.len() as u64 > LARGEST {
            return Ok(Err("its output is too long".to_owned()));
        }
        Ok(String::from_utf8(raw).map_err(|_| "its output is no text in UTF-8".to_owned()))
    }
}
