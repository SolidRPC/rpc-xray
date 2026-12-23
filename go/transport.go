package rpcxray

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"
)

type Transport struct {
	Xray  *Xray
	Chain string
	Base  http.RoundTripper
}

func failureKind(err error, ctx context.Context, cancel <-chan struct{}) string {
	cause := context.Cause(ctx)
	if ctx.Err() == context.Canceled && cause != context.DeadlineExceeded && errors.Is(err, cause) {
		return "cancelled"
	}
	var timeout net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &timeout) && timeout.Timeout()) {
		return "timeout"
	}
	stopped := errors.Is(err, context.Canceled) || errors.Is(err, cause)
	select {
	case <-cancel:
		for e := err; e != nil; e = errors.Unwrap(e) {
			message := e.Error()
			if message == "net/http: request canceled" || message == "net/http: request canceled while waiting for connection" {
				stopped = true
				break
			}
		}
		if deadline, ok := ctx.Deadline(); stopped && ok && !time.Now().Before(deadline) {
			return "timeout"
		}
	default:
	}
	if !stopped {
		return "network"
	}
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return "timeout"
	}
	return "cancelled"
}

func (t *Transport) begin(r *http.Request) (o *Observation) {
	defer func() {
		if recover() != nil {
			o = nil
		}
	}()
	if t.Xray == nil || r.Method != http.MethodPost || r.GetBody == nil || r.ContentLength > int64(t.Xray.options.MaxBodyBytes) {
		return nil
	}
	copy, err := r.GetBody()
	if err != nil {
		return nil
	}
	defer copy.Close()
	body, err := io.ReadAll(io.LimitReader(copy, int64(t.Xray.options.MaxBodyBytes)+1))
	if err != nil {
		return nil
	}
	return t.Xray.Start(r.URL.String(), t.Chain, body)
}

func (t *Transport) RoundTrip(r *http.Request) (*http.Response, error) {
	base := t.Base
	if base == nil {
		base = http.DefaultTransport
	}
	o := t.begin(r)
	if o != nil && o.base.provider != "other" {
		t.Xray.track(r, t.Chain, base)
	}
	response, err := base.RoundTrip(r)
	if err != nil {
		o.Finish(0, nil, failureKind(err, r.Context(), r.Cancel))
		return response, err
	}
	if o == nil || response == nil {
		return response, err
	}
	encoding := strings.ToLower(response.Header.Get("Content-Encoding"))
	if response.ContentLength > int64(t.Xray.options.MaxBodyBytes) || (encoding != "" && encoding != "identity") || response.Body == nil {
		o.Finish(response.StatusCode, nil, "")
	} else {
		response.Body = &bodyCapture{
			inner: response.Body, observation: o, status: response.StatusCode,
			cap: t.Xray.options.MaxBodyBytes, body: make([]byte, 0, max(0, response.ContentLength)),
			remaining: response.ContentLength, context: r.Context(), cancel: r.Cancel,
		}
	}
	return response, err
}

func (t *Transport) CloseIdleConnections() {
	base := t.Base
	if base == nil {
		base = http.DefaultTransport
	}
	if closer, ok := base.(interface{ CloseIdleConnections() }); ok {
		closer.CloseIdleConnections()
	}
}

type bodyCapture struct {
	mu          sync.Mutex
	inner       io.ReadCloser
	observation *Observation
	status, cap int
	body        []byte
	done        bool
	remaining   int64
	context     context.Context
	cancel      <-chan struct{}
}

func (b *bodyCapture) Read(p []byte) (int, error) {
	n, err := b.inner.Read(p)
	b.mu.Lock()
	if b.done {
		b.mu.Unlock()
		return n, err
	}

	var complete []byte
	var failure string
	if err != nil && err != io.EOF {
		failure = failureKind(err, b.context, b.cancel)
	} else if n <= b.cap-len(b.body) {
		if b.remaining >= 0 {
			b.remaining -= int64(n)
		}
		b.body = append(b.body, p[:n]...)
		if err != io.EOF && b.remaining != 0 {
			b.mu.Unlock()
			return n, err
		}
		if b.remaining <= 0 {
			complete = b.body
		}
	}
	b.done = true
	b.body = nil
	b.mu.Unlock()
	b.observation.Finish(b.status, complete, failure)
	return n, err
}

func (b *bodyCapture) Close() error {
	err := b.inner.Close()
	b.mu.Lock()
	if b.done {
		b.mu.Unlock()
		return err
	}
	b.done = true
	captured := b.body
	unknownLength := b.remaining < 0
	b.body = nil
	b.mu.Unlock()

	var complete []byte
	if unknownLength {
		trimmed := bytes.TrimLeft(captured, " \n\r\t")
		if len(trimmed) > 0 && (trimmed[0] == '{' || trimmed[0] == '[') && json.Valid(captured) {
			complete = captured
		}
	}
	b.observation.finish(b.status, complete, "", false)
	return err
}

func (x *Xray) Handler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		w.Header().Set("Content-Type", ContentType)
		_, _ = io.WriteString(w, x.Metrics())
	})
}
