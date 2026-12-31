//! The list on the disk.

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;

use serde_json::json;
use supervisor::list::{self, Begin, By, Disk, End, Entry, File, State};

use crate::world::{NOON, job};

/// A folder of its own for one test, gone afterwards.
pub struct Folder(pub PathBuf);

impl Folder {
    pub fn new(name: &str) -> Self {
        let path = std::env::temp_dir().join(format!("omnisupervisor-{}-{name}", std::process::id()));
        fs::create_dir(&path).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o700)).unwrap();
        Folder(path)
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn entries() -> Vec<Entry> {
    let command = json!({
        "version": "provisional.omnigate.command.1", "image": format!("sha256:{}", "a".repeat(64)),
        "run": ["/bin/turn", "äöü"], "inputs": ["brief"], "output": "answer",
    });
    let full = Entry {
        linux: Some("start-1".to_owned()),
        command: Some(command),
        stop_at: Some(NOON),
        begin: Begin::Seen,
        stopping: Some(By::Time),
        end: Some(End { by: By::Time, exit: Some(-1) }),
        used: Some(json!({"ms": 12, "highest": {"memory": 4096}, "partly": ["memory"]})),
        ..Entry::new(job(1), State::Started)
    };
    let bare = Entry { end: Some(End { by: By::NotKnown, exit: None }), ..Entry::new(job(2), State::Closed) };
    vec![full, bare, Entry::new(job(3), State::Closed)]
}

#[test]
fn a_list_is_read_as_it_was_written() {
    for entries in [vec![], entries()] {
        assert_eq!(list::read(&list::write(&entries).unwrap()), Ok(entries));
    }
}

#[test]
fn a_list_with_any_other_byte_does_not_count() {
    let raw = list::write(&entries()).unwrap();
    for at in 0..raw.len() {
        for change in [1, 0x20, 0x80] {
            let mut changed = raw.clone();
            changed[at] ^= change;
            assert!(list::read(&changed).is_err(), "byte {at} is another one");
        }
        assert!(list::read(&raw[..at]).is_err(), "only {at} bytes are there");
    }
    let one = entries().remove(2);
    assert!(list::read(&list::write(&[one.clone(), one]).unwrap()).unwrap_err().contains("twice"));
}

#[test]
fn the_list_on_the_disk_is_replaced_as_a_whole_and_belongs_to_one_account() {
    let folder = Folder::new("list");
    let mut file = File(folder.0.join("attempts.json"));
    assert!(file.read().is_err(), "a list that is missing is no empty list");
    file.set_up().unwrap();
    assert_eq!(list::read(&file.read().unwrap()), Ok(vec![]));
    // An interruption left something behind, and other accounts could read it.
    let new = folder.0.join("attempts.new");
    fs::write(&new, "half of a li").unwrap();
    file.write(b"the next one").unwrap();
    assert_eq!(file.read().unwrap(), b"the next one");
    assert!(!new.exists());
    assert_eq!(fs::metadata(&file.0).unwrap().permissions().mode() & 0o777, 0o600);
    assert!(file.set_up().is_err(), "a list that is there is never replaced by an empty one");
    assert_eq!(file.read().unwrap(), b"the next one");
    fs::create_dir(&new).unwrap();
    assert!(file.write(b"another one").is_err());
    assert_eq!(file.read().unwrap(), b"the next one", "after a fault the old list is still there");
}
