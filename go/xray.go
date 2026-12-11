package rpcxray

import (
	"context"
	"fmt"
	"log"
	"math"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

const Version = "0.3.0"
const ContentType = "text/plain; version=0.0.4; charset=utf-8"

const (
	staleSeconds          = 180
	headFreshSeconds      = 120
	offerMonthlyRequests  = 100_000_000
	offerMinUptimeSeconds = 24 * 3600
	offerFailureRatio     = 0.01
)

var failures = map[string]bool{"http_error": true, "rate_limited": true, "rpc_error": true, "timeout": true, "network": true}

type Options struct {
	ProbeIntervalSeconds int
	DisableProbes        bool
	MaxBodyBytes         int
	ValuePerRequest      *float64
	RevenuePerHour       *float64
	DisableOffers        bool
	Logger               func(string)
}
type labels struct{ chain, provider, method, outcome, statusCode string }
type counterKey struct {
	name   string
	labels labels
}
type histogram struct {
	count   uint64
	sum     float64
	buckets []uint64
}
type headState struct {
	block           uint64
	highest         uint64
	rollbackSince   time.Time
	rollbackHighest uint64
	advanced        time.Time
	seen            time.Time
}
type Xray struct {
	ctx        context.Context
	stop       context.CancelFunc
	closed     bool
	probes     map[string]probeTarget
	mu         sync.Mutex
	options    Options
	passive    map[string]time.Time
	endpoints  map[string]labels
	counters   map[counterKey]float64
	histograms map[labels]*histogram
	heads      map[labels]headState
	started    time.Time
	total      uint64
	failed     uint64
	staleSeen  bool
	offered    bool
}

func New(options Options) *Xray {
	if options.ProbeIntervalSeconds <= 0 {
		options.ProbeIntervalSeconds = 15
	}
	if options.ProbeIntervalSeconds > 60 {
		options.ProbeIntervalSeconds = 60
	}
	if options.MaxBodyBytes <= 0 {
		options.MaxBodyBytes = 1024 * 1024
	}
	return &Xray{options: options, passive: map[string]time.Time{}, endpoints: map[string]labels{}, counters: map[counterKey]float64{}, histograms: map[labels]*histogram{}, heads: map[labels]headState{}, started: time.Now()}
}

func (x *Xray) observeHead(base labels, head uint64) {
	if base.provider == "other" {
		return
	}
	x.observeHeadAt(base, head, time.Now())
}

func (x *Xray) observeHeadAt(base labels, head uint64, now time.Time) {
	previous, exists := x.heads[base]
	if !exists || now.Sub(previous.seen).Seconds() > headFreshSeconds || head > previous.highest {
		x.heads[base] = headState{block: head, highest: head, advanced: now, seen: now}
		return
	}
	switch {
	case head == previous.highest:
		previous.rollbackSince = time.Time{}
	case previous.rollbackSince.IsZero():
		previous.rollbackSince = now
		previous.rollbackHighest = head
	case now.Sub(previous.rollbackSince).Seconds() >= headFreshSeconds:
		if head > previous.rollbackHighest {
			previous.advanced = now
		}
		previous.highest = max(head, previous.rollbackHighest)
		previous.rollbackSince = time.Time{}
	default:
		previous.rollbackHighest = max(head, previous.rollbackHighest)
	}
	if now.Sub(previous.advanced).Seconds() > staleSeconds {
		x.staleSeen = true
	}
	previous.block = head
	previous.seen = now
	x.heads[base] = previous
}

func (x *Xray) offerLine() string {
	if x.offered || x.options.DisableOffers || x.total == 0 {
		return ""
	}
	uptime := time.Since(x.started).Seconds()
	if uptime < offerMinUptimeSeconds {
		return ""
	}
	monthly := float64(x.total) / uptime * 30 * 24 * 3600
	if monthly < offerMonthlyRequests {
		return ""
	}
	if float64(x.failed)/float64(x.total) < offerFailureRatio && !x.staleSeen {
		return ""
	}
	x.offered = true
	return fmt.Sprintf("rpc-xray: this process sends about %dM RPC requests a month and %d of %d failed. SolidRPC offers a 14-day free trial or $100 credit. Email hello@solidrpc.io. Set DisableOffers: true to hide this message.", int64(math.Round(monthly/1_000_000)), x.failed, x.total)
}

func (x *Xray) emit(line string) {
	defer func() { _ = recover() }()
	if x.options.Logger != nil {
		x.options.Logger(line)
		return
	}
	log.Print(line)
}

func endpointKey(rawURL, chain string) string {
	if chain == "" {
		chain = "unknown"
	}
	return chain + "\x00" + rawURL
}

func (x *Xray) endpoint(rawURL, chain string) (labels, bool) {
	if chain == "" {
		chain = "unknown"
	}
	key := endpointKey(rawURL, chain)
	if base, ok := x.endpoints[key]; ok {
		return base, true
	}
	if len(x.endpoints) >= 32 {
		return labels{chain: "unknown", provider: "other"}, true
	}
	u, err := url.Parse(rawURL)
	if err != nil || u.Host == "" || (u.Scheme != "http" && u.Scheme != "https") {
		return labels{}, false
	}
	host := strings.ToLower(u.Host)
	if (u.Scheme == "http" && u.Port() == "80") || (u.Scheme == "https" && u.Port() == "443") {
		host = strings.ToLower(u.Hostname())
		if strings.Contains(host, ":") {
			host = "[" + host + "]"
		}
	}
	base := labels{chain: chain, provider: host}
	x.endpoints[key] = base
	return base, true
}

func (x *Xray) inc(name string, base labels, value float64) {
	key := counterKey{name, base}
	if _, exists := x.counters[key]; exists || len(x.counters)+len(x.histograms) < 5000 {
		x.counters[key] += value
	}
}

type Observation struct {
	key     string
	x       *Xray
	base    labels
	request *request

	started time.Time
	once    sync.Once
}

func (x *Xray) Start(rawURL, chain string, body []byte) (observation *Observation) {
	defer func() {
		if recover() != nil {
			observation = nil
		}
	}()
	if len(body) > x.options.MaxBodyBytes {
		return nil
	}
	r := parseRequest(body)
	if r == nil {
		return nil
	}
	x.mu.Lock()
	defer x.mu.Unlock()
	base, ok := x.endpoint(rawURL, chain)
	if !ok {
		return nil
	}
	return &Observation{key: endpointKey(rawURL, chain), x: x, base: base, request: r, started: time.Now()}
}

func (o *Observation) Finish(status int, body []byte, failure string) {
	o.finish(status, body, failure, true)
}
func (o *Observation) finish(status int, body []byte, failure string, complete bool) {
	if o == nil {
		return
	}
	defer func() { _ = recover() }()
	offer := ""
	defer func() {
		if offer != "" {
			o.x.emit(offer)
		}
	}()
	o.once.Do(func() {
		x := o.x
		if len(body) > x.options.MaxBodyBytes {
			body = nil
		}
		if status >= 400 {
			failure = ""
		}
		entries := classify(o.request, status, body, failure)
		if !complete {
			for i := range entries {
				if entries[i].Outcome == "ok" {
					entries[i].Outcome = "unverified"
				}
			}
		}
		seconds := time.Since(o.started).Seconds()
		x.mu.Lock()
		defer x.mu.Unlock()
		for _, entry := range entries {
			base := o.base
			base.method, base.outcome = entry.Method, entry.Outcome
			x.inc("rpc_xray_requests_total", base, 1)
		}
		if len(entries) == 0 {
			return
		}
		if status >= 100 && status <= 599 {
			base := o.base
			if complete && body != nil {
				x.inc("rpc_xray_response_bytes_total", base, float64(len(body)))
				x.inc("rpc_xray_sized_responses_total", base, 1)
			}
			base.statusCode = strconv.Itoa(status)
			x.inc("rpc_xray_http_responses_total", base, 1)
		}
		if failure == "" && status < 400 {
			if head, ok := headFrom(o.request, body); ok {
				x.observeHead(o.base, head)
				if _, tracked := x.endpoints[o.key]; tracked {
					x.passive[o.key] = time.Now()
				}
			}
		}
		x.total += uint64(len(entries))
		for _, entry := range entries {
			if failures[entry.Outcome] {
				x.failed++
			}
		}
		if x.total%10_000 < uint64(len(entries)) {
			offer = x.offerLine()
		}
		base := o.base
		base.method = entries[0].Method
		if o.request.batch {
			base.method = "batch"
		}
		h := x.histograms[base]
		if h == nil && len(x.counters)+len(x.histograms) < 5000 {
			h = &histogram{buckets: make([]uint64, len(contract.Buckets))}
			x.histograms[base] = h
		}
		if h != nil {
			h.count++
			h.sum += seconds
			for i, bound := range contract.Buckets {
				if seconds <= bound {
					h.buckets[i]++
				}
			}
		}
		if seconds > 1 {
			x.inc("rpc_xray_slow_seconds_total", o.base, seconds-1)
		}
	})
}

func (x *Xray) RecordProbe(rawURL, chain string, head *uint64) {
	defer func() { _ = recover() }()
	x.mu.Lock()
	defer x.mu.Unlock()
	base, ok := x.endpoint(rawURL, chain)
	if !ok {
		return
	}
	result := base
	result.outcome = "error"
	if head != nil {
		result.outcome = "ok"
		x.observeHead(base, *head)
	}
	x.inc("rpc_xray_probe_requests_total", result, 1)
}

func escape(value string) string {
	return strings.NewReplacer("\\", "\\\\", "\n", "\\n", "\"", "\\\"").Replace(value)
}
func renderLabels(base labels, extraKey, extraValue string) string {
	parts := []string{}
	for _, pair := range [][2]string{{"chain", base.chain}, {"provider", base.provider}, {"method", base.method}, {"outcome", base.outcome}, {"status_code", base.statusCode}, {extraKey, extraValue}} {
		if pair[0] != "" && pair[1] != "" {
			parts = append(parts, pair[0]+"=\""+escape(pair[1])+"\"")
		}
	}
	if len(parts) == 0 {
		return ""
	}
	return "{" + strings.Join(parts, ",") + "}"
}

func (x *Xray) Metrics() string {
	x.mu.Lock()
	defer x.mu.Unlock()
	families := map[string][]string{}
	types := map[string]string{}
	add := func(name, kind, labelText string, value any) {
		types[name] = kind
		families[name] = append(families[name], fmt.Sprintf("%s%s %v", name, labelText, value))
	}
	for key, value := range x.counters {
		base := key.labels
		text := renderLabels(base, "", "")
		if key.name == "rpc_xray_probe_requests_total" {
			result := base.outcome
			base.outcome = ""
			text = renderLabels(base, "result", result)
		}
		add(key.name, "counter", text, value)
	}
	for base, h := range x.histograms {
		name := "rpc_xray_request_duration_seconds"
		types[name] = "histogram"
		for i, bound := range contract.Buckets {
			families[name] = append(families[name], fmt.Sprintf("%s_bucket%s %d", name, renderLabels(base, "le", strconv.FormatFloat(bound, 'g', -1, 64)), h.buckets[i]))
		}
		families[name] = append(families[name], fmt.Sprintf("%s_bucket%s %d", name, renderLabels(base, "le", "+Inf"), h.count), fmt.Sprintf("%s_sum%s %v", name, renderLabels(base, "", ""), h.sum), fmt.Sprintf("%s_count%s %d", name, renderLabels(base, "", ""), h.count))
	}
	now := time.Now()
	fresh := map[labels]headState{}
	for base, head := range x.heads {
		if now.Sub(head.seen).Seconds() <= headFreshSeconds {
			fresh[base] = head
		}
	}
	best := map[string]uint64{}
	for base, head := range fresh {
		if head.block > best[base.chain] {
			best[base.chain] = head.block
		}
	}
	for base, head := range fresh {
		text := renderLabels(base, "", "")
		add("rpc_xray_head_block", "gauge", text, head.block)
		add("rpc_xray_head_last_advance_timestamp_seconds", "gauge", text, float64(head.advanced.UnixNano())/1e9)
		add("rpc_xray_head_age_seconds", "gauge", text, math.Max(0, now.Sub(head.advanced).Seconds()))
		add("rpc_xray_head_lag_blocks", "gauge", text, best[base.chain]-head.block)
	}
	for _, config := range []struct {
		name  string
		value *float64
	}{{"rpc_xray_value_per_request_usd", x.options.ValuePerRequest}, {"rpc_xray_revenue_per_hour_usd", x.options.RevenuePerHour}} {
		if config.value != nil && !math.IsNaN(*config.value) && !math.IsInf(*config.value, 0) && *config.value >= 0 {
			add(config.name, "gauge", "", *config.value)
		}
	}
	offers := 1
	if x.options.DisableOffers {
		offers = 0
	}
	add("rpc_xray_offers_enabled", "gauge", "", offers)
	add("rpc_xray_info", "gauge", `{version="`+Version+`",lang="go",classification="verified"}`, 1)
	names := make([]string, 0, len(families))
	for name := range families {
		names = append(names, name)
	}
	sort.Strings(names)
	var out strings.Builder
	for _, name := range names {
		fmt.Fprintf(&out, "# HELP %s rpc-xray %s.\n# TYPE %s %s\n", name, name, name, types[name])
		sort.Strings(families[name])
		for _, line := range families[name] {
			out.WriteString(line + "\n")
		}
	}
	return out.String()
}
