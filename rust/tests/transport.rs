#![cfg(feature = "reqwest")]

use solidrpc_rpc_xray::{Options, Xray};
use std::{
    sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    },
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpListener,
};

const REQUEST: &str = r#"{"jsonrpc":"2.0","id":1,"method":"eth_blockNumber","params":[]}"#;
const OK: &str = r#"{"jsonrpc":"2.0","id":1,"result":"0x10"}"#;

struct Server {
    url: String,
    calls: Arc<AtomicUsize>,
    task: tokio::task::JoinHandle<()>,
}
impl Drop for Server {
    fn drop(&mut self) {
        self.task.abort();
    }
}
async fn server(status: u16, body: String, delay: Duration) -> Server {
    serve(status, body, delay, String::new(), None).await
}

async fn serve(
    status: u16,
    body: String,
    delay: Duration,
    extra_headers: String,
    missing_key_status: Option<u16>,
) -> Server {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!(
        "http://{}/private?key=fixture-secret",
        listener.local_addr().unwrap()
    );
    let calls = Arc::new(AtomicUsize::new(0));
    let counter = calls.clone();
    let task = tokio::spawn(async move {
        loop {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut request = Vec::new();
            let mut chunk = [0; 4096];
            loop {
                let n = stream.read(&mut chunk).await.unwrap();
                if n == 0 {
                    break;
                }
                request.extend_from_slice(&chunk[..n]);
                if let Some(header_end) = request.windows(4).position(|w| w == b"\r\n\r\n") {
                    let headers = String::from_utf8_lossy(&request[..header_end]).to_lowercase();
                    let length: usize = headers
                        .lines()
                        .find_map(|l| l.strip_prefix("content-length: "))
                        .unwrap_or("0")
                        .parse()
                        .unwrap();
                    if request.len() >= header_end + 4 + length {
                        break;
                    }
                }
            }
            counter.fetch_add(1, Ordering::SeqCst);
            tokio::time::sleep(delay).await;
            let status = match missing_key_status {
                Some(denied)
                    if !String::from_utf8_lossy(&request)
                        .lines()
                        .take_while(|line| !line.is_empty())
                        .any(|line| line.eq_ignore_ascii_case("x-api-key: fixture-value")) =>
                {
                    denied
                }
                _ => status,
            };
            let response=format!("HTTP/1.1 {status} Test\r\n{extra_headers}Content-Length: {}\r\nContent-Type: application/json\r\nX-Fixture: unchanged\r\nConnection: close\r\n\r\n{body}",body.len());
            let _ = stream.write_all(response.as_bytes()).await;
        }
    });
    Server { url, calls, task }
}

#[tokio::test]
async fn passthrough_classification_and_no_extra_calls() {
    for (status, body, outcome) in [
        (200, OK, "ok"),
        (429, "rate limited", "rate_limited"),
        (503, "unavailable", "http_error"),
        (
            200,
            r#"{"id":1,"error":{"code":3,"message":"revert"}}"#,
            "caller_error",
        ),
        (200, "broken JSON", "rpc_error"),
    ] {
        let server = server(status, body.into(), Duration::ZERO).await;
        let xray = Xray::new(Options {
            probe_interval_seconds: 0,
            ..Options::default()
        });
        let client = reqwest::Client::new();
        let request = client.post(&server.url).body(REQUEST).build().unwrap();
        let response = xray.execute(&client, request, "ethereum").await.unwrap();
        assert_eq!(response.status().as_u16(), status);
        assert_eq!(response.headers()["x-fixture"], "unchanged");
        assert_eq!(response.url().as_str(), server.url);
        assert_eq!(response.bytes().await.unwrap().as_ref(), body.as_bytes());
        for _ in 0..5 {
            let metrics = xray.metrics();
            assert!(
                metrics.contains(&format!("outcome=\"{outcome}\"}} 1")),
                "{metrics}"
            );
            assert!(!metrics.contains("fixture-secret"));
            assert!(!metrics.contains("private"));
        }
        assert_eq!(server.calls.load(Ordering::SeqCst), 1);
    }
}

#[tokio::test]
async fn bounded_capture_unread_and_non_rpc() {
    let server = server(200, "x".repeat(200), Duration::ZERO).await;
    let xray = Xray::new(Options {
        max_body_bytes: 100,
        ..Options::default()
    });
    let client = reqwest::Client::new();
    let response = xray
        .execute(
            &client,
            client.post(&server.url).body(REQUEST).build().unwrap(),
            "base",
        )
        .await
        .unwrap();
    assert_eq!(response.bytes().await.unwrap().len(), 200);
    assert!(xray.metrics().contains("outcome=\"unverified\"} 1"));
    let xray = Xray::default();
    let response = xray
        .execute(
            &client,
            client.post(&server.url).body(REQUEST).build().unwrap(),
            "base",
        )
        .await
        .unwrap();
    drop(response);
    assert!(!xray.metrics().contains("rpc_xray_sized_responses_total{"));
    assert!(xray.metrics().contains("outcome=\"unverified\"} 1"));
    let response = xray
        .execute(&client, client.get(&server.url).build().unwrap(), "base")
        .await
        .unwrap();
    let _ = response.bytes().await.unwrap();
    assert!(xray.metrics().contains("outcome=\"unverified\"} 1"));
}

#[tokio::test]
async fn timeout_and_cancellation() {
    let server = server(200, OK.into(), Duration::from_secs(1)).await;
    let xray = Xray::default();
    let client = reqwest::Client::builder()
        .timeout(Duration::from_millis(30))
        .build()
        .unwrap();
    let error = xray
        .execute(
            &client,
            client.post(&server.url).body(REQUEST).build().unwrap(),
            "base",
        )
        .await
        .err()
        .unwrap();
    assert!(error.is_timeout());
    assert!(xray.metrics().contains("outcome=\"timeout\"} 1"));
    let client = reqwest::Client::new();
    let request = client.post(&server.url).body(REQUEST).build().unwrap();
    assert!(tokio::time::timeout(
        Duration::from_millis(30),
        xray.execute(&client, request, "base")
    )
    .await
    .is_err());
    let metrics = xray.metrics();
    assert!(metrics.contains("outcome=\"timeout\"} 1"));
    assert!(metrics.contains("outcome=\"cancelled\"} 1"));
    assert!(metrics.lines().any(|line| line
        .starts_with("rpc_xray_request_duration_seconds_count{")
        && line.ends_with("} 1")));
}

#[tokio::test]
async fn cancelled_body_read_has_status_but_no_latency() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = tokio::spawn(async move {
        let (mut stream, _) = listener.accept().await.unwrap();
        let mut buf = [0; 1024];
        stream.read_exact(&mut buf[..1]).await.unwrap();
        stream
            .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{")
            .await
            .unwrap();
        std::future::pending::<()>().await;
    });
    let xray = Xray::default();
    let client = reqwest::Client::new();
    let response = xray
        .execute(
            &client,
            client.post(url).body(REQUEST).build().unwrap(),
            "base",
        )
        .await
        .unwrap();
    assert!(
        tokio::time::timeout(Duration::from_millis(50), response.bytes())
            .await
            .is_err()
    );
    server.abort();
    let metrics = xray.metrics();
    assert!(metrics.contains("outcome=\"cancelled\"} 1"));
    assert!(metrics.contains("status_code=\"200\"} 1"));
    assert!(!metrics.contains("rpc_xray_request_duration_seconds_count"));
    assert!(!metrics.contains("rpc_xray_sized_responses_total"));
}

#[test]
fn probes_metrics_bounds_and_shared_clones() {
    let xray = Xray::new(Options {
        value_per_request: Some(0.1),
        revenue_per_hour: Some(100.0),
        ..Options::default()
    });
    let threads: Vec<_> = (0..4)
        .map(|_| {
            let xray = xray.clone();
            std::thread::spawn(move || {
                for _ in 0..50 {
                    xray.start("https://rpc.example", "ethereum", REQUEST.as_bytes())
                        .unwrap()
                        .finish(200, Some(OK.as_bytes()), None);
                    let _ = xray.metrics();
                }
            })
        })
        .collect();
    for thread in threads {
        thread.join().unwrap();
    }
    assert!(xray.metrics().contains("outcome=\"ok\"} 200"));
    xray.record_probe("https://rpc.example", "ethereum", Some(10));
    xray.record_probe("https://second.example", "ethereum", Some(20));
    xray.record_probe("https://rpc.example", "ethereum", None);
    assert!(xray
        .metrics()
        .contains("rpc_xray_head_lag_blocks{chain=\"ethereum\",provider=\"rpc.example\"} 10"));
    for i in 0..40 {
        xray.start(
            &format!("https://rpc{i}.example"),
            "ethereum",
            REQUEST.as_bytes(),
        )
        .unwrap()
        .finish(200, Some(OK.as_bytes()), None);
    }
    assert!(xray.metrics().contains("provider=\"other\""));
    assert_eq!(solidrpc_rpc_xray::chain_label(1), "ethereum");
    assert_eq!(solidrpc_rpc_xray::chain_label(123456), "eip155:123456");
}

#[tokio::test]
async fn scheduled_probe_and_shutdown() {
    assert_eq!(Options::default().probe_interval_seconds, 15);
    let server = server(200, OK.into(), Duration::ZERO).await;
    let client = reqwest::Client::new();
    let xray = Xray::new(Options {
        probe_interval_seconds: 1,
        ..Options::default()
    });
    let request = client
        .post(&server.url)
        .body(REQUEST.replace("eth_blockNumber", "eth_call"))
        .build()
        .unwrap();
    xray.execute(&client, request, "ethereum")
        .await
        .unwrap()
        .bytes()
        .await
        .unwrap();
    tokio::time::timeout(Duration::from_secs(4), async {
        while !xray.metrics().contains("rpc_xray_head_block{") {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .unwrap();
    xray.close();
    assert!(xray.metrics().contains("result=\"ok\"} 1"));
    tokio::time::sleep(Duration::from_millis(1100)).await;
    assert_eq!(server.calls.load(Ordering::SeqCst), 2);
}

#[test]
fn resumes_after_runtime_replacement_and_recent_head_expires() {
    let host = tokio::runtime::Runtime::new().unwrap();
    let s = host.block_on(server(200, OK.into(), Duration::ZERO));
    let x = Xray::new(Options {
        probe_interval_seconds: 1,
        ..Options::default()
    });
    for _ in 0..2 {
        let before = s.calls.load(Ordering::SeqCst);
        tokio::runtime::Runtime::new().unwrap().block_on(async {
            let client = reqwest::Client::new();
            let request = client.post(&s.url).body(REQUEST).build().unwrap();
            x.execute(&client, request, "ethereum")
                .await
                .unwrap()
                .bytes()
                .await
                .unwrap();
            for _ in 0..12 {
                x.start(&s.url, "ethereum", REQUEST.as_bytes())
                    .unwrap()
                    .finish(200, Some(OK.as_bytes()), None);
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
            assert_eq!(s.calls.load(Ordering::SeqCst), before + 1);
            tokio::time::timeout(Duration::from_secs(5), async {
                while s.calls.load(Ordering::SeqCst) < before + 2 {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                }
            })
            .await
            .unwrap();
        });
    }
}

#[tokio::test]
async fn only_application_requests_follow_redirects() {
    let destination = server(200, OK.into(), Duration::ZERO).await;
    let origin = serve(
        307,
        String::new(),
        Duration::ZERO,
        format!("Location: {}\r\n", destination.url),
        None,
    )
    .await;
    let messages = Arc::new(std::sync::Mutex::new(Vec::new()));
    let captured = messages.clone();
    let options = Options {
        logger: Some(Arc::new(move |line| {
            captured.lock().unwrap().push(line.to_owned())
        })),
        probe_interval_seconds: 1,
        ..Options::default()
    };
    for xray in [
        Xray::new(options.clone()),
        Xray::with_probe_client_builder(
            options,
            reqwest::Client::builder().redirect(reqwest::redirect::Policy::limited(10)),
        )
        .unwrap(),
    ] {
        messages.lock().unwrap().clear();
        let before = destination.calls.load(Ordering::SeqCst);
        let client = reqwest::Client::new();
        let request = client
            .post(&origin.url)
            .body(REQUEST.replace("eth_blockNumber", "eth_call"))
            .build()
            .unwrap();
        let reply = xray.execute(&client, request, "base").await.unwrap();
        assert_eq!(reply.bytes().await.unwrap(), OK);
        tokio::time::timeout(Duration::from_secs(5), async {
            while !xray.metrics().contains("result=\"error\"} 1") {
                tokio::time::sleep(Duration::from_millis(20)).await;
            }
        })
        .await
        .unwrap();
        xray.close();
        let lines = messages.lock().unwrap();
        assert_eq!(lines.len(), 1);
        assert!(lines[0].contains("HTTP 3xx"));
        assert_eq!(destination.calls.load(Ordering::SeqCst), before + 1);
        assert!(!xray.metrics().contains("rpc_xray_head_block{"));
    }
}

#[tokio::test]
async fn authenticated_probe_client_defaults_and_once_only_diagnostic() {
    fn authenticated_builder() -> reqwest::ClientBuilder {
        let mut defaults = reqwest::header::HeaderMap::new();
        defaults.insert("x-api-key", "fixture-value".parse().unwrap());
        reqwest::Client::builder().default_headers(defaults)
    }

    for (denied, configure_probe) in [(401, false), (403, false), (401, true)] {
        let origin = serve(200, OK.into(), Duration::ZERO, String::new(), Some(denied)).await;
        let messages = Arc::new(std::sync::Mutex::new(Vec::new()));
        let captured = messages.clone();
        let options = Options {
            probe_interval_seconds: 1,
            logger: Some(Arc::new(move |line| {
                captured.lock().unwrap().push(line.to_owned())
            })),
            ..Options::default()
        };
        let xray = if configure_probe {
            Xray::with_probe_client_builder(options, authenticated_builder()).unwrap()
        } else {
            Xray::new(options)
        };
        let app = authenticated_builder().build().unwrap();
        let request = app
            .post(&origin.url)
            .body(REQUEST.replace("eth_blockNumber", "eth_call"))
            .build()
            .unwrap();
        assert!(!request.headers().contains_key("x-api-key"));
        let response = xray.execute(&app, request, "base").await.unwrap();
        assert!(response.status().is_success());
        response.bytes().await.unwrap();

        let result = if configure_probe { "ok" } else { "error" };
        let target = format!("result=\"{result}\"}} 2");
        tokio::time::timeout(Duration::from_secs(8), async {
            while !xray.metrics().contains(&target) {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .unwrap();
        xray.close();
        assert_eq!(
            xray.metrics().contains("rpc_xray_head_block{"),
            configure_probe
        );
        let lines = messages.lock().unwrap();
        if configure_probe {
            assert!(lines.is_empty());
        } else {
            assert_eq!(lines.len(), 1);
            assert!(lines[0].contains(&format!("HTTP {denied}")));
            assert!(lines[0].contains("with_probe_client_builder"));
            assert!(!lines[0].contains("fixture"));
        }
    }
}

#[tokio::test]
async fn each_endpoint_logs_its_own_host_once() {
    let first = server(403, String::new(), Duration::ZERO).await;
    let second = server(401, String::new(), Duration::ZERO).await;
    let messages = Arc::new(std::sync::Mutex::new(Vec::new()));
    let captured = messages.clone();
    let xray = Xray::new(Options {
        logger: Some(Arc::new(move |line| {
            captured.lock().unwrap().push(line.to_owned())
        })),
        probe_interval_seconds: 1,
        ..Options::default()
    });
    let client = reqwest::Client::new();
    for origin in [&first, &second] {
        let request = client
            .post(&origin.url)
            .body(REQUEST.replace("eth_blockNumber", "eth_call"))
            .build()
            .unwrap();
        xray.execute(&client, request, "base")
            .await
            .unwrap()
            .bytes()
            .await
            .unwrap();
    }
    tokio::time::timeout(Duration::from_secs(8), async {
        while xray.metrics().matches("result=\"error\"} 2").count() < 2 {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .unwrap();
    xray.close();
    let lines = messages.lock().unwrap();
    assert_eq!(lines.len(), 2);
    for (origin, status) in [(&first, "HTTP 403"), (&second, "HTTP 401")] {
        let host = reqwest::Url::parse(&origin.url)
            .unwrap()
            .authority()
            .to_owned();
        assert!(lines
            .iter()
            .any(|line| line.contains(&host) && line.contains(status)));
    }
    assert!(lines
        .iter()
        .all(|line| !line.contains("/private") && !line.contains("fixture-secret")));
}
