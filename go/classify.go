package rpcxray

import (
	"bytes"
	"encoding/json"
	"math/big"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

type sdkContract struct {
	MetricHelp                 map[string]string
	Methods                    []string
	Chains                     map[string]string
	Buckets                    []float64
	HTTPErrorStatuses          []int
	CallerCodes                []float64
	RatePatterns               []string
	CallerPatterns             []string
	ProbeDroppedHeaders        []string
	ProbeDroppedHeaderPrefixes []string
}

var contract = func() sdkContract {
	var value sdkContract
	if err := json.Unmarshal([]byte(contractJSON), &value); err != nil {
		panic(err)
	}
	return value
}()

func ChainLabel(id uint64) string {
	key := strconv.FormatUint(id, 10)
	if name, ok := contract.Chains[key]; ok {
		return name
	}
	return "eip155:" + key
}

type Entry struct {
	Method  string `json:"method"`
	Outcome string `json:"outcome"`
}
type call struct {
	id          string
	method      string
	latestBlock bool
}
type request struct {
	batch bool
	calls []call
}

func idKey(value any) string {
	number, ok := value.(json.Number)
	if !ok {
		encoded, _ := json.Marshal(value)
		return string(encoded)
	}
	mantissa := number.String()
	var exponent big.Int
	if split := strings.IndexAny(mantissa, "eE"); split >= 0 {
		exponent.SetString(mantissa[split+1:], 10)
		mantissa = mantissa[:split]
	}
	sign := ""
	if strings.HasPrefix(mantissa, "-") {
		sign = "-"
		mantissa = mantissa[1:]
	}
	integer, fraction, _ := strings.Cut(mantissa, ".")
	digits := strings.TrimLeft(integer+fraction, "0")
	if digits == "" {
		return "0"
	}
	significand := strings.TrimRight(digits, "0")
	shift := len(digits) - len(significand) - len(fraction)
	exponent.Add(&exponent, big.NewInt(int64(shift)))
	if exponent.Sign() == 0 {
		return sign + significand
	}
	return sign + significand + "e" + exponent.String()
}

func nextValidatedValue(data []byte) (json.RawMessage, []byte) {
	data = bytes.TrimLeft(data, " \t\r\n,:")
	depth := 0
	for i := 0; i < len(data); i++ {
		switch data[i] {
		case '"':
			for i++; i < len(data); i++ {
				if data[i] == '\\' {
					i++
					continue
				}
				if data[i] == '"' {
					break
				}
			}
			if depth == 0 {
				return data[:i+1], data[i+1:]
			}
		case '[', '{':
			depth++
		case ']', '}':
			if depth == 0 {
				return data[:i], data[i:]
			}
			depth--
			if depth == 0 {
				return data[:i+1], data[i+1:]
			}
		case ',', ' ', '\t', '\n', '\r':
			if depth == 0 {
				return data[:i], data[i:]
			}
		}
	}
	return data, nil
}

func decodeEnvelope(raw json.RawMessage) any {
	if raw[0] != '{' {
		return nil
	}
	object, duplicate := decodeObject(raw, "")
	if duplicate {
		object["id"] = false
	}
	return object
}

func decodeObject(raw json.RawMessage, parent string) (map[string]any, bool) {
	object := make(map[string]any)
	duplicate := false
	fields := bytes.TrimSpace(raw[1 : len(raw)-1])
	for len(fields) > 0 {
		key, rest := nextValidatedValue(fields)
		value, remaining := nextValidatedValue(rest)
		fields = remaining
		var name string
		if bytes.IndexByte(key, '\\') < 0 {
			name = string(key[1 : len(key)-1])
		} else if json.Unmarshal(key, &name) != nil {
			return object, true
		}
		if _, exists := object[name]; exists {
			duplicate = true
		}
		switch {
		case parent == "result":
			object[name] = value
		case parent == "" && (name == "result" || name == "error") && value[0] == '{':
			inner, repeated := decodeObject(value, name)
			duplicate = duplicate || repeated
			object[name] = inner
		case parent == "" && name == "result":
			object[name] = value
		case parent == "" && name == "id" && !validIDUnicode(value):
			object[name] = false
		default:
			var decoded any
			if value[0] == '-' || (value[0] >= '0' && value[0] <= '9') {
				decoded = json.Number(value)
			} else if value[0] == '[' || value[0] == '{' {
				decoder := json.NewDecoder(bytes.NewReader(value))
				decoder.UseNumber()
				if decoder.Decode(&decoded) != nil {
					return object, true
				}
			} else if json.Unmarshal(value, &decoded) != nil {
				return object, true
			}
			object[name] = decoded
		}
	}
	return object, duplicate
}

func validIDUnicode(raw []byte) bool {
	pendingHigh := false
	for i := 0; i < len(raw); i++ {
		if raw[i] != '\\' || i+1 >= len(raw) || raw[i+1] != 'u' {
			if pendingHigh {
				return false
			}
			if raw[i] == '\\' {
				i++
			}
			continue
		}
		if i+6 > len(raw) {
			return false
		}
		unit, err := strconv.ParseUint(string(raw[i+2:i+6]), 16, 16)
		if err != nil || pendingHigh != (unit >= 0xdc00 && unit <= 0xdfff) {
			return false
		}
		pendingHigh = unit >= 0xd800 && unit <= 0xdbff
		i += 5
	}
	return !pendingHigh
}

func decodeJSON(body []byte) (any, bool) {
	if !utf8.Valid(body) || !json.Valid(body) {
		return nil, false
	}
	body = bytes.TrimSpace(body)
	if body[0] != '[' {
		return decodeEnvelope(body), true
	}
	var items []any
	rest := bytes.TrimSpace(body[1 : len(body)-1])
	for len(rest) > 0 {
		raw, remaining := nextValidatedValue(rest)
		items = append(items, decodeEnvelope(raw))
		rest = remaining
	}
	return items, true
}

func parseRequest(body []byte) *request {
	payload, valid := decodeJSON(body)
	if !valid {
		return nil
	}
	items, batch := payload.([]any)
	if !batch {
		items = []any{payload}
	}
	if len(items) == 0 {
		return nil
	}
	r := &request{batch: batch}
	for _, item := range items {
		object, ok := item.(map[string]any)
		if !ok {
			return nil
		}
		method, ok := object["method"].(string)
		if !ok {
			return nil
		}
		known := false
		for _, name := range contract.Methods {
			if name == method {
				known = true
				break
			}
		}
		if !known {
			method = "other"
		}
		params, _ := object["params"].([]any)
		latest := method == "eth_getBlockByNumber" && len(params) > 0 && params[0] == "latest"
		r.calls = append(r.calls, call{idKey(object["id"]), method, latest})
	}
	return r
}

func rpcError(value any) string {
	object, _ := value.(map[string]any)
	numeric, hasCode := object["code"].(json.Number)
	code, _ := numeric.Float64()
	message, _ := object["message"].(string)
	message = strings.ToLower(message)
	if code == 429 {
		return "rate_limited"
	}
	for _, pattern := range contract.RatePatterns {
		if strings.Contains(message, pattern) {
			return "rate_limited"
		}
	}
	if hasCode {
		for _, caller := range contract.CallerCodes {
			if code == caller {
				return "caller_error"
			}
		}
	}
	for _, pattern := range contract.CallerPatterns {
		if strings.Contains(message, pattern) {
			return "caller_error"
		}
	}
	return "rpc_error"
}

func responseOutcome(object map[string]any) string {
	version, present := object["jsonrpc"]
	if present && version != "2.0" {
		return "rpc_error"
	}
	if _, result := object["result"]; result {
		if _, errField := object["error"]; !errField && present {
			return "ok"
		}
		return "rpc_error"
	}
	return rpcError(object["error"])
}

func replies(r *request, payload any) map[string]map[string]any {
	indexed := map[string]map[string]any{}
	items, batch := payload.([]any)
	if batch != r.batch {
		return indexed
	}
	if !batch {
		items = []any{payload}
	}
	for _, item := range items {
		object, _ := item.(map[string]any)
		switch object["id"].(type) {
		case string, json.Number:
			key := idKey(object["id"])
			if _, exists := indexed[key]; exists {
				object = nil
			}
			indexed[key] = object
		}
	}
	if batch {
		seen := make(map[string]bool)
		for _, call := range r.calls {
			if seen[call.id] {
				delete(indexed, call.id)
			}
			seen[call.id] = true
		}
	}
	return indexed
}

func classify(r *request, status int, body []byte, failure string) []Entry {
	if r == nil {
		return []Entry{}
	}
	all := func(outcome string) []Entry {
		entries := make([]Entry, len(r.calls))
		for i, c := range r.calls {
			entries[i] = Entry{c.method, outcome}
		}
		return entries
	}
	if failure != "" {
		return all(failure)
	}
	if status == 429 {
		return all("rate_limited")
	}
	if status >= 500 || slices.Contains(contract.HTTPErrorStatuses, status) {
		return all("http_error")
	}
	entries := classifyBody(r, body, all)
	if status >= 400 {
		for i := range entries {
			if entries[i].Outcome != "caller_error" {
				entries[i].Outcome = "http_error"
			}
		}
	}
	return entries
}

func classifyBody(r *request, body []byte, all func(string) []Entry) []Entry {
	if body == nil {
		return all("unverified")
	}
	payload, valid := decodeJSON(body)
	if !valid {
		return all("rpc_error")
	}
	if object, ok := payload.(map[string]any); ok && object["id"] == nil && object["error"] != nil {
		return all(responseOutcome(object))
	}
	byID := replies(r, payload)
	entries := all("rpc_error")
	for i, c := range r.calls {
		entries[i].Outcome = responseOutcome(byID[c.id])
	}
	return entries
}

func hexHead(value any) (uint64, bool) {
	raw, ok := value.(json.RawMessage)
	var text string
	if !ok || len(raw) == 0 || raw[0] != '"' || json.Unmarshal(raw, &text) != nil || len(text) < 3 || len(text) > 18 || text[:2] != "0x" {
		return 0, false
	}
	head, err := strconv.ParseUint(text[2:], 16, 64)
	return head, err == nil
}

func headFrom(r *request, body []byte) (uint64, bool) {
	if r == nil || body == nil {
		return 0, false
	}
	ids := map[string]bool{}
	for _, c := range r.calls {
		if c.method == "eth_blockNumber" || c.latestBlock {
			ids[c.id] = c.latestBlock
		}
	}
	if len(ids) == 0 {
		return 0, false
	}
	payload, valid := decodeJSON(body)
	if !valid {
		return 0, false
	}
	var best uint64
	found := false
	for key, object := range replies(r, payload) {
		latest, matches := ids[key]
		if !matches || responseOutcome(object) != "ok" {
			continue
		}
		result := object["result"]
		if latest {
			block, _ := result.(map[string]any)
			result = block["number"]
		}
		if head, ok := hexHead(result); ok && (!found || head > best) {
			best, found = head, true
		}
	}
	return best, found
}
