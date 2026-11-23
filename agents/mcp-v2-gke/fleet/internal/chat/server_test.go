// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package chat

import (
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"
)

// fakeVLLM is an OpenAI-compatible chat completions endpoint that echoes the prompt.
type fakeVLLM struct {
	*httptest.Server
	calls atomic.Int64
	last  atomic.Pointer[completionRequest]
}

func newFakeVLLM(t *testing.T, handler func(w http.ResponseWriter, r *http.Request, req completionRequest)) *fakeVLLM {
	t.Helper()
	f := &fakeVLLM{}
	f.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/v1/chat/completions" {
			http.Error(w, "unexpected request "+r.Method+" "+r.URL.Path, http.StatusNotFound)
			return
		}
		var req completionRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		f.calls.Add(1)
		f.last.Store(&req)
		handler(w, r, req)
	}))
	t.Cleanup(f.Close)
	return f
}

func echo(w http.ResponseWriter, _ *http.Request, req completionRequest) {
	w.Header().Set("Content-Type", "application/json")
	fmt.Fprintf(w, `{"id":"cmpl-1","object":"chat.completion","choices":[{"index":0,"message":{"role":"assistant","content":%q},"finish_reason":"stop"}]}`,
		"echo: "+req.Messages[0].Content)
}

type testAPI struct {
	srv *Server
	reg *prometheus.Registry
	url string
}

func newTestAPI(t *testing.T, upstreamURL string, mutate func(*Config)) *testAPI {
	t.Helper()
	cfg := Config{VLLMURL: upstreamURL, Model: "google/gemma-4-E2B-it", Timeout: 5 * time.Second, CacheMaxItems: 64, CacheItemKB: 1}
	if mutate != nil {
		mutate(&cfg)
	}
	reg := prometheus.NewRegistry()
	s := NewServer(cfg, reg, slog.New(slog.NewTextHandler(io.Discard, nil)))
	ts := httptest.NewServer(s.Handler(http.NotFoundHandler()))
	t.Cleanup(ts.Close)
	return &testAPI{srv: s, reg: reg, url: ts.URL}
}

func (a *testAPI) post(t *testing.T, body string) (int, map[string]any) {
	t.Helper()
	resp, err := http.Post(a.url+"/v1/chat", "application/json", strings.NewReader(body))
	if err != nil {
		t.Fatalf("POST /v1/chat: %v", err)
	}
	defer resp.Body.Close()
	var out map[string]any
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		t.Fatalf("decode response (HTTP %d): %v", resp.StatusCode, err)
	}
	return resp.StatusCode, out
}

func (a *testAPI) requests(code string) float64 {
	return testutil.ToFloat64(a.srv.requests.WithLabelValues(code))
}

func gauge(t *testing.T, reg *prometheus.Registry, name string) float64 {
	t.Helper()
	families, err := reg.Gather()
	if err != nil {
		t.Fatal(err)
	}
	for _, f := range families {
		if f.GetName() == name {
			return f.GetMetric()[0].GetGauge().GetValue()
		}
	}
	t.Fatalf("metric %s not found", name)
	return 0
}

func TestChatSuccess(t *testing.T) {
	up := newFakeVLLM(t, echo)
	api := newTestAPI(t, up.URL, nil)

	code, out := api.post(t, `{"prompt":"hello","max_tokens":16,"user":"u1"}`)
	if code != http.StatusOK {
		t.Fatalf("HTTP %d: %v", code, out)
	}
	if out["text"] != "echo: hello" || out["cached"] != false {
		t.Errorf("response = %v, want text \"echo: hello\" and cached false", out)
	}
	if _, ok := out["latency_ms"].(float64); !ok {
		t.Errorf("latency_ms missing from %v", out)
	}

	got := up.last.Load()
	if got.Model != "google/gemma-4-E2B-it" || got.MaxTokens != 16 || got.User != "u1" ||
		len(got.Messages) != 1 || got.Messages[0].Role != "user" || got.Messages[0].Content != "hello" {
		t.Errorf("upstream request = %+v", *got)
	}
	if api.requests("200") != 1 {
		t.Errorf("chat_requests_total{code=200} = %v, want 1", api.requests("200"))
	}
	if n := testutil.CollectAndCount(api.srv.latency); n != 1 {
		t.Errorf("chat_request_seconds has %d series, want 1", n)
	}
}

func TestChatDefaultsMaxTokens(t *testing.T) {
	up := newFakeVLLM(t, echo)
	api := newTestAPI(t, up.URL, nil)
	if code, out := api.post(t, `{"prompt":"hello"}`); code != http.StatusOK {
		t.Fatalf("HTTP %d: %v", code, out)
	}
	if got := up.last.Load().MaxTokens; got != DefaultMaxTokens {
		t.Errorf("upstream max_tokens = %d, want %d", got, DefaultMaxTokens)
	}
}

func TestChatUpstreamErrorIs502(t *testing.T) {
	up := newFakeVLLM(t, func(w http.ResponseWriter, _ *http.Request, _ completionRequest) {
		http.Error(w, "engine dead", http.StatusInternalServerError)
	})
	api := newTestAPI(t, up.URL, nil)

	code, out := api.post(t, `{"prompt":"hello","max_tokens":16,"user":"u1"}`)
	if code != http.StatusBadGateway {
		t.Fatalf("HTTP %d, want 502: %v", code, out)
	}
	if msg, _ := out["error"].(string); !strings.Contains(msg, "HTTP 500") {
		t.Errorf("error = %q, want it to mention HTTP 500", msg)
	}
	if api.requests("502") != 1 {
		t.Errorf("chat_requests_total{code=502} = %v, want 1", api.requests("502"))
	}
	if api.srv.Cache().Len() != 0 {
		t.Error("a failed call must not be cached")
	}
}

func TestChatUnreachableUpstreamIs502(t *testing.T) {
	up := newFakeVLLM(t, echo)
	up.Close()
	api := newTestAPI(t, up.URL, nil)
	if code, out := api.post(t, `{"prompt":"hello"}`); code != http.StatusBadGateway {
		t.Fatalf("HTTP %d, want 502: %v", code, out)
	}
}

func TestChatUpstreamTimeoutIs504(t *testing.T) {
	release := make(chan struct{})
	up := newFakeVLLM(t, func(w http.ResponseWriter, r *http.Request, req completionRequest) {
		select {
		case <-release:
		case <-r.Context().Done():
		}
	})
	defer close(release)
	api := newTestAPI(t, up.URL, func(c *Config) { c.Timeout = 100 * time.Millisecond })

	code, out := api.post(t, `{"prompt":"hello","max_tokens":16,"user":"u1"}`)
	if code != http.StatusGatewayTimeout {
		t.Fatalf("HTTP %d, want 504: %v", code, out)
	}
	if api.requests("504") != 1 {
		t.Errorf("chat_requests_total{code=504} = %v, want 1", api.requests("504"))
	}
}

func TestChatBadRequests(t *testing.T) {
	up := newFakeVLLM(t, echo)
	api := newTestAPI(t, up.URL, nil)
	for _, body := range []string{`not json`, `{"prompt":"  "}`, `{"prompt":"hi","max_tokens":999999}`} {
		if code, out := api.post(t, body); code != http.StatusBadRequest {
			t.Errorf("body %s: HTTP %d, want 400: %v", body, code, out)
		}
	}
	if up.calls.Load() != 0 {
		t.Errorf("bad requests reached the model server %d times", up.calls.Load())
	}

	resp, err := http.Get(api.url + "/v1/chat")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusMethodNotAllowed {
		t.Errorf("GET /v1/chat: HTTP %d, want 405", resp.StatusCode)
	}
}

func TestChatCacheHit(t *testing.T) {
	up := newFakeVLLM(t, echo)
	api := newTestAPI(t, up.URL, nil)
	body := `{"prompt":"hello","max_tokens":16,"user":"u1"}`

	if _, out := api.post(t, body); out["cached"] != false {
		t.Fatalf("first call: %v, want cached false", out)
	}
	code, out := api.post(t, body)
	if code != http.StatusOK || out["cached"] != true || out["text"] != "echo: hello" {
		t.Fatalf("second call: HTTP %d %v, want a cached echo", code, out)
	}
	if up.calls.Load() != 1 {
		t.Errorf("model server called %d times, want 1", up.calls.Load())
	}

	// Another user is another key, so it goes upstream.
	if _, out := api.post(t, `{"prompt":"hello","max_tokens":16,"user":"u2"}`); out["cached"] != false {
		t.Errorf("other user: %v, want cached false", out)
	}
	if api.requests("200") != 3 {
		t.Errorf("chat_requests_total{code=200} = %v, want 3", api.requests("200"))
	}
}

func TestChatBoundedCacheStaysAtMax(t *testing.T) {
	up := newFakeVLLM(t, echo)
	api := newTestAPI(t, up.URL, func(c *Config) { c.CacheMaxItems = 4; c.CacheItemKB = 8 })
	for i := range 20 {
		if code, out := api.post(t, fmt.Sprintf(`{"prompt":"hello","max_tokens":16,"user":"lg-%d"}`, i)); code != http.StatusOK {
			t.Fatalf("request %d: HTTP %d %v", i, code, out)
		}
	}
	if got := gauge(t, api.reg, "chat_cache_items"); got != 4 {
		t.Errorf("chat_cache_items = %v, want 4", got)
	}
	if got := gauge(t, api.reg, "chat_cache_bytes"); got != 4*8*1024 {
		t.Errorf("chat_cache_bytes = %v, want %d", got, 4*8*1024)
	}
}

func TestChatUnboundedCacheKeepsGrowing(t *testing.T) {
	up := newFakeVLLM(t, echo)
	api := newTestAPI(t, up.URL, func(c *Config) { c.CacheMaxItems = 0; c.CacheItemKB = 8 })
	for i := range 50 {
		if code, out := api.post(t, fmt.Sprintf(`{"prompt":"hello","max_tokens":16,"user":"lg-%d"}`, i)); code != http.StatusOK {
			t.Fatalf("request %d: HTTP %d %v", i, code, out)
		}
		if got := gauge(t, api.reg, "chat_cache_items"); got != float64(i+1) {
			t.Fatalf("after %d unique requests chat_cache_items = %v", i+1, got)
		}
	}
	if got := gauge(t, api.reg, "chat_cache_bytes"); got != 50*8*1024 {
		t.Errorf("chat_cache_bytes = %v, want %d", got, 50*8*1024)
	}
}

func TestConfigFromEnv(t *testing.T) {
	t.Setenv("VLLM_URL", "http://vllm:8000/")
	t.Setenv("CACHE_MAX_ITEMS", "0")
	t.Setenv("UPSTREAM_TIMEOUT", "30")
	cfg, err := ConfigFromEnv()
	if err != nil {
		t.Fatal(err)
	}
	if cfg.VLLMURL != "http://vllm:8000" || cfg.CacheMaxItems != 0 || cfg.CacheItemKB != 256 ||
		cfg.Timeout != 30*time.Second || cfg.Model != "google/gemma-4-E2B-it" {
		t.Errorf("cfg = %+v", cfg)
	}

	t.Setenv("CACHE_MAX_ITEMS", "-1")
	if _, err := ConfigFromEnv(); err == nil {
		t.Error("CACHE_MAX_ITEMS=-1 should be rejected")
	}
}
