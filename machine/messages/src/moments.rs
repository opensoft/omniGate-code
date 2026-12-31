//! Moments as texts and as milliseconds since the start of 1970, always in UTC.

const DAY: i64 = 86_400_000;

/// The milliseconds of `2026-01-05T10:00:05Z` or `2026-01-05T10:00:05.123Z`. A day or an hour that
/// does not exist has none, and neither has another way to write it.
pub fn read(text: &str) -> Option<i64> {
    let raw = text.as_bytes();
    let part = |from: usize, to: usize| {
        raw[from..to].iter().try_fold(0, |sum, c| c.is_ascii_digit().then(|| sum * 10 + i64::from(c - b'0')))
    };
    let millis = match raw.len() {
        20 => 0,
        24 if raw[19] == b'.' => part(20, 23)?,
        _ => return None,
    };
    let marks = [(4, b'-'), (7, b'-'), (10, b'T'), (13, b':'), (16, b':'), (raw.len() - 1, b'Z')];
    if marks.iter().any(|&(at, mark)| raw[at] != mark) {
        return None;
    }
    let (year, month, day) = (part(0, 4)?, part(5, 7)?, part(8, 10)?);
    let (hour, minute, second) = (part(11, 13)?, part(14, 16)?, part(17, 19)?);
    let there_is = year >= 1 && (1..=12).contains(&month) && (1..=days_in(year, month)).contains(&day);
    if !there_is || hour > 23 || minute > 59 || second > 59 {
        return None;
    }
    Some(days_before(year, month, day) * DAY + ((hour * 60 + minute) * 60 + second) * 1000 + millis)
}

/// The text to the second. A part of a second is cut off.
pub fn seconds(moment: i64) -> String {
    let (year, month, day) = date(moment.div_euclid(DAY));
    let left = moment.rem_euclid(DAY) / 1000;
    format!("{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z", left / 3600, left / 60 % 60, left % 60)
}

/// The text to the millisecond.
pub fn exact(moment: i64) -> String {
    format!("{}.{:03}Z", seconds(moment).trim_end_matches('Z'), moment.rem_euclid(1000))
}

fn days_in(year: i64, month: i64) -> i64 {
    match month {
        2 if year % 4 == 0 && (year % 100 != 0 || year % 400 == 0) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

/// Days from the start of 1970. A year is counted from March here, so that a leap day comes last.
fn days_before(year: i64, month: i64, day: i64) -> i64 {
    let (year, month) = if month > 2 { (year, month - 3) } else { (year - 1, month + 9) };
    365 * year + year.div_euclid(4) - year.div_euclid(100) + year.div_euclid(400) + (153 * month + 2) / 5 + day
        - 719_469
}

fn date(days: i64) -> (i64, i64, i64) {
    // A year has 365 or 366 days, so the first guess is never too early.
    let mut year = 1970 + if days < 0 { days / 366 } else { days / 365 };
    while days_before(year, 1, 1) > days {
        year -= 1;
    }
    let mut month = 12;
    while days_before(year, month, 1) > days {
        month -= 1;
    }
    (year, month, days - days_before(year, month, 1) + 1)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn known_moments_have_their_known_numbers() {
        for (text, number) in [
            ("1970-01-01T00:00:00Z", 0),
            ("1969-12-31T23:59:59Z", -1000),
            ("2000-02-29T12:00:00Z", 951_825_600_000),
            ("2026-01-05T10:00:05Z", 1_767_607_205_000),
            ("2026-01-05T10:00:05.123Z", 1_767_607_205_123),
            ("9999-12-31T23:59:59.999Z", 253_402_300_799_999),
        ] {
            assert_eq!(read(text), Some(number), "{text}");
        }
    }

    #[test]
    fn an_exact_text_keeps_every_millisecond() {
        for text in ["1969-12-31T23:59:59.999Z", "2026-01-05T10:00:05.000Z", "2026-01-05T10:00:05.007Z"] {
            assert_eq!(exact(read(text).unwrap()), text);
        }
    }

    #[test]
    fn every_day_is_written_as_it_is_read() {
        let (mut days, mut last) = (0, None);
        for year in 1890..2130 {
            for month in 1..=12 {
                for day in 1..=days_in(year, month) {
                    let text = format!("{year:04}-{month:02}-{day:02}T23:59:59Z");
                    let moment = read(&text).unwrap();
                    assert_eq!(seconds(moment), text);
                    assert!(last.is_none_or(|last| moment - last == DAY), "{text} is not one day later");
                    (days, last) = (days + 1, Some(moment));
                }
            }
        }
        assert_eq!(days, 87_658);
    }

    #[test]
    fn what_does_not_exist_or_is_written_otherwise_is_no_moment() {
        for text in [
            "2026-02-29T00:00:00Z",
            "2100-02-29T00:00:00Z",
            "2026-13-01T00:00:00Z",
            "2026-00-01T00:00:00Z",
            "2026-01-00T00:00:00Z",
            "2026-04-31T00:00:00Z",
            "2026-01-05T24:00:00Z",
            "2026-01-05T10:60:00Z",
            "2026-01-05T10:00:60Z",
            "0000-01-01T00:00:00Z",
            "2026-01-05T10:00:05",
            "2026-01-05 10:00:05Z",
            "2026-01-05T10:00:05z",
            "2026-01-05T10:00:05+00:00",
            "2026-01-05T10:00:05.1Z",
            "2026-01-05T10:00:05.1234Z",
            "2026-01-05T10:00:05,123Z",
            "2026-01-05T10:00:0٥Z",
            "+026-01-05T10:00:05Z",
            "2026-01-05T10:00:05Z\n",
            "",
        ] {
            assert_eq!(read(text), None, "{text}");
        }
    }
}
