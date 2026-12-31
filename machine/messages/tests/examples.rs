//! Every published example, as `examples/machine/check.mjs` reads them too.

use std::path::Path;

use messages::canonical::{digest, digest_of, read, write};
use messages::formats::{Format, problem, problem_of};
use messages::signatures::{PrivateKey, PublicKey};
use serde_json::{Value, json};

fn example(name: &str) -> Value {
    let file = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../examples/machine").join(name);
    serde_json::from_slice(&std::fs::read(&file).unwrap_or_else(|fault| panic!("{}: {fault}", file.display()))).unwrap()
}

fn rows(value: &Value) -> &Vec<Value> {
    value.as_array().filter(|rows| !rows.is_empty()).expect("a list with something in it")
}

fn text(value: &Value) -> &str {
    value.as_str().expect("a text")
}

/// The value has these bytes and this digest, and the bytes are read as this value.
fn exact(value: &Value, row: &Value) {
    let bytes = text(&row["bytes"]);
    assert_eq!(String::from_utf8(write(value).unwrap()).unwrap(), bytes);
    assert_eq!(read(bytes.as_bytes()).as_ref(), Ok(value));
    assert_eq!(digest(bytes), row["digest"]);
    assert_eq!(digest_of(value).unwrap(), row["digest"]);
}

#[test]
fn every_value_has_its_bytes_and_its_digest() {
    let (canonical, calls, command) = (example("canonical.json"), example("calls.json"), example("command.json"));
    for row in rows(&canonical).iter().chain(rows(&calls)).chain([&command]) {
        exact(&row["value"], row);
    }
}

#[test]
fn what_two_programs_could_read_differently_is_refused() {
    for row in rows(&example("unreadable.json")) {
        assert!(read(text(&row["bytes"]).as_bytes()).is_err(), "accepted although {}", row["what"]);
    }
}

#[test]
fn a_signed_message_is_accepted_and_each_changed_one_is_refused() {
    let keys = example("keys.json");
    for (name, format) in [
        ("permit.json", Some(Format::Permit)),
        ("worker-record.json", Some(Format::WorkerRecord)),
        ("host-proof.json", None),
    ] {
        let row = example(name);
        let key = PublicKey::from_hex(text(&keys[text(&row["signed_by"])])).unwrap();
        let message = &row["message"];
        exact(&message["body"], &row);
        assert_eq!(key.body(message), Some(&message["body"]), "{name}");
        if let Some(format) = format {
            assert_eq!(problem(format, message), None, "{name}");
        }
        for changed in rows(&row["changed"]) {
            assert_eq!(key.body(&changed["message"]), None, "{name}: accepted although {}", changed["what"]);
        }
    }
}

#[test]
fn this_side_signs_the_same_proof() {
    let (keys, row) = (example("keys.json"), example("host-proof.json"));
    let key = PrivateKey::from_hex(text(&keys["machine_private"])).unwrap();
    assert_eq!(key.public(), PublicKey::from_hex(text(&keys["machine"])).unwrap());
    let signature = key.sign(&row["message"]["body"]).unwrap();
    assert_eq!(signature, row["message"]["signature"]);
    let mut sent = row["message"]["body"].clone();
    sent["signature"] = json!(signature);
    assert_eq!(sent, row["sent"]);
    assert_eq!(problem(Format::HostProof, &sent), None);
}

#[test]
fn every_call_and_every_answer_has_its_format() {
    let (calls, answers) = (example("calls.json"), example("answers.json"));
    for row in rows(&calls) {
        assert_eq!(problem(Format::HostCall, &row["value"]), None);
        assert_eq!(problem_of(Format::Host, text(&row["operation"]), &row["value"]["call"]), None, "{}", row["bytes"]);
    }
    for row in rows(&answers) {
        assert_eq!(problem_of(Format::HostAnswers, text(&row["operation"]), &row["answer"]), None, "{}", row["answer"]);
    }
    assert_eq!(problem(Format::Machine, &example("machine.json")), None);
    assert_eq!(problem(Format::Command, &example("command.json")["value"]), None);
}

/// Each object inside a value, by the names and numbers that lead to it.
fn objects(value: &Value, at: Vec<String>, found: &mut Vec<Vec<String>>) {
    let inside: Vec<(String, &Value)> = match value {
        Value::Object(fields) => {
            found.push(at.clone());
            fields.iter().map(|(name, value)| (name.clone(), value)).collect()
        }
        Value::Array(items) => items.iter().enumerate().map(|(n, value)| (n.to_string(), value)).collect(),
        _ => return,
    };
    for (step, value) in inside {
        objects(value, [at.clone(), vec![step]].concat(), found);
    }
}

#[test]
fn a_name_that_no_format_has_is_refused_everywhere() {
    let (calls, answers, machine, command) =
        (example("calls.json"), example("answers.json"), example("machine.json"), example("command.json"));
    let whole = |format| move |value: &Value| problem(format, value);
    let part = |format, operation: String| move |value: &Value| problem_of(format, &operation, value);
    type Check = Box<dyn Fn(&Value) -> Option<messages::formats::Fault>>;
    let mut all: Vec<(&Value, Check)> =
        vec![(&machine, Box::new(whole(Format::Machine))), (&command["value"], Box::new(whole(Format::Command)))];
    for row in rows(&calls) {
        all.push((&row["value"]["call"], Box::new(part(Format::Host, text(&row["operation"]).into()))));
    }
    for row in rows(&answers) {
        all.push((&row["answer"], Box::new(part(Format::HostAnswers, text(&row["operation"]).into()))));
    }
    let (mut refused, mut open) = (0, Vec::new());
    for (value, check) in all {
        let mut places = Vec::new();
        objects(value, vec![], &mut places);
        for place in places {
            let mut changed = value.clone();
            let inside = place.iter().fold(&mut changed, |value, step| match value {
                Value::Array(items) => &mut items[step.parse::<usize>().unwrap()],
                other => &mut other[step],
            });
            inside["unknown"] = json!(1);
            if check(&changed).is_some() { refused += 1 } else { open.push(place.join(".")) }
        }
    }
    assert!(refused > 100, "only {refused} places were tried");
    // A machine shows a permit as it got it. The service compares the signature and not the form, and
    // it answers a proof in another form with the order to stop.
    open.sort();
    open.dedup();
    assert!(open.iter().all(|at| at.starts_with("permit.body") || at == "proof"), "{open:?}");
}
