//! The socket through which the orders come.

use std::fs;
use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::UnixStream;
use std::sync::Arc;
use std::thread;

use messages::canonical;
use supervisor::door;

use crate::files::Folder;
use crate::world::*;

#[test]
fn only_its_own_account_may_enter() {
    let folder = Folder::new("own");
    let inside = folder.0.join("door");
    drop(door::open(&inside).unwrap());
    let mode = |path: &std::path::Path| fs::symlink_metadata(path).unwrap().permissions().mode() & 0o777;
    assert_eq!((mode(&inside), mode(&inside.join("orders"))), (0o700, 0o600));
    door::open(&inside).expect("a socket that was left behind is replaced");
    for open in [0o701, 0o710, 0o755, 0o777] {
        fs::set_permissions(&inside, fs::Permissions::from_mode(open)).unwrap();
        assert!(door::open(&inside).is_err(), "a folder with the mode {open:o} is refused");
    }
    fs::set_permissions(&inside, fs::Permissions::from_mode(0o700)).unwrap();
    door::open(&inside).unwrap();
    let other = folder.0.join("link");
    std::os::unix::fs::symlink(&inside, &other).unwrap();
    assert!(door::open(&other).is_err(), "a link to a folder is refused");
}

#[test]
fn an_order_gets_its_answer_and_one_to_stop_gets_in_while_another_waits() {
    let folder = Folder::new("orders");
    let listener = door::open(&folder.0.join("door")).unwrap();
    let world = World::new();
    let program = Arc::new(world.program());
    // The thread ends with the test program. The socket has no other end.
    thread::spawn(move || door::serve(&listener, &|raw: &[u8]| program.carry_out(raw)));
    let path = folder.0.join("door");
    let give = |order: &serde_json::Value| {
        canonical::read(&door::give(&path, &canonical::write(order).unwrap()).unwrap()).unwrap()
    };
    let of = job(1);
    assert_eq!(give(&prepare(&of))["class"], "done");
    let meeting = Meeting::new();
    world.is().hold = Some(("start", meeting.clone()));
    thread::scope(|scope| {
        let slow = scope.spawn(|| give(&start(&of)));
        meeting.wait();
        assert_eq!(give(&stop(&of))["attempt"]["state"], "closed", "it does not wait for the start");
        meeting.wait();
        assert_eq!(slow.join().unwrap()["class"], "refused");
    });
    assert_eq!(world.ran(&of), 0);
    assert_eq!(give(&empty(&of))["slot"]["empty"], true);

    // Half an order, none at all, and one that is far too long.
    let whole = canonical::write(&look(&of)).unwrap();
    for raw in [&whole[..whole.len() - 1], b"", &vec![b'a'; (8 << 20) + 1]] {
        let mut stream = UnixStream::connect(path.join("orders")).unwrap();
        stream.write_all(raw).unwrap();
        stream.shutdown(std::net::Shutdown::Write).unwrap();
        let mut answer = Vec::new();
        stream.read_to_end(&mut answer).unwrap();
        assert_eq!(canonical::read(&answer).unwrap()["class"], "refused");
    }
}
