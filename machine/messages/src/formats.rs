//! The published formats, read from the same files as omniGate's service, and those of the programs
//! on the machine among themselves, in `machine/formats`.
//!
//! They use a small part of JSON Schema, and only that part is known here. A message is refused when
//! its format has a rule that is not, so a new rule can never be passed over. A test notices it first.

use std::collections::BTreeMap;
use std::sync::LazyLock;

use serde_json::{Map, Value};

use crate::{moments, patterns};

macro_rules! formats {
    ($($folder:literal: $($name:ident $file:literal $about:literal)*;)*) => {
        #[derive(Debug, Clone, Copy, PartialEq, Eq)]
        pub enum Format { $($(#[doc = $about] $name),*),* }

        impl Format {
            pub const ALL: &[Format] = &[$($(Format::$name),*),*];

            fn name(self) -> &'static str {
                match self { $($(Format::$name => $file),*),* }
            }
        }

        static FILES: LazyLock<BTreeMap<&str, Value>> = LazyLock::new(|| BTreeMap::from([$($((
            $file,
            serde_json::from_str(include_str!(concat!($folder, $file, ".json")))
                .expect("a format that was built in is JSON"),
        )),*),*]));
    };
}

formats! {
    "../../../src/omnigate/service/formats/":
    Permit "permit" "A signed permit"
    WorkerRecord "worker-record" "The signed copy of the worker record"
    HostProof "host-proof" "What a machine signs when it shows a permit"
    HostCall "host-call" "What stands around every call of a machine"
    Host "host" "The calls of a machine, one for each operation"
    HostAnswers "host-answers" "The answers to a machine, one for each operation"
    Machine "machine" "The set-up file of a machine"
    Command "command" "A command file";
    "../../formats/":
    Orders "orders" "What omniManager orders from omniSupervisor, one for each order"
    OrderAnswer "order-answer" "What omniSupervisor answers"
    SupervisorList "supervisor-list" "omniSupervisor's own list of attempts";
}

/// What does not fit, and where.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Fault {
    pub at: String,
    pub why: &'static str,
}

const WRONG: &str = "this has the wrong form";
const UNKNOWN: &str = "this name is not known";
const MISSING: &str = "this is missing";
const RULE: &str = "the format has a rule that this program does not know";

/// The first thing in a message that its format does not have. `None` when all fits.
pub fn problem(format: Format, item: &Value) -> Option<Fault> {
    let file = &FILES[format.name()];
    fault(file, file, item, "")
}

/// The same for the call or the answer of one operation.
pub fn problem_of(format: Format, operation: &str, item: &Value) -> Option<Fault> {
    let file = &FILES[format.name()];
    match file["properties"].get(operation) {
        Some(rules) => fault(file, rules, item, operation),
        None => bad(operation, UNKNOWN),
    }
}

fn bad(at: &str, why: &'static str) -> Option<Fault> {
    Some(Fault { at: at.to_owned(), why })
}

fn below(at: &str, name: impl std::fmt::Display) -> String {
    if at.is_empty() { name.to_string() } else { format!("{at}.{name}") }
}

/// `file` is the format that a name such as `#/$defs/id` belongs to.
fn fault(file: &Value, rules: &Value, item: &Value, at: &str) -> Option<Fault> {
    match rules {
        Value::Bool(true) => None,
        Value::Bool(false) => bad(at, UNKNOWN),
        Value::Object(rules) => rules.iter().find_map(|(name, rule)| one(file, rules, name, rule, item, at)),
        _ => bad(at, RULE),
    }
}

fn one(file: &Value, rules: &Map<String, Value>, name: &str, rule: &Value, item: &Value, at: &str) -> Option<Fault> {
    let limit = || rule.as_i64().map(i128::from);
    let long = |n: usize| i128::try_from(n).ok();
    // A rule about texts says nothing about a number, and so on. `type` is what refuses those.
    let within = |found: Option<i128>, least: bool| match (found, limit()) {
        (_, None) => bad(at, RULE),
        (Some(found), Some(limit)) if least && found < limit || !least && found > limit => bad(at, WRONG),
        _ => None,
    };
    let letters = || item.as_str().and_then(|text| long(text.chars().count()));
    let number = || item.as_i64().map(i128::from).or_else(|| item.as_u64().map(i128::from));
    match name {
        "$schema" | "$id" | "$defs" | "description" => None,
        "$ref" => {
            let target = rule.as_str().unwrap_or_default();
            if let Some(name) = target.strip_prefix("#/$defs/") {
                return file["$defs"].get(name).map_or_else(|| bad(at, RULE), |rules| fault(file, rules, item, at));
            }
            let other = target.strip_prefix("urn:omnigate:provisional:").and_then(|name| FILES.get(name));
            other.map_or_else(|| bad(at, RULE), |other| fault(other, other, item, at))
        }
        "type" => {
            let names = rule.as_array().map_or(std::slice::from_ref(rule), Vec::as_slice);
            let fits = names.iter().map(|name| kind(name.as_str()?, item)).collect::<Option<Vec<_>>>();
            fits.map_or_else(
                || bad(at, RULE),
                |fits| {
                    if fits.contains(&true) { None } else { bad(at, WRONG) }
                },
            )
        }
        "const" => {
            if item == rule {
                None
            } else {
                bad(at, WRONG)
            }
        }
        "enum" => match rule.as_array() {
            Some(known) if known.contains(item) => None,
            Some(_) => bad(at, WRONG),
            None => bad(at, RULE),
        },
        "pattern" => match item.as_str().map(|text| patterns::fits(rule.as_str().unwrap_or_default(), text)) {
            None | Some(Some(true)) => None,
            Some(Some(false)) => bad(at, WRONG),
            Some(None) => bad(at, RULE),
        },
        "format" if rule == "date-time" => match item.as_str() {
            Some(text) if moments::read(text).is_none() => bad(at, WRONG),
            _ => None,
        },
        "minLength" => within(letters(), true),
        "maxLength" => within(letters(), false),
        "minimum" => within(number(), true),
        "maximum" => within(number(), false),
        "minItems" => within(item.as_array().and_then(|items| long(items.len())), true),
        "maxItems" => within(item.as_array().and_then(|items| long(items.len())), false),
        "minProperties" => within(item.as_object().and_then(|fields| long(fields.len())), true),
        "maxProperties" => within(item.as_object().and_then(|fields| long(fields.len())), false),
        "uniqueItems" if rule == true => item.as_array().and_then(|items| {
            let twice = (1..items.len()).find(|&n| items[..n].contains(&items[n]))?;
            bad(&below(at, twice), WRONG)
        }),
        "items" => item.as_array()?.iter().enumerate().find_map(|(n, item)| fault(file, rule, item, &below(at, n))),
        "propertyNames" => {
            item.as_object()?.keys().find_map(|name| fault(file, rule, &Value::from(name.as_str()), &below(at, name)))
        }
        "required" => {
            let Some(names) =
                rule.as_array().and_then(|names| names.iter().map(Value::as_str).collect::<Option<Vec<_>>>())
            else {
                return bad(at, RULE);
            };
            let fields = item.as_object()?;
            let lacking = names.into_iter().find(|name| !fields.contains_key(*name))?;
            bad(&below(at, lacking), MISSING)
        }
        "properties" => {
            let fields = item.as_object()?;
            rule.as_object().map_or_else(
                || bad(at, RULE),
                |known| known.iter().find_map(|(name, rules)| fault(file, rules, fields.get(name)?, &below(at, name))),
            )
        }
        "additionalProperties" => {
            let known = rules.get("properties").and_then(Value::as_object);
            let others =
                item.as_object()?.iter().filter(|(name, _)| known.is_none_or(|known| !known.contains_key(*name)));
            others.into_iter().find_map(|(name, item)| fault(file, rule, item, &below(at, name)))
        }
        "anyOf" | "oneOf" => {
            let Some(ways) = rule.as_array() else {
                return bad(at, RULE);
            };
            let fitting = ways.iter().filter(|rules| fault(file, rules, item, at).is_none()).count();
            if fitting == 1 || name == "anyOf" && fitting > 1 { None } else { bad(at, WRONG) }
        }
        _ => bad(at, RULE),
    }
}

fn kind(name: &str, item: &Value) -> Option<bool> {
    Some(match name {
        "object" => item.is_object(),
        "array" => item.is_array(),
        "string" => item.is_string(),
        "integer" => item.is_i64() || item.is_u64(),
        "boolean" => item.is_boolean(),
        "null" => item.is_null(),
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn check(rules: Value, item: Value) -> Option<Fault> {
        fault(&rules, &rules, &item, "")
    }

    /// Each value of every shape, so that no rule of a format can hide behind a value that it is not about.
    fn every_shape() -> [Value; 6] {
        [json!({"a": 1}), json!(["a"]), json!("a"), json!(1), json!(true), json!(null)]
    }

    /// Every rule in each format, wherever it stands.
    fn walk(rules: &Value, see: &mut impl FnMut(&Map<String, Value>, &str, &Value)) {
        let Some(rules) = rules.as_object() else {
            return;
        };
        for (name, rule) in rules {
            see(rules, name, rule);
            match name.as_str() {
                "properties" | "$defs" => rule.as_object().unwrap().values().for_each(|rules| walk(rules, see)),
                "items" | "propertyNames" | "additionalProperties" => walk(rule, see),
                "anyOf" | "oneOf" => rule.as_array().unwrap().iter().for_each(|rules| walk(rules, see)),
                _ => {}
            }
        }
    }

    #[test]
    fn every_rule_of_every_format_is_known() {
        let mut seen = 0;
        for &format in Format::ALL {
            let file = &FILES[format.name()];
            assert_eq!(file["$id"], format!("urn:omnigate:provisional:{}", format.name()));
            walk(file, &mut |rules, name, rule| {
                seen += 1;
                for item in every_shape() {
                    let found = one(file, rules, name, rule, &item, "");
                    assert!(found.is_none_or(|fault| fault.why != RULE), "{format:?}: {name} {rule}");
                }
            });
        }
        assert!(seen > 800, "only {seen} rules were seen");
    }

    #[test]
    fn a_rule_that_is_not_known_refuses_every_message() {
        for rules in [
            json!({"minimun": 1}),
            json!({"pattern": "^(a)$"}),
            json!({"format": "email"}),
            json!({"type": "number"}),
            json!({"$ref": "#/$defs/none"}),
            json!({"$ref": "https://example.org"}),
            json!({"uniqueItems": false}),
            json!({"maxLength": 1.5}),
            json!({"required": "a"}),
            json!(1),
        ] {
            assert_eq!(check(rules.clone(), json!("a")).map(|fault| fault.why), Some(RULE), "{rules}");
        }
    }

    #[test]
    fn each_rule_refuses_what_it_is_there_for() {
        for (rules, right, wrong) in [
            (json!({"type": "integer"}), json!(3), json!("3")),
            (json!({"type": ["object", "null"]}), json!(null), json!([])),
            (json!({"const": 1}), json!(1), json!(true)),
            (json!({"enum": ["a", "b"]}), json!("b"), json!("c")),
            (json!({"minLength": 2}), json!("éé"), json!("é")),
            (json!({"maxLength": 2}), json!("😀😀"), json!("aaa")),
            (json!({"minimum": 1}), json!(1), json!(-1)),
            (json!({"maximum": 9007199254740991_i64}), json!(9007199254740991_i64), json!(u64::MAX)),
            (json!({"minItems": 1}), json!([1]), json!([])),
            (json!({"maxItems": 1}), json!([1]), json!([1, 2])),
            (json!({"minProperties": 1}), json!({"a": 1}), json!({})),
            (json!({"maxProperties": 0}), json!({}), json!({"a": 1})),
            (json!({"uniqueItems": true}), json!([1, 2]), json!([1, 2, 1])),
            (json!({"items": {"type": "null"}}), json!([null]), json!([null, 1])),
            (json!({"propertyNames": {"const": "a"}}), json!({"a": 1}), json!({"b": 1})),
            (json!({"required": ["a"]}), json!({"a": null}), json!({"b": 1})),
            (json!({"properties": {"a": {"const": 1}}}), json!({"a": 1, "b": 2}), json!({"a": 2})),
            (
                json!({"properties": {"a": true}, "additionalProperties": false}),
                json!({"a": 1}),
                json!({"a": 1, "b": 1}),
            ),
            (json!({"additionalProperties": {"const": 1}}), json!({"a": 1}), json!({"a": 2})),
            (json!({"anyOf": [{"const": 1}, {"type": "integer"}]}), json!(1), json!("a")),
            (json!({"oneOf": [{"const": 1}, {"type": "integer"}]}), json!(2), json!(1)),
            (json!({"format": "date-time"}), json!("2024-02-29T00:00:00Z"), json!("2023-02-29T00:00:00Z")),
            (json!({"$ref": "#/$defs/x", "$defs": {"x": {"const": 1}}}), json!(1), json!(2)),
        ] {
            assert_eq!(check(rules.clone(), right.clone()), None, "{rules} {right}");
            assert!(check(rules.clone(), wrong.clone()).is_some_and(|fault| fault.why != RULE), "{rules} {wrong}");
        }
    }

    #[test]
    fn a_fault_names_its_place() {
        let rules = json!({"properties": {"list": {"items": {"required": ["name"], "additionalProperties": false, "properties": {"name": {"type": "string"}}}}}});
        for (item, at, why) in [
            (json!({"list": [{"name": "a"}, {}]}), "list.1.name", MISSING),
            (json!({"list": [{"name": "a", "more": 1}]}), "list.0.more", UNKNOWN),
            (json!({"list": [{"name": 1}]}), "list.0.name", WRONG),
        ] {
            assert_eq!(check(rules.clone(), item), Some(Fault { at: at.into(), why }));
        }
        assert_eq!(problem_of(Format::Host, "none", &json!({})), Some(Fault { at: "none".into(), why: UNKNOWN }));
    }
}
