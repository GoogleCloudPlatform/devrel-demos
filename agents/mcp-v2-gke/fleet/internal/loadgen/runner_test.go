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

package loadgen

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"
)

func TestRunnerCountsCodes(t *testing.T) {
	var (
		n     atomic.Int64
		mu    sync.Mutex
		users = map[string]bool{}
		bad   []chatRequest
	)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req chatRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil || r.URL.Path != "/v1/chat" {
			http.Error(w, "bad request", http.StatusBadRequest)
			return
		}
		mu.Lock()
		if users[req.User] || req.MaxTokens != 96 || req.Prompt == "" {
			bad = append(bad, req)
		}
		users[req.User] = true
		mu.Unlock()
		if n.Add(1)%4 == 0 { // every fourth request fails
			http.Error(w, `{"error":"model server error"}`, http.StatusBadGateway)
			return
		}
		w.Write([]byte(`{"text":"ok","latency_ms":1,"cached":false}`))
	}))
	defer srv.Close()

	m := NewMetrics(prometheus.NewRegistry())
	r := NewRunner(Config{
		TargetURL:   srv.URL + "/v1/chat",
		Concurrency: 4,
		MaxTokens:   96,
		Timeout:     5 * time.Second,
		RunID:       "test",
		MaxRequests: 40,
	}, m, nil)
	r.Run(context.Background(), 0)

	if got := testutil.ToFloat64(m.Requests.WithLabelValues("200")); got != 30 {
		t.Errorf("loadgen_requests_total{code=200} = %v, want 30", got)
	}
	if got := testutil.ToFloat64(m.Requests.WithLabelValues("502")); got != 10 {
		t.Errorf("loadgen_requests_total{code=502} = %v, want 10", got)
	}
	if got := testutil.ToFloat64(m.Requests.WithLabelValues(CodeConnError)); got != 0 {
		t.Errorf("loadgen_requests_total{code=conn_error} = %v, want 0", got)
	}
	if got := testutil.ToFloat64(m.Inflight); got != 0 {
		t.Errorf("loadgen_inflight = %v after Run, want 0", got)
	}
	if got := testutil.CollectAndCount(m.Latency); got != 1 {
		t.Errorf("loadgen_request_seconds has %d series, want 1", got)
	}
	if len(users) != 40 || len(bad) > 0 {
		t.Errorf("%d unique users for 40 requests; bad requests: %+v", len(users), bad)
	}
}

func TestRunnerCountsConnectionErrors(t *testing.T) {
	srv := httptest.NewServer(http.NotFoundHandler())
	url := srv.URL + "/v1/chat"
	srv.Close() // nothing listens there now

	m := NewMetrics(prometheus.NewRegistry())
	NewRunner(Config{TargetURL: url, Concurrency: 2, MaxTokens: 96, Timeout: time.Second, MaxRequests: 6}, m, nil).
		Run(context.Background(), 0)

	if got := testutil.ToFloat64(m.Requests.WithLabelValues(CodeConnError)); got != 6 {
		t.Errorf("loadgen_requests_total{code=conn_error} = %v, want 6", got)
	}
	if got := testutil.ToFloat64(m.Requests.WithLabelValues("200")); got != 0 {
		t.Errorf("loadgen_requests_total{code=200} = %v, want 0", got)
	}
}

func TestRunnerCountsTimeouts(t *testing.T) {
	release := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case <-release:
		case <-r.Context().Done():
		}
	}))
	defer srv.Close()
	defer close(release)

	m := NewMetrics(prometheus.NewRegistry())
	NewRunner(Config{TargetURL: srv.URL, Concurrency: 1, MaxTokens: 96, Timeout: 50 * time.Millisecond, MaxRequests: 2}, m, nil).
		Run(context.Background(), 0)

	if got := testutil.ToFloat64(m.Requests.WithLabelValues(CodeTimeout)); got != 2 {
		t.Errorf("loadgen_requests_total{code=timeout} = %v, want 2", got)
	}
}

func TestRunnerStopsWithContext(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{}`))
	}))
	defer srv.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	m := NewMetrics(prometheus.NewRegistry())
	done := make(chan struct{})
	go func() {
		NewRunner(Config{TargetURL: srv.URL, Concurrency: 3, MaxTokens: 96, Timeout: time.Second}, m, nil).Run(ctx, 0)
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not return after its context ended")
	}
	if got := testutil.ToFloat64(m.Requests.WithLabelValues("200")); got == 0 {
		t.Error("no requests were counted")
	}
}
