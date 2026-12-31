//! The container engine: its own interface over its local socket.

use std::io::{ErrorKind, Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use serde_json::Value;

use crate::engine::Fault;
use crate::life::sign;

/// The version of the interface that these questions were written for.
const VERSION: &str = "/v1.52";

const LARGEST: usize = 16 << 20;

pub struct Docker {
    pub socket: PathBuf,
    /// Nothing that is asked here takes longer, when the engine is well.
    pub patience: Duration,
}

impl Docker {
    /// One question and its answer. The engine gets each one once.
    pub fn ask(&self, method: &str, path: &str, body: Option<&Value>) -> Result<(u16, Vec<u8>), Fault> {
        let fault = |why: &str| format!("the container engine gives no answer to {method} {path}: {why}");
        sign();
        let until = Instant::now() + self.patience;
        let left = || Some(until.saturating_duration_since(Instant::now())).filter(|left| !left.is_zero());
        let mut stream = UnixStream::connect(&self.socket).map_err(|found| fault(&found.to_string()))?;
        let _ = stream.set_write_timeout(left());
        let body = body.map(Value::to_string).unwrap_or_default();
        // In version 1.0 an answer ends with its connection and never comes in pieces.
        let head = format!(
            "{method} {VERSION}{path} HTTP/1.0\r\nHost: engine\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n",
            body.len()
        );
        let sent = stream.write_all(head.as_bytes()).and_then(|()| stream.write_all(body.as_bytes()));
        sent.map_err(|found| fault(&found.to_string()))?;
        let (mut raw, mut piece) = (Vec::new(), vec![0; 64 << 10]);
        loop {
            sign();
            let Some(left) = left() else {
                return Err(fault("it takes too long"));
            };
            let _ = stream.set_read_timeout(Some(left));
            match stream.read(&mut piece) {
                Ok(0) => break,
                Ok(more) => raw.extend_from_slice(&piece[..more]),
                Err(found) if found.kind() == ErrorKind::Interrupted => {}
                Err(found) => return Err(fault(&found.to_string())),
            }
            if raw.len() > LARGEST {
                return Err(fault("the answer is too long"));
            }
        }
        answer(&raw).ok_or_else(|| fault("the answer is not a whole one"))
    }

    /// `None` when the engine does not know what is asked for.
    pub fn read(&self, path: &str) -> Result<Option<Value>, Fault> {
        let (status, raw) = self.ask("GET", path, None)?;
        match status {
            200 => {
                serde_json::from_slice(&raw).map(Some).map_err(|_| "the container engine answers with no JSON".into())
            }
            404 => Ok(None),
            _ => Err(refusal(status, &raw)),
        }
    }

    /// Asks for a change. Only the named answers say that it was made.
    pub fn tell(&self, method: &str, path: &str, body: Option<&Value>, made: &[u16]) -> Result<Value, Fault> {
        let (status, raw) = self.ask(method, path, body)?;
        if !made.contains(&status) {
            return Err(refusal(status, &raw));
        }
        Ok(serde_json::from_slice(&raw).unwrap_or_default())
    }
}

fn refusal(status: u16, raw: &[u8]) -> Fault {
    let said: Value = serde_json::from_slice(raw).unwrap_or_default();
    format!("the container engine answers {status}: {}", said["message"].as_str().unwrap_or("without a reason"))
}

/// The status and the body, when all of it is there.
fn answer(raw: &[u8]) -> Option<(u16, Vec<u8>)> {
    let end = raw.windows(4).position(|four| four == b"\r\n\r\n")?;
    let head = std::str::from_utf8(&raw[..end]).ok()?;
    let body = &raw[end + 4..];
    let mut lines = head.split("\r\n");
    let mut first = lines.next()?.split(' ');
    let status = first.next().filter(|version| version.starts_with("HTTP/1.")).and(first.next())?.parse().ok()?;
    for line in lines {
        let (name, value) = line.split_once(':')?;
        if name.eq_ignore_ascii_case("content-length") && value.trim().parse() != Ok(body.len()) {
            return None;
        }
        if name.eq_ignore_ascii_case("transfer-encoding") {
            return None;
        }
    }
    Some((status, body.to_owned()))
}

/// What the command printed, without the eight bytes that the engine puts before each piece.
pub fn printed(mut raw: &[u8]) -> Option<Vec<u8>> {
    let mut found = Vec::new();
    while !raw.is_empty() {
        let (head, rest) = raw.split_first_chunk::<8>()?;
        let long = u32::from_be_bytes([head[4], head[5], head[6], head[7]]) as usize;
        if !matches!(head[..4], [1 | 2, 0, 0, 0]) {
            return None;
        }
        found.extend_from_slice(rest.get(..long)?);
        raw = &rest[long..];
    }
    Some(found)
}
