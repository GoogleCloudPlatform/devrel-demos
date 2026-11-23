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

// Package loadgen sends a constant number of concurrent chat requests to the chat
// API, and writes the fixed log bursts that the log-counting benchmark tasks use.
package loadgen

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/obs"
	"github.com/prometheus/client_golang/prometheus"
)

// Codes recorded in loadgen_requests_total besides HTTP status codes.
const (
	// CodeConnError is a request that got no HTTP response: connection refused or
	// reset, for example while a chat-api pod restarts.
	CodeConnError = "conn_error"
	// CodeTimeout is a request that got no response within Config.Timeout.
	CodeTimeout = "timeout"
)

// Config holds the load generator settings.
type Config struct {
	TargetURL   string        // the chat API endpoint, POST /v1/chat
	Concurrency int           // requests in flight at all times
	MaxTokens   int           // max_tokens in every request
	Timeout     time.Duration // limit for one request
	Backoff     time.Duration // pause after a failed request, so an outage doesn't turn into a busy loop
	RunID       string        // part of every user id, so ids stay unique across restarts
	MaxRequests int64         // stop after this many requests; 0 means run until the context ends
}

// Metrics are the load generator's Prometheus metrics.
type Metrics struct {
	Requests *prometheus.CounterVec
	Latency  prometheus.Histogram
	Inflight prometheus.Gauge
}

// NewMetrics creates the metrics and registers them in reg.
func NewMetrics(reg prometheus.Registerer) *Metrics {
	m := &Metrics{
		Requests: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "loadgen_requests_total",
			Help: "Requests sent, by HTTP status code, or conn_error and timeout when no response came back.",
		}, []string{"code"}),
		Latency: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name:    "loadgen_request_seconds",
			Help:    "Time from sending a request to reading the whole response, for requests that got an HTTP response.",
			Buckets: obs.LatencyBuckets,
		}),
		Inflight: prometheus.NewGauge(prometheus.GaugeOpts{
			Name: "loadgen_inflight",
			Help: "Requests in flight.",
		}),
	}
	for _, code := range []string{"200", CodeConnError} {
		m.Requests.WithLabelValues(code)
	}
	reg.MustRegister(m.Requests, m.Latency, m.Inflight)
	return m
}

// Runner sends requests from Config.Concurrency workers.
type Runner struct {
	cfg    Config
	client *http.Client
	m      *Metrics
	log    *slog.Logger
	seq    atomic.Int64

	mu       sync.Mutex
	interval tally // since the last progress line
}

type tally struct {
	byCode    map[string]int64
	responses int64
	latency   time.Duration
	lastError string
}

// NewRunner returns a Runner. log may be nil when no progress lines are wanted.
func NewRunner(cfg Config, m *Metrics, log *slog.Logger) *Runner {
	t := http.DefaultTransport.(*http.Transport).Clone()
	t.MaxIdleConnsPerHost = max(cfg.Concurrency, 2)
	return &Runner{
		cfg:      cfg,
		client:   &http.Client{Transport: t, Timeout: cfg.Timeout},
		m:        m,
		log:      log,
		interval: tally{byCode: map[string]int64{}},
	}
}

// Run starts the workers and returns when ctx ends or, with Config.MaxRequests
// set, when that many requests are done. With reportEvery above zero it logs a
// progress line at that interval.
func (r *Runner) Run(ctx context.Context, reportEvery time.Duration) {
	if r.log != nil && reportEvery > 0 {
		reportCtx, stopReports := context.WithCancel(ctx)
		defer stopReports()
		go r.report(reportCtx, reportEvery)
	}
	var wg sync.WaitGroup
	for range r.cfg.Concurrency {
		wg.Go(func() { r.worker(ctx) })
	}
	wg.Wait()
}

func (r *Runner) worker(ctx context.Context) {
	for ctx.Err() == nil {
		n := r.seq.Add(1)
		if r.cfg.MaxRequests > 0 && n > r.cfg.MaxRequests {
			return
		}
		code, ok := r.once(ctx, n)
		if ok && code != "200" && r.cfg.Backoff > 0 {
			select {
			case <-ctx.Done():
			case <-time.After(r.cfg.Backoff):
			}
		}
	}
}

type chatRequest struct {
	Prompt    string `json:"prompt"`
	MaxTokens int    `json:"max_tokens"`
	User      string `json:"user"`
}

// once sends request number n and records it. It returns false when the request
// was cut short because ctx ended, which isn't counted.
func (r *Runner) once(ctx context.Context, n int64) (string, bool) {
	body, err := json.Marshal(chatRequest{
		Prompt:    Prompts[int((n-1)%int64(len(Prompts)))],
		MaxTokens: r.cfg.MaxTokens,
		// A unique user per request: every request misses the chat API cache.
		User: fmt.Sprintf("lg-%s-%d", r.cfg.RunID, n),
	})
	if err != nil {
		panic(err) // a fixed struct of strings and ints always marshals
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, r.cfg.TargetURL, bytes.NewReader(body))
	if err != nil {
		r.record(CodeConnError, 0, err)
		return CodeConnError, true
	}
	req.Header.Set("Content-Type", "application/json")

	r.m.Inflight.Inc()
	defer r.m.Inflight.Dec()
	start := time.Now()
	resp, err := r.client.Do(req)
	if err == nil {
		_, err = io.Copy(io.Discard, resp.Body)
		resp.Body.Close()
	}
	if ctx.Err() != nil {
		return "", false
	}
	if err != nil {
		code := CodeConnError
		var urlErr *url.Error
		if errors.As(err, &urlErr) && urlErr.Timeout() {
			code = CodeTimeout
		}
		r.record(code, 0, err)
		return code, true
	}
	code := strconv.Itoa(resp.StatusCode)
	r.record(code, time.Since(start), nil)
	return code, true
}

// record counts one finished request. took is zero when there was no response.
func (r *Runner) record(code string, took time.Duration, err error) {
	r.m.Requests.WithLabelValues(code).Inc()
	if took > 0 {
		r.m.Latency.Observe(took.Seconds())
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.interval.byCode[code]++
	if took > 0 {
		r.interval.responses++
		r.interval.latency += took
	}
	if err != nil {
		r.interval.lastError = err.Error()
	} else if code != "200" {
		r.interval.lastError = "HTTP " + code
	}
}

// report logs one line per interval: requests by code, the request rate, the mean
// latency of the requests that got a response, and the last error seen.
func (r *Runner) report(ctx context.Context, every time.Duration) {
	ticker := time.NewTicker(every)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
		r.mu.Lock()
		t := r.interval
		r.interval = tally{byCode: map[string]int64{}}
		r.mu.Unlock()

		var total int64
		for _, c := range t.byCode {
			total += c
		}
		var meanMS int64
		if t.responses > 0 {
			meanMS = (t.latency / time.Duration(t.responses)).Milliseconds()
		}
		attrs := []any{
			"requests", total,
			"rps", float64(total) / every.Seconds(),
			"by_code", t.byCode,
			"mean_latency_ms", meanMS,
		}
		if t.lastError != "" {
			attrs = append(attrs, "last_error", t.lastError)
		}
		r.log.Info("loadgen progress", attrs...)
	}
}
