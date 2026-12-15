use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{collections::BTreeMap, sync::LazyLock};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Contract {
    pub metric_help: BTreeMap<String, String>,
    pub methods: Vec<String>,
    pub chains: BTreeMap<String, String>,
    pub buckets: Vec<f64>,
    pub http_error_statuses: Vec<u16>,
    pub caller_codes: Vec<f64>,
    pub rate_patterns: Vec<String>,
    pub caller_patterns: Vec<String>,
    #[cfg(feature = "reqwest")]
    pub probe_dropped_headers: Vec<String>,
    #[cfg(feature = "reqwest")]
    pub probe_dropped_header_prefixes: Vec<String>,
}

pub(crate) static CONTRACT: LazyLock<Contract> = LazyLock::new(|| {
    serde_json::from_str(include_str!("contract.json")).expect("bundled contract must be valid")
});

pub fn chain_label(id: u64) -> String {
    CONTRACT
        .chains
        .get(&id.to_string())
        .cloned()
        .unwrap_or_else(|| format!("eip155:{id}"))
}

#[derive(Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Entry {
    pub method: String,
    pub outcome: String,
}

#[derive(Clone)]
pub(crate) struct Request {
    pub batch: bool,
    pub calls: Vec<(Value, String)>,
    head_ids: BTreeMap<String, bool>,
}

pub(crate) fn parse_request(body: &[u8]) -> Option<Request> {
    let value: Value = decode(body)?;
    let batch = value.is_array();
    let items = if let Value::Array(items) = value {
        items
    } else {
        vec![value]
    };
    if items.is_empty() {
        return None;
    }
    let mut calls = Vec::new();
    let mut head_ids = BTreeMap::new();
    for item in items {
        let method = item.as_object()?.get("method")?.as_str()?;
        let method = if CONTRACT.methods.iter().any(|known| known == method) {
            method
        } else {
            "other"
        };
        let latest = method == "eth_getBlockByNumber"
            && item.pointer("/params/0").and_then(Value::as_str) == Some("latest")
            && item["params"].is_array();
        if method == "eth_blockNumber" || latest {
            if let Some(id) = item.get("id").filter(|id| !id.is_null()) {
                head_ids.insert(id_key(id), latest);
            }
        }
        calls.push((
            item.get("id").cloned().unwrap_or(Value::Null),
            method.to_owned(),
        ));
    }
    Some(Request {
        batch,
        calls,
        head_ids,
    })
}

fn rpc_error(error: &Value) -> &'static str {
    let code = error.get("code").and_then(Value::as_f64);
    let message = error
        .get("message")
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_lowercase();
    if code == Some(429.0) || CONTRACT.rate_patterns.iter().any(|p| message.contains(p)) {
        return "rate_limited";
    }
    if code.is_some_and(|c| CONTRACT.caller_codes.contains(&c))
        || CONTRACT.caller_patterns.iter().any(|p| message.contains(p))
    {
        return "caller_error";
    }
    "rpc_error"
}

fn outcome(value: &Value) -> &'static str {
    if value.get("jsonrpc").is_some_and(|v| v != "2.0") {
        return "rpc_error";
    }
    if value.get("result").is_some() {
        return if value["jsonrpc"] == "2.0" && value.get("error").is_none() {
            "ok"
        } else {
            "rpc_error"
        };
    }
    rpc_error(&value["error"])
}

fn replies<'a>(request: &Request, payload: &'a Value) -> BTreeMap<String, Option<&'a Value>> {
    let mut indexed = BTreeMap::new();
    if payload.is_array() != request.batch {
        return indexed;
    }
    let items = payload
        .as_array()
        .map_or_else(|| std::slice::from_ref(payload), Vec::as_slice);
    for item in items {
        let id = &item["id"];
        if id.is_string() || id.is_number() {
            indexed
                .entry(id_key(id))
                .and_modify(|v| *v = None)
                .or_insert(Some(item));
        }
    }
    if request.batch {
        let mut seen = std::collections::BTreeSet::new();
        for (key, _) in &request.calls {
            let key = id_key(key);
            if !seen.insert(key.clone()) {
                indexed.remove(&key);
            }
        }
    }
    indexed
}

fn id_key(value: &Value) -> String {
    value.as_str().unwrap_or_default().to_owned()
}

fn numeric_key(raw: &str) -> Option<String> {
    let (mantissa, exponent) = raw.split_once(['e', 'E']).unwrap_or((raw, "0"));
    let sign = if mantissa.starts_with('-') { "-" } else { "" };
    let unsigned = mantissa.trim_start_matches('-');
    let (whole, fraction) = unsigned.split_once('.').unwrap_or((unsigned, ""));
    let digits = format!("{whole}{fraction}");
    let digits = digits.trim_start_matches('0');
    if digits.is_empty() {
        return Some("n0".into());
    }
    let significant = digits.trim_end_matches('0');
    let shift = (digits.len() - significant.len()) as i64 - fraction.len() as i64;
    let power = exponent.parse::<i64>().ok()?.checked_add(shift)?;
    Some(format!("n{sign}{significant}e{power}"))
}

fn wire_id(raw: &serde_json::value::RawValue) -> Value {
    let text = raw.get();
    match text.as_bytes()[0] {
        b'"' => serde_json::from_str::<String>(text)
            .map(|s| Value::String(format!("s{s}")))
            .unwrap_or(Value::Bool(false)),
        b'n' => Value::Null,
        b'-' | b'0'..=b'9' => numeric_key(text)
            .map(Value::String)
            .unwrap_or(Value::Bool(false)),
        _ => Value::Bool(false),
    }
}

struct Envelope {
    nested: bool,
}

impl<'de> serde::de::Visitor<'de> for Envelope {
    type Value = Value;

    fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("a JSON-RPC object")
    }

    fn visit_map<M: serde::de::MapAccess<'de>>(self, mut fields: M) -> Result<Value, M::Error> {
        let mut object = serde_json::Map::new();
        let mut duplicate = false;
        while let Some(key) = fields.next_key::<String>()? {
            let value = if !self.nested && key == "id" {
                wire_id(fields.next_value::<&serde_json::value::RawValue>()?)
            } else if !self.nested && matches!(key.as_str(), "result" | "error") {
                use serde::Deserializer;
                let raw = fields.next_value::<&serde_json::value::RawValue>()?.get();
                let mut decoder = serde_json::Deserializer::from_str(raw);
                let parsed = if raw.starts_with('{') {
                    decoder.deserialize_map(Envelope { nested: true })
                } else {
                    serde_json::from_str(raw)
                };
                parsed.map_err(serde::de::Error::custom)?
            } else {
                fields.next_value()?
            };
            duplicate |= object.insert(key, value).is_some();
        }
        if duplicate && self.nested {
            return Err(serde::de::Error::custom("ambiguous response fields"));
        }
        if duplicate {
            object.insert("id".into(), Value::Bool(false));
        }
        Ok(Value::Object(object))
    }
}

fn envelope(body: &[u8]) -> Option<Value> {
    use serde::Deserializer;
    let mut decoder = serde_json::Deserializer::from_slice(body);
    let value = decoder.deserialize_map(Envelope { nested: false }).ok()?;
    decoder.end().ok()?;
    Some(value)
}

fn decode(body: &[u8]) -> Option<Value> {
    if body.trim_ascii_start().first() != Some(&b'[') {
        return envelope(body);
    }
    let items: Vec<&serde_json::value::RawValue> = serde_json::from_slice(body).ok()?;
    Some(Value::Array(
        items
            .into_iter()
            .map(|item| envelope(item.get().as_bytes()).unwrap_or(Value::Null))
            .collect(),
    ))
}

pub(crate) fn classify(
    request: &Request,
    status: u16,
    body: Option<&[u8]>,
    failure: Option<&str>,
) -> Vec<Entry> {
    let all = |outcome: &str| {
        request
            .calls
            .iter()
            .map(|(_, method)| Entry {
                method: method.clone(),
                outcome: outcome.to_owned(),
            })
            .collect()
    };
    if let Some(failure) = failure {
        return all(failure);
    }
    if status == 429 {
        return all("rate_limited");
    }
    if status >= 500 || CONTRACT.http_error_statuses.contains(&status) {
        return all("http_error");
    }
    let mut entries = classify_body(request, body, all);
    if status >= 400 {
        for entry in &mut entries {
            if entry.outcome != "caller_error" {
                entry.outcome = "http_error".to_owned();
            }
        }
    }
    entries
}

fn classify_body(
    request: &Request,
    body: Option<&[u8]>,
    all: impl Fn(&str) -> Vec<Entry>,
) -> Vec<Entry> {
    let Some(body) = body else {
        return all("unverified");
    };
    let Some(payload) = decode(body) else {
        return all("rpc_error");
    };
    if payload["id"].is_null() && !payload["error"].is_null() {
        return all(outcome(&payload));
    }
    let by_id = replies(request, &payload);
    request
        .calls
        .iter()
        .map(|(id, method)| Entry {
            method: method.clone(),
            outcome: by_id
                .get(&id_key(id))
                .copied()
                .flatten()
                .map(outcome)
                .unwrap_or("rpc_error")
                .to_owned(),
        })
        .collect()
}

fn hex_head(value: Option<&Value>) -> Option<u64> {
    let text = value?.as_str()?;
    let digits = text.strip_prefix("0x")?;
    if digits.is_empty()
        || digits.len() > 16
        || !digits.bytes().all(|byte| byte.is_ascii_hexdigit())
    {
        return None;
    }
    u64::from_str_radix(digits, 16).ok()
}

pub(crate) fn head_from(request: &Request, body: &[u8]) -> Option<u64> {
    if request.head_ids.is_empty() {
        return None;
    }
    let payload: Value = decode(body)?;
    replies(request, &payload)
        .into_values()
        .flatten()
        .filter(|item| outcome(item) == "ok")
        .filter_map(|item| {
            let latest = request.head_ids.get(&id_key(item.get("id")?))?;
            hex_head(if *latest {
                item.pointer("/result/number")
            } else {
                item.get("result")
            })
        })
        .max()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ambiguous_nested_fields() {
        let request =
            parse_request(br#"{"id":1,"method":"eth_getBlockByNumber","params":["latest",false]}"#)
                .unwrap();
        for body in [
            br#"{"jsonrpc":"2.0","id":1,"result":{"number":"0x1","numb\u0065r":"0x64"}}"#.as_slice(),
            br#"{"jsonrpc":"2.0","id":1,"error":{"code":-32603,"code":-32602,"message":"invalid params"}}"#.as_slice(),
        ] {
            assert_eq!(classify(&request, 200, Some(body), None)[0].outcome, "rpc_error");
            assert_eq!(head_from(&request, body), None);
        }
    }

    #[test]
    fn passive_latest_block_batch() {
        let request = parse_request(br#"[{"method":"eth_getBlockByNumber","params":["latest",false],"id":1},{"method":"eth_getBlockByNumber","params":["safe",false],"id":2},{"method":"eth_getBlockByNumber","params":["latest",false],"id":3}]"#).unwrap();
        assert_eq!(head_from(&request, br#"[{"jsonrpc":"2.0","id":2,"result":{"number":"0xffff"}},{"jsonrpc":"2.0","id":1,"result":{"number":"0x29"}},{"jsonrpc":"2.0","id":3,"result":{"number":"wrong"}},{"jsonrpc":"2.0","id":9,"result":{"number":"0xff"}}]"#), Some(41));
    }

    #[test]
    fn shared_vectors() {
        let vectors: Vec<Value> = serde_json::from_str(include_str!("vectors.json")).unwrap();
        for vector in vectors {
            let expected: Vec<Entry> = serde_json::from_value(vector["expected"].clone()).unwrap();
            let entries = parse_request(vector["request"].as_str().unwrap().as_bytes())
                .map(|request| {
                    if vector["status"] == 200
                        && expected.iter().all(|entry| entry.outcome == "rpc_error")
                    {
                        if let Some(body) = vector["response"].as_str() {
                            assert_eq!(
                                head_from(&request, body.as_bytes()),
                                None,
                                "{}",
                                vector["name"]
                            );
                        }
                    }
                    classify(
                        &request,
                        vector["status"].as_u64().unwrap_or(0) as u16,
                        vector["response"].as_str().map(str::as_bytes),
                        vector["failure"].as_str(),
                    )
                })
                .unwrap_or_default();
            assert_eq!(entries, expected, "{}", vector["name"]);
        }
    }
}
