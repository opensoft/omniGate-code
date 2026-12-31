//! How an order comes in: through a socket in a folder that only root may enter.

use std::fs::{self, DirBuilder, Permissions};
use std::io::{self, Read, Write};
use std::net::Shutdown;
use std::os::fd::AsFd;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::Path;
use std::thread;
use std::time::Duration;

use crate::life::sign;

const NAME: &str = "orders";

/// An input of a million characters fits, however each one is written.
const LARGEST: u64 = 8 << 20;

/// How long the other side may take to hand over its order or to take the answer.
const PATIENCE: Duration = Duration::from_secs(10);

const ROUND: Duration = Duration::from_secs(1);

/// Opens the door. The folder has to belong to the account of this program and be closed to every
/// other one, because that is all that keeps others out.
pub fn open(folder: &Path) -> io::Result<UnixListener> {
    match DirBuilder::new().mode(0o700).create(folder) {
        Err(fault) if fault.kind() != io::ErrorKind::AlreadyExists => return Err(fault),
        _ => {}
    }
    let (found, own) = (fs::symlink_metadata(folder)?, fs::metadata("/proc/self")?.uid());
    if !found.is_dir() || found.uid() != own || found.mode() & 0o077 != 0 {
        return Err(io::Error::other("another account may enter the folder of the orders"));
    }
    let path = folder.join(NAME);
    match fs::remove_file(&path) {
        Err(fault) if fault.kind() != io::ErrorKind::NotFound => return Err(fault),
        _ => {}
    }
    let listener = UnixListener::bind(&path)?;
    // Waiting for an order ends after a second, so that the part that waits can give its sign of life.
    // The setting belongs to the socket, whatever Rust calls it.
    UnixStream::from(listener.as_fd().try_clone_to_owned()?).set_read_timeout(Some(ROUND))?;
    fs::set_permissions(&path, Permissions::from_mode(0o600))?;
    Ok(listener)
}

/// Takes orders until the program ends. Each one has its own thread, so that an order to stop gets in
/// while another one is carried out.
pub fn serve(listener: &UnixListener, carry_out: &(impl Fn(&[u8]) -> Vec<u8> + Sync)) {
    thread::scope(|scope| {
        for stream in listener.incoming() {
            sign();
            match stream {
                Ok(stream) => drop(scope.spawn(move || one(stream, carry_out))),
                Err(fault) if fault.kind() == io::ErrorKind::WouldBlock => {}
                // No more files, for example. Without a pause this would use up a processor.
                Err(_) => thread::sleep(Duration::from_millis(100)),
            }
        }
    });
}

/// One order, one answer. Nobody is told about a fault here, because then nobody is there any more.
fn one(mut stream: UnixStream, carry_out: &impl Fn(&[u8]) -> Vec<u8>) {
    let _ = stream.set_read_timeout(Some(PATIENCE));
    let _ = stream.set_write_timeout(Some(PATIENCE));
    let mut raw = Vec::new();
    // An order that did not arrive as a whole is none. One that is too long is refused as unreadable.
    if (&stream).take(LARGEST + 1).read_to_end(&mut raw).is_ok() {
        raw.truncate(if raw.len() as u64 > LARGEST { 0 } else { raw.len() });
        let _ = stream.write_all(&carry_out(&raw));
    }
}

/// Gives one order, once, and waits for the answer.
pub fn give(folder: &Path, raw: &[u8]) -> io::Result<Vec<u8>> {
    let mut stream = UnixStream::connect(folder.join(NAME))?;
    stream.write_all(raw)?;
    stream.shutdown(Shutdown::Write)?;
    let mut answer = Vec::new();
    stream.read_to_end(&mut answer)?;
    if answer.is_empty() { Err(io::ErrorKind::UnexpectedEof.into()) } else { Ok(answer) }
}
