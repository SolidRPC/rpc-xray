package rpcxray

import (
	"context"
	"io"
	"net/http"
	"strings"
	"time"
)

const probeBody = `{"jsonrpc":"2.0","id":1,"method":"eth_blockNumber","params":[]}`

type probeTarget struct {
	base    http.RoundTripper
	headers http.Header
}

func (x *Xray) Close() {
	x.mu.Lock()
	defer x.mu.Unlock()
	x.closed = true
	if x.stop != nil {
		x.stop()
	}
	x.probes = nil
}

func (x *Xray) track(r *http.Request, chain string, base http.RoundTripper) {
	if x.options.DisableProbes {
		return
	}
	url := r.URL.String()
	key := endpointKey(url, chain)
	x.mu.Lock()
	defer x.mu.Unlock()
	if x.closed {
		return
	}
	if x.probes == nil {
		x.probes = make(map[string]probeTarget)
		x.ctx, x.stop = context.WithCancel(context.Background())
	}
	_, exists := x.probes[key]
	headers := r.Header.Clone()
	for name := range headers {
		lower := strings.ToLower(name)
		switch lower {
		case "traceparent", "tracestate", "baggage", "x-request-id", "request-id", "x-correlation-id", "correlation-id", "b3", "x-amzn-trace-id", "x-cloud-trace-context", "uber-trace-id", "sentry-trace", "grpc-trace-bin", "x-ot-span-context", "idempotency-key", "x-trace-id", "x-span-id":
			delete(headers, name)
		default:
			if strings.HasPrefix(lower, "x-b3-") || strings.HasPrefix(lower, "x-datadog-") {
				delete(headers, name)
			}
		}
	}
	x.probes[key] = probeTarget{base, headers}
	if !exists {
		go x.poll(x.ctx, key, url, chain)
	}
}

func (x *Xray) poll(ctx context.Context, key, url, chain string) {
	ticker := time.NewTicker(time.Duration(x.options.ProbeIntervalSeconds) * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
		x.mu.Lock()
		target, ok := x.probes[key]
		recent := time.Since(x.passive[key]) < time.Duration(x.options.ProbeIntervalSeconds)*time.Second
		x.mu.Unlock()
		if !ok {
			return
		}
		if recent {
			continue
		}
		head := target.read(ctx, url)
		if ctx.Err() == nil {
			x.RecordProbe(url, chain, head)
		}
	}
}

func (p probeTarget) read(parent context.Context, url string) (head *uint64) {
	defer func() {
		if recover() != nil {
			head = nil
		}
	}()
	ctx, cancel := context.WithTimeout(parent, 5*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, strings.NewReader(probeBody))
	if err != nil {
		return nil
	}
	if p.headers != nil {
		req.Header = p.headers.Clone()
	}
	req.Header.Del("Content-Length")
	req.Header.Del("Content-Encoding")
	req.Header.Set("Accept-Encoding", "identity")
	req.Header.Set("Content-Type", "application/json")
	res, err := p.base.RoundTrip(req)
	if err != nil || res == nil || res.Body == nil {
		return nil
	}
	defer res.Body.Close()
	if res.StatusCode/100 != 2 {
		return nil
	}
	b, err := io.ReadAll(io.LimitReader(res.Body, 65537))
	if err != nil || len(b) > 65536 {
		return nil
	}
	n, ok := headFrom(parseRequest([]byte(probeBody)), b)
	if !ok {
		return nil
	}
	return &n
}
