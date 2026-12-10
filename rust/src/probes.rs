use crate::{
    classify::{head_from, parse_request},
    State, Xray,
};
use reqwest::{
    header::{
        HeaderMap, ACCEPT_ENCODING, CONTENT_ENCODING, CONTENT_LENGTH, CONTENT_TYPE,
        TRANSFER_ENCODING,
    },
    Client, Request,
};
use std::{
    sync::{Mutex, Weak},
    time::Duration,
};
use tokio::task::AbortHandle;

const BODY: &str = r#"{"jsonrpc":"2.0","id":1,"method":"eth_blockNumber","params":[]}"#;
type Key = (String, String);

pub(crate) struct Worker {
    client: Client,
    headers: HeaderMap,
    task: AbortHandle,
}
impl Drop for Worker {
    fn drop(&mut self) {
        self.task.abort();
    }
}

impl Xray {
    pub(crate) fn track(&self, client: &Client, request: &Request, chain: &str) {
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
        let headers = request.headers().clone();
        if let Some(worker) = state.workers.get_mut(&key) {
            worker.client = client.clone();
            worker.headers = headers;
            return;
        }
        let Ok(runtime) = tokio::runtime::Handle::try_current() else {
            return;
        };
        let task = runtime
            .spawn(poll(
                std::sync::Arc::downgrade(&self.state),
                key.clone(),
                Duration::from_secs(seconds),
            ))
            .abort_handle();
        state.workers.insert(
            key,
            Worker {
                client: client.clone(),
                headers,
                task,
            },
        );
    }
}

async fn poll(state: Weak<Mutex<State>>, key: Key, period: Duration) {
    let mut timer = tokio::time::interval_at(tokio::time::Instant::now() + period, period);
    timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    loop {
        timer.tick().await;
        let (client, headers) = {
            let Some(shared) = state.upgrade() else {
                return;
            };
            let Ok(s) = shared.lock() else { return };
            let Some(worker) = s.workers.get(&key) else {
                return;
            };
            (worker.client.clone(), worker.headers.clone())
        };
        let head = read(client, &key.0, headers).await;
        let Some(shared) = state.upgrade() else {
            return;
        };
        let Ok(mut s) = shared.lock() else { return };
        if !s.closed {
            s.record_probe(&key.0, &key.1, head);
        }
    }
}

async fn read(client: Client, url: &str, mut headers: HeaderMap) -> Option<u64> {
    for name in [
        CONTENT_LENGTH,
        CONTENT_ENCODING,
        TRANSFER_ENCODING,
        ACCEPT_ENCODING,
        CONTENT_TYPE,
    ] {
        headers.remove(name);
    }
    let mut response = client
        .post(url)
        .headers(headers)
        .header(CONTENT_TYPE, "application/json")
        .header(ACCEPT_ENCODING, "identity")
        .timeout(Duration::from_secs(5))
        .body(BODY)
        .send()
        .await
        .ok()?;
    if !response.status().is_success() {
        return None;
    }
    let mut data = Vec::new();
    while let Some(chunk) = response.chunk().await.ok()? {
        if data.len() + chunk.len() > 65536 {
            return None;
        }
        data.extend_from_slice(&chunk);
    }
    head_from(&parse_request(BODY.as_bytes())?, &data)
}
