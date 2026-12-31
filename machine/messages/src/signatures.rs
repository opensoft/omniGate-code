//! Ed25519 signatures over the exact bytes of a value, in base64url without padding.

use ed25519_dalek::{Signature, Signer, SigningKey, VerifyingKey};
use serde_json::Value;

use crate::canonical::{self, Malformed};

const LETTERS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

/// The key that somebody else signs with, such as omniGate's service. It only checks.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PublicKey(VerifyingKey);

impl PublicKey {
    /// From 64 hexadecimal digits, as in the set-up file.
    pub fn from_hex(text: &str) -> Option<Self> {
        VerifyingKey::from_bytes(&crate::hex(text)?).ok().map(Self)
    }

    /// Whether this key signed this body. Only one spelling of a signature is right.
    pub fn signed(&self, body: &Value, signature: &str) -> bool {
        let (Ok(raw), Some(signature)) = (canonical::write(body), decode(signature)) else {
            return false;
        };
        self.0.verify_strict(&raw, &Signature::from_bytes(&signature)).is_ok()
    }

    /// The body of a message with exactly a `body` and a `signature`, when this key signed it.
    pub fn body<'a>(&self, message: &'a Value) -> Option<&'a Value> {
        let fields = message.as_object().filter(|fields| fields.len() == 2)?;
        let (body, signature) = (fields.get("body")?, fields.get("signature")?.as_str()?);
        self.signed(body, signature).then_some(body)
    }
}

/// The machine's own key. It has no text form, so no log can show it.
pub struct PrivateKey(SigningKey);

impl PrivateKey {
    /// From 64 hexadecimal digits, as in the set-up file.
    pub fn from_hex(text: &str) -> Option<Self> {
        crate::hex(text).map(|raw| Self(SigningKey::from_bytes(&raw)))
    }

    pub fn public(&self) -> PublicKey {
        PublicKey(self.0.verifying_key())
    }

    pub fn sign(&self, body: &Value) -> Result<String, Malformed> {
        Ok(encode(&self.0.sign(&canonical::write(body)?).to_bytes()))
    }
}

fn encode(raw: &[u8]) -> String {
    let mut text = String::with_capacity(raw.len().div_ceil(3) * 4);
    for part in raw.chunks(3) {
        let bits = (0..3).fold(0, |bits, n| bits << 8 | usize::from(part.get(n).copied().unwrap_or(0)));
        for n in 0..=part.len() {
            text.push(char::from(LETTERS[bits >> (18 - 6 * n) & 63]));
        }
    }
    text
}

/// The 64 bytes of a signature. The last letter has four bits that say nothing, and they have to be 0.
fn decode(text: &str) -> Option<[u8; 64]> {
    if text.len() != 86 {
        return None;
    }
    let (mut raw, mut bits, mut held) = ([0; 64], 0_u32, 0);
    let mut next = raw.iter_mut();
    for letter in text.bytes() {
        let value = LETTERS.iter().position(|&known| known == letter)?;
        bits = bits << 6 | u32::try_from(value).ok()?;
        held += 6;
        if held >= 8 {
            held -= 8;
            *next.next()? = u8::try_from(bits >> held).ok()?;
            bits &= (1 << held) - 1;
        }
    }
    (bits == 0).then_some(raw)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn key(n: u8) -> PrivateKey {
        PrivateKey::from_hex(&format!("{n:02x}").repeat(32)).unwrap()
    }

    #[test]
    fn a_signature_counts_for_its_key_and_its_body_only() {
        let body = json!({"a": 1});
        let signature = key(1).sign(&body).unwrap();
        assert!(key(1).public().signed(&body, &signature));
        assert!(!key(2).public().signed(&body, &signature));
        assert!(!key(1).public().signed(&json!({"a": 2}), &signature));
    }

    #[test]
    fn only_one_spelling_of_a_signature_is_right() {
        for n in 0..40 {
            let body = json!(n);
            let right = key(7).sign(&body).unwrap();
            let last = right.pop_last();
            let same_bytes = LETTERS[LETTERS.iter().position(|&l| char::from(l) == last.1).unwrap() + 1];
            let start = last.0;
            assert!(key(7).public().signed(&body, &right));
            for wrong in [
                format!("{right}=="),
                format!("{right}\n"),
                format!(" {right}"),
                start.clone(),
                format!("{start}{}", char::from(same_bytes)),
            ] {
                assert!(!key(7).public().signed(&body, &wrong), "{wrong:?} counted");
            }
        }
    }

    trait PopLast {
        fn pop_last(&self) -> (String, char);
    }

    impl PopLast for String {
        fn pop_last(&self) -> (String, char) {
            let mut start = self.clone();
            let last = start.pop().unwrap();
            (start, last)
        }
    }

    #[test]
    fn a_message_has_a_body_and_a_signature_and_nothing_else() {
        let body = json!({"a": 1});
        let signature = key(1).sign(&body).unwrap();
        let public = key(1).public();
        assert_eq!(public.body(&json!({"body": body, "signature": signature})), Some(&body));
        for other in [
            json!({"body": body, "signature": signature, "more": 1}),
            json!({"body": body}),
            json!({"signature": signature}),
            json!({"body": body, "signature": 1}),
            json!([body, signature]),
            json!(null),
        ] {
            assert_eq!(public.body(&other), None, "{other}");
        }
    }

    #[test]
    fn a_key_is_64_small_hexadecimal_digits() {
        let good = "ab".repeat(32);
        assert!(PrivateKey::from_hex(&good).is_some());
        for other in
            [good.to_uppercase(), good[1..].into(), format!("{good}0"), format!("{}é", &good[2..]), String::new()]
        {
            assert!(PrivateKey::from_hex(&other).is_none(), "{other}");
            assert!(PublicKey::from_hex(&other).is_none(), "{other}");
        }
    }

    #[test]
    fn a_public_key_that_accepts_anything_is_not_accepted_as_a_signer() {
        // The neutral point as a key: with it, some signatures would fit every message.
        let weak = PublicKey::from_hex(&format!("01{}", "00".repeat(31)));
        let zero = encode(&{
            let mut raw = [0; 64];
            raw[0] = 1;
            raw
        });
        assert!(weak.is_none_or(|key| !key.signed(&json!("anything"), &zero)));
    }
}
