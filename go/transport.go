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
)

type Transport struct {
	Xray  *Xray
	Chain string
	Base  http.RoundTripper
}

func failureKind(err error, ctx context.Context, cancel <-chan struct{}) string {
	var timeout net.Error
	if errors.Is(err, context.DeadlineExceeded) || errors.Is(err, context.Canceled) || (errors.As(err, &timeout) && timeout.Timeout()) {
		return "timeout"
	}
	if ctx.Err() != nil {
		return "timeout"
	}
	select {
	case <-cancel:
		return "timeout"
	default:
	}
	return "network"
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
	response, err := base.RoundTrip(r)
	if err != nil {
		o.Finish(0, nil, failureKind(err, r.Context(), r.Cancel))
		return response, err
	}
	if o == nil || response == nil {
		return response, err
	}
	if length := response.ContentLength; length > 0 || (length == 0 && (response.Body == http.NoBody || response.Header.Get("Content-Length") == "0")) {
		o.responseLength = &length
	}
	encoding := strings.ToLower(response.Header.Get("Content-Encoding"))
	if response.StatusCode >= 400 || response.ContentLength > int64(t.Xray.options.MaxBodyBytes) || (encoding != "" && encoding != "identity") || response.Body == nil {
		o.Finish(response.StatusCode, nil, "")
	} else {
		response.Body = &bodyCapture{inner: response.Body, observation: o, status: response.StatusCode, cap: t.Xray.options.MaxBodyBytes, body: make([]byte, 0), remaining: response.ContentLength, context: r.Context(), cancel: r.Cancel}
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
	if n <= b.cap-len(b.body) {
		if b.remaining >= 0 {
			b.remaining -= int64(n)
		}
		if err != nil && err != io.EOF {
			failure = failureKind(err, b.context, b.cancel)
		} else {
			b.body = append(b.body, p[:n]...)
			if err != io.EOF && b.remaining != 0 {
				b.mu.Unlock()
				return n, err
			}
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
	b.observation.Finish(b.status, complete, "")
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
