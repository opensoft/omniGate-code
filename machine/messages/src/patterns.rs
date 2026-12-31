//! The few kinds of pattern that the published formats use: plain characters and sets of them, each
//! with a number of times.
//!
//! Each part takes as many characters as it can and gives none back. A pattern that would need more
//! than that refuses a text that another program accepts, and never the other way round.

struct Part {
    set: Vec<(char, char)>,
    least: usize,
    most: usize,
}

/// Whether the whole text fits. `None` when the pattern has something that is not known here.
pub fn fits(pattern: &str, text: &str) -> Option<bool> {
    let mut left = text.chars().peekable();
    let mut fits = true;
    for part in parts(pattern)? {
        let mut taken = 0;
        while taken < part.most
            && left.next_if(|c| part.set.iter().any(|(from, to)| (from..=to).contains(&c))).is_some()
        {
            taken += 1;
        }
        fits &= taken >= part.least;
    }
    Some(fits && left.next().is_none())
}

fn parts(pattern: &str) -> Option<Vec<Part>> {
    let mut left = pattern.strip_prefix('^')?.strip_suffix('$')?;
    let mut found = Vec::new();
    while let Some(first) = left.chars().next() {
        let (set, rest) = match first {
            '[' => {
                let (inside, rest) = left[1..].split_once(']')?;
                (set(inside)?, rest)
            }
            '\\' => {
                let escaped = left[1..].chars().next().filter(char::is_ascii_punctuation)?;
                (vec![(escaped, escaped)], &left[2..])
            }
            '.' | '(' | ')' | '|' | '*' | '+' | '?' | '{' | '}' | ']' | '^' | '$' => return None,
            plain => (vec![(plain, plain)], &left[plain.len_utf8()..]),
        };
        let (least, most, rest) = times(rest)?;
        found.push(Part { set, least, most });
        left = rest;
    }
    Some(found)
}

/// Single characters and ranges. A hyphen at the end stands for itself.
fn set(inside: &str) -> Option<Vec<(char, char)>> {
    let letters: Vec<char> = inside.chars().collect();
    let mut left = &letters[..];
    let mut found = Vec::new();
    if left.is_empty() || left.iter().any(|c| matches!(c, '^' | '\\' | '[')) {
        return None;
    }
    while let [from, rest @ ..] = left {
        left = match rest {
            ['-', to, rest @ ..] => {
                found.push((*from, *to));
                rest
            }
            _ => {
                found.push((*from, *from));
                rest
            }
        };
    }
    Some(found)
}

/// How often the part before it may stand there, and the rest of the pattern.
fn times(left: &str) -> Option<(usize, usize, &str)> {
    if let Some(rest) = left.strip_prefix('+') {
        return Some((1, usize::MAX, rest));
    }
    let Some(rest) = left.strip_prefix('{') else {
        return Some((1, 1, left));
    };
    let (inside, rest) = rest.split_once('}')?;
    let (least, most) = inside.split_once(',').unwrap_or((inside, inside));
    Some((least.parse().ok()?, most.parse().ok()?, rest))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_text_has_to_fit_as_a_whole() {
        for (pattern, right, wrong) in [
            ("^[a-c][a-c_.-]{0,3}$", vec!["a", "a-._", "cab"], vec!["", "_", "abcab", "d", "a\n", "\na", "aé"]),
            (
                "^sha256:[a-f0-9]{2}$",
                vec!["sha256:0f"],
                vec!["sha256:0F", "sha256:0", "sha256:0f0", "sha512:0f", "xsha256:0f"],
            ),
            ("^x\\.[0-9]{3}Z$", vec!["x.123Z"], vec!["x1123Z", "x.12Z", "x.123"]),
            (
                "^http://[a-z.]+:[0-9]{1,5}$",
                vec!["http://a.b:80"],
                vec!["http://:80", "http://a.b", "http://a.b:", "http://a.b:123456"],
            ),
        ] {
            for text in right {
                assert_eq!(fits(pattern, text), Some(true), "{pattern} {text:?}");
            }
            for text in wrong {
                assert_eq!(fits(pattern, text), Some(false), "{pattern} {text:?}");
            }
        }
    }

    #[test]
    fn a_pattern_that_is_not_known_fits_nothing() {
        for pattern in [
            "a", "^a", "a$", "^a|b$", "^(a)$", "^a*$", "^a?$", "^.$", "^\\d$", "^[^a]$", "^[\\d]$", "^[]$", "^[a$",
            "^a{1,}$", "^a{$",
        ] {
            assert_eq!(fits(pattern, "a"), None, "{pattern}");
        }
    }
}
