use crate::{
    classify::{head_from, parse_request, CONTRACT},
    log_line, Logger, State, Xray,
};
use reqwest::{
    header::{
        HeaderMap, ACCEPT_ENCODING, CONTENT_ENCODING, CONTENT_LENGTH, CONTENT_TYPE,
        TRANSFER_ENCODING,
    },
    Client, Request,
};
use std::{
    error::Error,
    sync::{Arc, Mutex, OnceLock, Weak},
    time::Duration,
};
use tokio::task::AbortHandle;

const BODY: &str = r#"{"jsonrpc":"2.0","id":1,"method":"eth_blockNumber","params":[]}"#;
type Key = (String, String);

pub(crate) struct Worker {
    headers: HeaderMap,
    task: AbortHandle,
}
impl Drop for Worker {
    fn drop(&mut self) {
        self.task.abort();
    }
}

impl Xray {
    pub fn with_probe_client_builder(
        options: crate::Options,
        builder: reqwest::ClientBuilder,
    ) -> Result<Self, reqwest::Error> {
        let client = builder
            .redirect(reqwest::redirect::Policy::none())
            .build()?;
        let mut xray = Self::new(options);
        xray.probe_client = Arc::new(OnceLock::from(Ok(client)));
        Ok(xray)
    }

    pub(crate) fn track(&self, request: &Request, chain: &str) {
        let seconds = self.options.probe_interval_seconds.min(60);
        if seconds == 0 {
            return;
        }
        let key = (request.url().to_string(), chain.to_owned());
        let Ok(mut state) = self.state.lock() else {
            return;
        };
        if state.closed || !state.endpoints.contains_key(&key) {
            return;
        }
        let headers = probe_headers(request.headers());
        if let Some(worker) = state
            .workers
            .get_mut(&key)
            .filter(|w| !w.task.is_finished())
        {
            worker.headers = headers;
            return;
        }
        let Ok(runtime) = tokio::runtime::Handle::try_current() else {
            return;
        };
        let task = runtime
            .spawn(poll(
                std::sync::Arc::downgrade(&self.state),
                self.probe_client.clone(),
                self.options.logger.clone(),
                key.clone(),
                Duration::from_secs(seconds),
            ))
            .abort_handle();
        state.workers.insert(key, Worker { headers, task });
    }
}

async fn poll(
    state: Weak<Mutex<State>>,
    client: Arc<OnceLock<Result<Client, reqwest::Error>>>,
    logger: Option<Logger>,
    key: Key,
    period: Duration,
) {
    let mut timer = tokio::time::interval_at(tokio::time::Instant::now() + period, period);
    timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    loop {
        timer.tick().await;
        let headers = {
            let Some(shared) = state.upgrade() else {
                return;
            };
            let Ok(s) = shared.lock() else { return };
            let Some(worker) = s.workers.get(&key) else {
                return;
            };
            if s.passive
                .get(&key)
                .is_some_and(|last| last.elapsed() < period)
            {
                continue;
            }
            worker.headers.clone()
        };
        let client = client.get_or_init(|| {
            Client::builder()
                .redirect(reqwest::redirect::Policy::none())
                .build()
        });
        let outcome = match client {
            Ok(client) => read(client, &key.0, headers).await,
            Err(_) => Ok(None),
        };
        let Some(shared) = state.upgrade() else {
            return;
        };
        let warning = {
            let Ok(mut s) = shared.lock() else { return };
            if s.closed {
                return;
            }
            s.record_probe(&key.0, &key.1, outcome.ok().flatten());
            match (client, outcome) {
                (Err(error), _) if !s.warned_probe_build => {
                    s.warned_probe_build = true;
                    Some(build_warning(error))
                }
                (_, Err(message)) if s.warned_endpoints.insert(key.clone()) => {
                    let provider = &s.endpoints[&key][1].1;
                    Some(format!(
                        "rpc-xray: {provider} head probe returned {message}"
                    ))
                }
                _ => None,
            }
        };
        if let Some(message) = warning {
            log_line(logger.as_ref(), &message);
        }
    }
}

fn build_warning(error: &reqwest::Error) -> String {
    let cause = error.source().unwrap_or(error);
    format!("rpc-xray: default head probe client failed to initialize ({cause}). Configure a client with Xray::with_probe_client_builder.")
}

fn probe_headers(source: &HeaderMap) -> HeaderMap {
    let mut headers = HeaderMap::new();
    for (key, value) in source {
        let name = key.as_str();
        if CONTRACT
            .probe_dropped_headers
            .iter()
            .any(|header| header == name)
            || CONTRACT
                .probe_dropped_header_prefixes
                .iter()
                .any(|prefix| name.starts_with(prefix))
        {
            continue;
        }
        headers.append(key, value.clone());
    }
    headers
}

async fn read(
    client: &Client,
    url: &str,
    mut headers: HeaderMap,
) -> Result<Option<u64>, &'static str> {
    for name in [
        CONTENT_LENGTH,
        CONTENT_ENCODING,
        TRANSFER_ENCODING,
        ACCEPT_ENCODING,
        CONTENT_TYPE,
    ] {
        headers.remove(name);
    }
    let response = client
        .post(url)
        .headers(headers)
        .header(CONTENT_TYPE, "application/json")
        .header(ACCEPT_ENCODING, "identity")
        .timeout(Duration::from_secs(5))
        .body(BODY)
        .send()
        .await;
    let Ok(response) = response else {
        return Ok(None);
    };
    match response.status().as_u16() {
        401 => Err("HTTP 401. Configure authentication defaults with Xray::with_probe_client_builder."),
        403 => Err("HTTP 403. Check probe permissions and authentication defaults on Xray::with_probe_client_builder."),
        300..=399 => Err("HTTP 3xx. Set the endpoint to its final URL. Probes reject redirects."),
        200..=299 => Ok(response_head(response).await),
        _ => Ok(None),
    }
}

async fn response_head(mut response: reqwest::Response) -> Option<u64> {
    let mut data = Vec::new();
    while let Some(chunk) = response.chunk().await.ok()? {
        if data.len() + chunk.len() > 65536 {
            return None;
        }
        data.extend_from_slice(&chunk);
    }
    head_from(&parse_request(BODY.as_bytes())?, &data)
}

#[test]
fn filters_request_ids_without_changing_application_headers() {
    let mut h = HeaderMap::new();
    for name in [
        "authorization",
        "x-vendor-key",
        "cookie",
        "traceparent",
        "x-request-id",
        "x-b3-spanid",
    ] {
        h.insert(name, "value".parse().unwrap());
    }
    let filtered = probe_headers(&h);
    assert_eq!(h.len(), 6);
    assert_eq!(filtered.len(), 3);
    for name in ["authorization", "x-vendor-key", "cookie"] {
        assert_eq!(filtered[name], "value");
    }
}

#[test]
fn default_client_diagnostic_includes_build_cause_and_remedy() {
    let error = Client::builder()
        .user_agent("invalid\nagent")
        .build()
        .unwrap_err();
    let message = build_warning(&error);
    assert!(message.contains(&error.source().unwrap().to_string()));
    assert!(message.contains("default head probe client"));
    assert!(message.contains("Xray::with_probe_client_builder"));
}
