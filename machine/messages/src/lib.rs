//! What the programs on a machine share: the exact bytes of a message, its digest, its signature,
//! its format and the moments in it.
//!
//! omniGate's service has the same rules in Python. The published examples in `examples/machine`
//! show that both agree.

pub mod canonical;
pub mod formats;
pub mod moments;
mod patterns;
pub mod signatures;

/// The value of each hexadecimal digit, in small letters only. `None` when a text is anything else.
fn hex<const N: usize>(text: &str) -> Option<[u8; N]> {
    let digit = |c: u8| match c {
        b'0'..=b'9' => Some(c - b'0'),
        b'a'..=b'f' => Some(c - b'a' + 10),
        _ => None,
    };
    let (pairs, []) = text.as_bytes().as_chunks::<2>() else {
        return None;
    };
    if pairs.len() != N {
        return None;
    }
    let mut found = [0; N];
    for (byte, [high, low]) in found.iter_mut().zip(pairs) {
        *byte = digit(*high)? << 4 | digit(*low)?;
    }
    Some(found)
}
