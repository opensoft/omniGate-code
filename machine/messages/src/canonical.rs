//! One way to write a message, and no other way to read it.
//!
//! JSON in UTF-8 without spaces. Names stand in the order of their code points. A `Value` keeps them
//! in the order of their UTF-8 bytes, which is the same. The tests notice when a library changes that.

use std::fmt;

use serde_json::Value;
use sha2::{Digest, Sha256};

/// Why some bytes are no message.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Malformed(pub &'static str);

impl fmt::Display for Malformed {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.0)
    }
}

impl std::error::Error for Malformed {}

/// Read a message. Its bytes have to be the only ones that this value can have. So a name that
/// stands twice, a space, a fraction or another way to write a character is noticed here.
pub fn read(raw: &[u8]) -> Result<Value, Malformed> {
    let value = serde_json::from_slice(raw).map_err(|_| Malformed("this is not JSON"))?;
    if write(&value)? != raw {
        return Err(Malformed("this JSON is not in the one form that a message has"));
    }
    Ok(value)
}

/// The exact bytes of a value. A value that not every reader would keep has none.
pub fn write(value: &Value) -> Result<Vec<u8>, Malformed> {
    keeps(value)?;
    serde_json::to_vec(value).map_err(|_| Malformed("this value cannot be written"))
}

fn keeps(value: &Value) -> Result<(), Malformed> {
    let text = |text: &str| match text.contains('\0') {
        true => Err(Malformed("a text holds a NUL character")),
        false => Ok(()),
    };
    match value {
        Value::Number(number) if number.is_f64() => Err(Malformed("a number is not a whole number, or too large")),
        Value::String(found) => text(found),
        Value::Array(items) => items.iter().try_for_each(keeps),
        Value::Object(fields) => fields.iter().try_for_each(|(name, value)| text(name).and_then(|()| keeps(value))),
        _ => Ok(()),
    }
}

/// The digest of bytes as they are. That of a text, such as an input, is the one of its UTF-8 bytes.
pub fn digest(raw: impl AsRef<[u8]>) -> String {
    let mut text = String::from("sha256:");
    for byte in Sha256::digest(raw.as_ref()) {
        text.extend([byte >> 4, byte & 15].map(|digit| char::from(b"0123456789abcdef"[usize::from(digit)])));
    }
    text
}

/// The digest of a value, which is the one of its exact bytes.
pub fn digest_of(value: &Value) -> Result<String, Malformed> {
    write(value).map(digest)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn only_one_spelling_of_a_value_is_read() {
        assert_eq!(read(br#"{"a":[1,"b"]}"#), Ok(json!({"a": [1, "b"]})));
        for other in [
            r#"{"a": 1}"#,
            r#"{"b":1,"a":1}"#,
            r#"{"a":1,"a":1}"#,
            r#"{"a":1}
"#,
            " 1",
            "1.0",
            "1e2",
            "-0",
            "01",
            r#""\u0061""#,
            r#""\/""#,
            r#""\u001F""#,
            "18446744073709551616",
            "\u{feff}1",
            "",
            "1 1",
        ] {
            assert!(read(other.as_bytes()).is_err(), "{other} was read");
        }
        assert!(read(b"\"\xff\"").is_err(), "bytes that are no UTF-8 were read");
    }

    #[test]
    fn a_text_that_not_every_reader_keeps_is_no_message() {
        for other in [json!("a\0"), json!({"a\0": 1}), json!([{"b": ["\0"]}]), json!(0.5)] {
            assert!(write(&other).is_err(), "{other} was written");
        }
        assert!(read(br#""\u0000""#).is_err());
        assert!(read(br#""\ud83d""#).is_err());
    }

    #[test]
    fn a_message_that_is_too_deep_is_refused_and_ends_nothing() {
        assert!(read("[".repeat(1_000_000).as_bytes()).is_err());
    }

    #[test]
    fn the_digest_of_nothing_is_the_known_one() {
        assert_eq!(digest(""), "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    }
}
