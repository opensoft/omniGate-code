//! Whether Linux can reach into Windows. It must get no folder of Windows and start no program there.
//!
//! No setting and no entry in Linux shows that. So omniSupervisor looks for a folder again and again,
//! and tries a harmless program of Windows once after each start of Linux.

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Mutex, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use messages::canonical;

use crate::engine::Fault;
use crate::life::sign;

/// The ways in which Linux gets a folder or a drive of Windows.
pub const FOLDERS: [&str; 7] = ["9p", "drvfs", "virtiofs", "cifs", "smb3", "ntfs", "ntfs3"];

/// What Linux inside Windows says when Windows programs are switched off: it waits for Windows to
/// answer, and nobody does. This was measured on a real machine. Every other text counts as unknown.
const REFUSAL: [&str; 2] = ["ERROR: UtilAcceptVsock:", "accept4 failed 110"];

pub struct Windows {
    /// omniSupervisor's own folder.
    pub base: PathBuf,
    /// How long a try may take. On a real machine the refusal takes about ten seconds.
    pub patience: Duration,
    /// `None` until somebody has tried.
    pub tried: Mutex<Option<Result<(), String>>>,
}

impl Windows {
    pub fn new(base: PathBuf, patience: Duration) -> Self {
        Windows { base, patience, tried: Mutex::default() }
    }

    fn program(&self) -> PathBuf {
        self.base.join("harmless.exe")
    }

    fn digest(&self) -> PathBuf {
        self.base.join("harmless.sha256")
    }

    /// Names the start of Linux in which the program was refused.
    fn refused(&self) -> PathBuf {
        self.base.join("refused")
    }

    /// Keeps the harmless program and its digest, when a machine is set up.
    pub fn set_up(&self, harmless: &Path) -> Result<(), Fault> {
        let raw = fs::read(harmless).map_err(|fault| format!("{}: {fault}", harmless.display()))?;
        let digest = canonical::digest(&raw);
        let write = |path: PathBuf, raw: &[u8], mode: u32| {
            let made =
                fs::write(&path, raw).and_then(|()| fs::set_permissions(&path, fs::Permissions::from_mode(mode)));
            made.map_err(|fault| format!("{}: {fault}", path.display()))
        };
        write(self.program(), &raw, 0o755)?;
        write(self.digest(), digest.as_bytes(), 0o600)
    }

    /// Tries it once for each start of Linux. The switch cannot change before the next one.
    pub fn look(&self, linux: &str) {
        let before = fs::read_to_string(self.refused()).is_ok_and(|found| found == linux);
        let found = if before { Ok(()) } else { self.attempt() };
        if found.is_ok() && !before {
            // Without this file the next omniSupervisor tries again, and that is all.
            let _ = fs::write(self.refused(), linux);
        }
        *self.tried.lock().unwrap_or_else(PoisonError::into_inner) = Some(found);
    }

    /// What speaks against this machine, as far as Windows programs go.
    pub fn problem(&self) -> Option<String> {
        match &*self.tried.lock().unwrap_or_else(PoisonError::into_inner) {
            None => Some("nobody has tried yet whether a Windows program starts".to_owned()),
            Some(found) => found.clone().err(),
        }
    }

    fn attempt(&self) -> Result<(), String> {
        let shows_nothing = |why: &str| format!("the try to start a Windows program shows nothing: {why}");
        let raw =
            fs::read(self.program()).map_err(|fault| shows_nothing(&format!("its file cannot be read: {fault}")))?;
        if fs::read_to_string(self.digest()).ok() != Some(canonical::digest(&raw)) {
            return Err(shows_nothing("its digest is another one"));
        }
        let mut command = Command::new(self.program());
        command.env_clear().current_dir("/").stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
        let mut tried = command.spawn().map_err(|fault| shows_nothing(&fault.to_string()))?;
        let until = Instant::now() + self.patience;
        while tried.try_wait().map_err(|fault| shows_nothing(&fault.to_string()))?.is_none() {
            if Instant::now() > until {
                let _ = tried.kill().and_then(|()| tried.wait());
                return Err(shows_nothing("it did not end"));
            }
            sign();
            thread::sleep(Duration::from_millis(20));
        }
        // It prints one line at most, so nothing could fill up and block it before.
        let done = tried.wait_with_output().map_err(|fault| shows_nothing(&fault.to_string()))?;
        let said = String::from_utf8_lossy(&done.stderr);
        match done.status.code() {
            Some(1) if done.stdout.is_empty() && REFUSAL.iter().all(|part| said.contains(part)) => Ok(()),
            _ if done.status.success() || !done.stdout.is_empty() => {
                Err("Linux can start a Windows program".to_owned())
            }
            _ => Err(shows_nothing(&format!("{}: {}", done.status, said.trim()))),
        }
    }
}
