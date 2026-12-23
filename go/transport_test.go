package rpcxray

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

type failingBody struct{ err error }

func (b failingBody) Read([]byte) (int, error) { return 0, b.err }
func (b failingBody) Close() error             { return nil }

func TestCancellationFailureClassification(t *testing.T) {
	for _, phase := range []string{"headers", "body"} {
		for _, mode := range []string{
			"legacy_cancel", "context_cancel", "cancel_before_deadline", "wrapped_cancel",
			"custom_cause", "expired_deadline", "future_deadline_network", "open_cancel_network",
			"shared_context_reset", "closed_channel_reset", "expired_deadline_reset", "network",
		} {
			t.Run(phase+"/"+mode, func(t *testing.T) {
				ctx := context.Background()
				var cancelChannel chan struct{}
				original := io.ErrUnexpectedEOF
				outcome := "network"
				switch mode {
				case "legacy_cancel", "closed_channel_reset":
					cancelChannel = make(chan struct{})
					close(cancelChannel)
					if mode == "legacy_cancel" {
						outcome = "cancelled"
						original = errors.New("net/http: request canceled")
					}
				case "context_cancel", "shared_context_reset":
					var cancel context.CancelFunc
					ctx, cancel = context.WithCancel(ctx)
					cancel()
					if mode == "context_cancel" {
						original = context.Canceled
						outcome = "cancelled"
					}
				case "cancel_before_deadline":
					var cancel context.CancelFunc
					ctx, cancel = context.WithTimeout(ctx, time.Minute)
					cancel()
					original = context.Canceled
					outcome = "cancelled"
				case "wrapped_cancel":
					original = errors.Join(errors.New("request stopped"), context.Canceled)
					outcome = "cancelled"
				case "custom_cause":
					var cancel context.CancelCauseFunc
					ctx, cancel = context.WithCancelCause(ctx)
					original = errors.New("sibling finished")
					cancel(original)
					outcome = "cancelled"
				case "expired_deadline", "expired_deadline_reset":
					var cancel context.CancelFunc
					ctx, cancel = context.WithDeadline(ctx, time.Now().Add(-time.Second))
					defer cancel()
					if mode == "expired_deadline" {
						original = context.DeadlineExceeded
						outcome = "timeout"
					}
				case "future_deadline_network":
					var cancel context.CancelFunc
					ctx, cancel = context.WithTimeout(ctx, time.Minute)
					defer cancel()
				case "open_cancel_network":
					cancelChannel = make(chan struct{})
				}
				x := New(Options{DisableProbes: true})
				transport := &Transport{Xray: x, Chain: "ethereum", Base: roundTripFunc(func(*http.Request) (*http.Response, error) {
					if phase == "headers" {
						return nil, original
					}
					return &http.Response{StatusCode: 200, Body: failingBody{original}, ContentLength: -1}, nil
				})}
				request, _ := http.NewRequestWithContext(ctx, "POST", "https://fixture.example", strings.NewReader(requestBody))
				request.Cancel = cancelChannel
				response, err := transport.RoundTrip(request)
				if phase == "body" {
					if err != nil {
						t.Fatal(err)
					}
					_, err = io.ReadAll(response.Body)
					_ = response.Body.Close()
				}
				if err != original {
					t.Fatal("original error identity changed")
				}
				metrics := x.Metrics()
				if strings.Contains(metrics, "rpc_xray_request_duration_seconds_count") != (outcome != "cancelled") ||
					strings.Contains(metrics, `status_code="200"} 1`) != (phase == "body") {
					t.Fatal(metrics)
				}
				if !strings.Contains(x.Metrics(), `outcome="`+outcome+`"} 1`) {
					t.Fatal(x.Metrics())
				}
			})
		}
	}
}

func TestSiblingTimeoutCause(t *testing.T) {
	first := &url.Error{Op: "Post", URL: "https://first.example", Err: context.DeadlineExceeded}
	ctx, cancel := context.WithCancelCause(context.Background())
	cancel(first)
	if got := failureKind(first, ctx, nil); got != "cancelled" {
		t.Fatalf("sibling stopped by the first request's timeout counted as %q", got)
	}
	if got := failureKind(context.DeadlineExceeded, ctx, nil); got != "timeout" {
		t.Fatalf("independent deadline counted as %q", got)
	}
	if got := failureKind(io.ErrUnexpectedEOF, ctx, nil); got != "network" {
		t.Fatalf("independent failure counted as %q", got)
	}
	own, stop := context.WithDeadlineCause(context.Background(), time.Now().Add(-time.Second), first)
	defer stop()
	if got := failureKind(first, own, nil); got != "timeout" {
		t.Fatalf("own timeout cause counted as %q", got)
	}
}

func TestParallelFailuresOnSharedContext(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	x := New(Options{DisableProbes: true})
	ready := make(chan struct{}, 2)
	transport := &Transport{Xray: x, Chain: "ethereum", Base: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		ready <- struct{}{}
		<-r.Context().Done()
		if r.URL.Path == "/reset" {
			return nil, io.ErrUnexpectedEOF
		}
		return nil, r.Context().Err()
	})}
	errs := make(chan error, 2)
	for _, path := range []string{"/reset", "/stopped"} {
		r, err := http.NewRequestWithContext(ctx, "POST", "https://fixture.example"+path, strings.NewReader(requestBody))
		if err != nil {
			t.Fatal(err)
		}
		go func() {
			_, err := transport.RoundTrip(r)
			errs <- err
		}()
	}
	<-ready
	<-ready
	cancel()
	first, second := <-errs, <-errs
	if !((first == io.ErrUnexpectedEOF && second == context.Canceled) || (first == context.Canceled && second == io.ErrUnexpectedEOF)) {
		t.Fatal(first, second)
	}
	metrics := x.Metrics()
	if !strings.Contains(metrics, `outcome="network"} 1`) || !strings.Contains(metrics, `outcome="cancelled"} 1`) {
		t.Fatal(metrics)
	}
}

func TestHTTPClientLegacyTimeout(t *testing.T) {
	original := errors.New("net/http: request canceled")
	x := New(Options{DisableProbes: true})
	client := &http.Client{Timeout: 20 * time.Millisecond, Transport: &Transport{Xray: x, Base: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		select {
		case <-r.Cancel:
			return nil, original
		case <-time.After(time.Second):
			return nil, errors.New("client did not cancel the transport")
		}
	})}}
	_, err := client.Post("https://fixture.example", "application/json", strings.NewReader(requestBody))
	var timeout net.Error
	if !errors.As(err, &timeout) || !timeout.Timeout() {
		t.Fatalf("caller error changed: %v", err)
	}
	if !strings.Contains(x.Metrics(), `outcome="timeout"} 1`) {
		t.Fatal(x.Metrics())
	}
}

func TestHTTPClientTimeoutDuringResponseBody(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = io.WriteString(w, `{"jsonrpc":"2.0",`)
		w.(http.Flusher).Flush()
		<-r.Context().Done()
	}))
	defer server.Close()
	x := New(Options{DisableProbes: true})
	client := &http.Client{Timeout: 30 * time.Millisecond, Transport: &Transport{Xray: x}}
	defer client.CloseIdleConnections()
	response, err := client.Post(server.URL, "application/json", strings.NewReader(requestBody))
	if err != nil {
		t.Fatal(err)
	}
	_, err = io.ReadAll(response.Body)
	_ = response.Body.Close()
	var timeout net.Error
	if !errors.As(err, &timeout) || !timeout.Timeout() {
		t.Fatalf("caller did not receive a timeout: %v", err)
	}
	if !strings.Contains(x.Metrics(), `outcome="timeout"} 1`) {
		t.Fatal(x.Metrics())
	}
}

func TestCloseBeforeEOF(t *testing.T) {
	const fault = `{"jsonrpc":"2.0","id":1,"error":{"code":-32603,"message":"failure"}}`
	for _, tc := range []struct {
		name, consumed string
		length         int64
		outcome        string
	}{
		{"chunked fault", fault, -1, "rpc_error"},
		{"trailing whitespace", fault + " \n", -1, "rpc_error"},
		{"non-JSON whitespace", fault + "\u00a0", -1, "unverified"},
		{"partial object", fault[:12], -1, "unverified"},
		{"unknown scalar", "42", -1, "unverified"},
		{"unread", "", -1, "unverified"},
		{"incomplete known length", fault, int64(len(fault) + 6), "unverified"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			x := New(Options{DisableProbes: true})
			body := io.MultiReader(strings.NewReader(tc.consumed), unexpectedRead{t})
			transport := Transport{Xray: x, Base: roundTripFunc(func(*http.Request) (*http.Response, error) {
				return &http.Response{StatusCode: 200, ContentLength: tc.length, Body: io.NopCloser(body)}, nil
			})}
			req, _ := http.NewRequest("POST", "http://fixture.test", strings.NewReader(requestBody))
			res, err := transport.RoundTrip(req)
			if err != nil {
				t.Fatal(err)
			}
			if tc.name == "chunked fault" {
				var payload struct{ Error struct{ Code int } }
				if err := json.NewDecoder(res.Body).Decode(&payload); err != nil || payload.Error.Code != -32603 {
					t.Fatal(payload, err)
				}
			} else if _, err := io.ReadFull(res.Body, make([]byte, len(tc.consumed))); err != nil {
				t.Fatal(err)
			}
			for i := 0; i < 2; i++ {
				if err := res.Body.Close(); err != nil {
					t.Fatal(err)
				}
			}
			if !strings.Contains(x.Metrics(), `outcome="`+tc.outcome+`"} 1`) {
				t.Fatal(x.Metrics())
			}
		})
	}
}

type unexpectedRead struct{ t *testing.T }

func (r unexpectedRead) Read([]byte) (int, error) {
	r.t.Fatal("telemetry read beyond the consumer")
	return 0, io.EOF
}

func TestChunkedBatchDecoderClose(t *testing.T) {
	const request = `[{"id":1,"method":"eth_blockNumber"},{"id":2,"method":"eth_call"}]`
	const response = `[{"id":2,"error":{"code":-32603}},{"jsonrpc":"2.0","id":1,"result":"0x10"}]`
	x := New(Options{DisableProbes: true})
	transport := &Transport{Xray: x, Chain: "ethereum", Base: roundTripFunc(func(*http.Request) (*http.Response, error) {
		chunks := io.MultiReader(strings.NewReader(response), unexpectedRead{t})
		return &http.Response{StatusCode: 200, ContentLength: -1, Body: io.NopCloser(chunks)}, nil
	})}
	req, _ := http.NewRequest("POST", "http://fixture.test", strings.NewReader(request))
	res, err := transport.RoundTrip(req)
	if err != nil {
		t.Fatal(err)
	}
	var decoded []json.RawMessage
	if err = json.NewDecoder(res.Body).Decode(&decoded); err != nil || len(decoded) != 2 {
		t.Fatal(decoded, err)
	}
	if err = res.Body.Close(); err != nil {
		t.Fatal(err)
	}
	metrics := x.Metrics()
	for _, sample := range []string{`method="eth_blockNumber",outcome="unverified"} 1`, `method="eth_call",outcome="rpc_error"} 1`, `rpc_xray_head_block{chain="ethereum",provider="fixture.test"} 16`} {
		if !strings.Contains(metrics, sample) {
			t.Fatalf("missing %s in %s", sample, metrics)
		}
	}
}

func TestUnsizedHTTPError(t *testing.T) {
	x := New(Options{DisableProbes: true})
	transport := Transport{Xray: x, Chain: "ethereum", Base: roundTripFunc(func(*http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 429, ContentLength: -1, Body: io.NopCloser(strings.NewReader("busy"))}, nil
	})}
	req, _ := http.NewRequest("POST", "http://fixture.test", strings.NewReader(requestBody))
	res, err := transport.RoundTrip(req)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	body, err := io.ReadAll(res.Body)
	if err != nil || string(body) != "busy" || gaugeLine(x, "rpc_xray_response_bytes_total", "fixture.test") != "4" || !strings.Contains(x.Metrics(), `outcome="rate_limited"} 1`) {
		t.Fatal(err, x.Metrics())
	}
}

func TestEarlyCloseDoesNotMeasureJSONPrefix(t *testing.T) {
	for _, partial := range []bool{true, false} {
		x := New(Options{DisableProbes: true})
		prefix := `{"id":1,"error":{"code":-32603,"message":"internal"}}`
		body := &bodyCapture{inner: io.NopCloser(strings.NewReader(prefix + strings.Repeat(" ", 512))), observation: x.Start("https://rpc.example", "base", []byte(`{"id":1,"method":"eth_call"}`)), status: 200, cap: 1024, remaining: -1}
		var reader io.Reader = body
		if partial {
			reader = io.LimitReader(body, int64(len(prefix)))
		}
		if _, err := io.ReadAll(reader); err != nil {
			t.Fatal(err)
		}
		body.Close()
		m := x.Metrics()
		if !strings.Contains(m, `outcome="rpc_error"`) || strings.Contains(m, "rpc_xray_sized_responses_total{") == partial {
			t.Fatal(m)
		}
	}
}

func TestTruncatedHTTPErrorKeepsStatusWithoutSize(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Length", "200")
		w.WriteHeader(503)
		_, _ = io.WriteString(w, "short")
	}))
	defer server.Close()
	x := New(Options{DisableProbes: true})
	client := http.Client{Transport: &Transport{Xray: x, Chain: "ethereum"}}
	response, err := client.Post(server.URL, "application/json", strings.NewReader(requestBody))
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	data, err := io.ReadAll(response.Body)
	if string(data) != "short" || !errors.Is(err, io.ErrUnexpectedEOF) {
		t.Fatal(string(data), err)
	}
	m := x.Metrics()
	if !strings.Contains(m, `status_code="503"} 1`) || !strings.Contains(m, `outcome="http_error"} 1`) || strings.Contains(m, "rpc_xray_sized_responses_total{") || strings.Contains(m, "rpc_xray_response_bytes_total{") {
		t.Fatal(m)
	}
}

func BenchmarkLargeReply(b *testing.B) {
	const logEntry = `{"address":"0x1234567890123456789012345678901234567890","blockNumber":"0x12345","topics":["0x0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"],"data":"0x0123456789abcdef"}`
	logs := func(n int) string {
		return "[" + strings.TrimSuffix(strings.Repeat(logEntry+",", n/(len(logEntry)+1)), ",") + "]"
	}
	req := func(id string, method string) string {
		return `{"jsonrpc":"2.0","id":` + id + `,"method":"` + method + `","params":[]}`
	}
	res := func(id string, result string) string {
		return `{"jsonrpc":"2.0","id":` + id + `,"result":` + result + `}`
	}
	for _, tc := range []struct{ name, request, reply string }{
		{"balance", req("1", "eth_getBalance"), res("1", `"0x12345"`)},
		{"receipt", req("1", "eth_getTransactionReceipt"), res("1", `{"logs":`+logs(5000)+"}")},
		{"latest", `{"jsonrpc":"2.0","id":1,"method":"eth_getBlockByNumber","params":["latest",true]}`, res("1", `{"number":"0x12345","transactions":`+logs(100000)+"}")},
		{"logs", req("1", "eth_getLogs"), res("1", logs(200000))},
		{"batch", "[" + req("1", "eth_getLogs") + "," + req("2", "eth_getLogs") + "]", "[" + res("2", logs(250000)) + "," + res("1", logs(250000)) + "]"},
	} {
		base := roundTripFunc(func(r *http.Request) (*http.Response, error) {
			r.Body.Close()
			return &http.Response{StatusCode: 200, ContentLength: int64(len(tc.reply)), Body: io.NopCloser(struct{ io.Reader }{strings.NewReader(tc.reply)})}, nil
		})
		for _, mode := range []string{"plain", "wrapped"} {
			b.Run(tc.name+"/"+mode, func(b *testing.B) {
				var transport http.RoundTripper = base
				if mode == "wrapped" {
					x := New(Options{DisableProbes: true})
					transport = &Transport{Xray: x, Chain: "ethereum", Base: base}
				}
				b.ReportAllocs()
				b.SetBytes(int64(len(tc.reply)))
				b.ResetTimer()
				for i := 0; i < b.N; i++ {
					req, err := http.NewRequest("POST", "http://fixture.test", strings.NewReader(tc.request))
					if err != nil {
						b.Fatal(err)
					}
					res, err := transport.RoundTrip(req)
					if err != nil {
						b.Fatal(err)
					}
					n, err := io.Copy(io.Discard, res.Body)
					res.Body.Close()
					if err != nil || n != res.ContentLength {
						b.Fatal(n, err)
					}
				}
				b.ReportMetric(float64(len(tc.reply)), "reply-B")
			})
		}
	}
}

func TestScheduledHeadProbe(t *testing.T) {
	x := New(Options{ProbeIntervalSeconds: 1})
	defer x.Close()
	if New(Options{}).options.ProbeIntervalSeconds != 15 || New(Options{ProbeIntervalSeconds: 120}).options.ProbeIntervalSeconds != 60 {
		t.Fatal("interval")
	}
	seen := make(chan string, 5)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		if string(b) == probeBody {
			seen <- r.Header.Get("Authorization")
		}
		io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":"0x10"}`)
	}))
	defer server.Close()
	client := http.Client{Transport: &Transport{Xray: x, Chain: "ethereum"}}
	for _, token := range []string{"old", "new"} {
		req, _ := http.NewRequest("POST", server.URL, strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"eth_call"}`))
		req.Header.Set("Authorization", token)
		res, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		io.Copy(io.Discard, res.Body)
		res.Body.Close()
	}
	select {
	case token := <-seen:
		if token != "new" {
			t.Fatal("stale credentials")
		}
	case <-time.After(4 * time.Second):
		t.Fatal("missing probe")
	}
	deadline := time.Now().Add(time.Second)
	for !strings.Contains(x.Metrics(), "rpc_xray_head_block{") && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	x.Close()
	if !strings.Contains(x.Metrics(), `result="ok"} 1`) {
		t.Fatal(x.Metrics())
	}
	select {
	case <-seen:
		t.Fatal("probe after close")
	case <-time.After(1100 * time.Millisecond):
	}
}

func TestPassiveHeadOnlySkipsMatchingProbe(t *testing.T) {
	x := New(Options{ProbeIntervalSeconds: 1})
	defer x.Close()
	seen := make(chan string, 16)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Traceparent") != "" || r.Header.Get("X-Request-ID") != "" || r.Header.Get("X-Vendor-Key") != "secret" {
			t.Error("wrong probe headers")
		}
		seen <- r.URL.Path
	}))
	defer server.Close()
	for _, path := range []string{"/active", "/other"} {
		req, _ := http.NewRequest("POST", server.URL+path, nil)
		req.Header.Set("Traceparent", "trace")
		req.Header.Set("X-Request-ID", "id")
		req.Header.Set("X-Vendor-Key", "secret")
		x.track(req, "eth", http.DefaultTransport)
		if req.Header.Get("Traceparent") != "trace" {
			t.Fatal("application headers changed")
		}
	}
	deadline := time.After(4 * time.Second)
	for {
		x.Start(server.URL+"/active", "eth", []byte(probeBody)).Finish(200, []byte("{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":\"0x1\"}"), "")
		select {
		case path := <-seen:
			if path != "/other" {
				t.Fatal("probed active endpoint")
			}
			goto resume
		case <-deadline:
			t.Fatal("other endpoint suppressed")
		case <-time.After(50 * time.Millisecond):
		}
	}
resume:
	for {
		select {
		case path := <-seen:
			if path == "/active" {
				return
			}
		case <-deadline:
			t.Fatal("probe did not resume")
		}
	}
}

func TestCallerErrorAtHTTP400(t *testing.T) {
	const body = `{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"invalid params"}}`
	x := New(Options{DisableProbes: true})
	transport := Transport{Xray: x, Chain: "ethereum", Base: roundTripFunc(func(*http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 400, ContentLength: int64(len(body)), Body: io.NopCloser(strings.NewReader(body))}, nil
	})}
	req, _ := http.NewRequest("POST", "http://fixture.test", strings.NewReader(requestBody))
	res, err := transport.RoundTrip(req)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	got, err := io.ReadAll(res.Body)
	if err != nil || res.StatusCode != 400 || string(got) != body {
		t.Fatal(res.StatusCode, string(got), err)
	}
	m := x.Metrics()
	if !strings.Contains(m, `status_code="400"} 1`) || !strings.Contains(m, `outcome="caller_error"} 1`) {
		t.Fatal(m)
	}
}
