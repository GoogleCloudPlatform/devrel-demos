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

// Package chat is the chat API: a small HTTP service in front of the vLLM model
// server, with a response cache and Prometheus metrics.
package chat

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/envcfg"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/obs"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/serve"
	"github.com/prometheus/client_golang/prometheus"
)

const (
	// DefaultMaxTokens applies when a request leaves max_tokens out.
	DefaultMaxTokens = 96
	// MaxMaxTokens is the largest max_tokens a request may ask for.
	MaxMaxTokens = 2048
	// StatusClientClosed is recorded when the caller hangs up before the answer
	// is ready (the code nginx uses). Nothing is written back in that case.
	StatusClientClosed = 499

	maxRequestBytes = 64 << 10
)

// Config holds the chat API settings.
type Config struct {
	VLLMURL       string        // base URL of the OpenAI-compatible model server
	Model         string        // model name sent upstream
	Timeout       time.Duration // limit for one upstream call
	CacheMaxItems int           // 0 means unbounded: the fault in state C
	CacheItemKB   int           // size every cached response is padded to
}

// ConfigFromEnv reads VLLM_URL, MODEL_NAME, UPSTREAM_TIMEOUT, CACHE_MAX_ITEMS and
// CACHE_ITEM_KB.
func ConfigFromEnv() (Config, error) {
	cfg := Config{
		VLLMURL: strings.TrimRight(envcfg.String("VLLM_URL", "http://gemma-serve.inference.svc.cluster.local:8000"), "/"),
		Model:   envcfg.String("MODEL_NAME", "google/gemma-4-E2B-it"),
	}
	var err error
	if cfg.Timeout, err = envcfg.Duration("UPSTREAM_TIMEOUT", 120*time.Second); err != nil {
		return Config{}, err
	}
	if cfg.Timeout <= 0 {
		return Config{}, fmt.Errorf("UPSTREAM_TIMEOUT must be more than 0, got %s", cfg.Timeout)
	}
	if cfg.CacheMaxItems, err = envcfg.NonNegativeInt("CACHE_MAX_ITEMS", 64); err != nil {
		return Config{}, err
	}
	if cfg.CacheItemKB, err = envcfg.NonNegativeInt("CACHE_ITEM_KB", 256); err != nil {
		return Config{}, err
	}
	return cfg, nil
}

// Request is the body of POST /v1/chat.
type Request struct {
	Prompt    string `json:"prompt"`
	MaxTokens int    `json:"max_tokens"`
	User      string `json:"user"`
}

// Response is the answer to POST /v1/chat.
type Response struct {
	Text      string `json:"text"`
	LatencyMS int64  `json:"latency_ms"`
	Cached    bool   `json:"cached"`
}

// Server handles the chat API routes.
type Server struct {
	cfg      Config
	upstream *upstream
	cache    *Cache
	log      *slog.Logger
	requests *prometheus.CounterVec
	latency  prometheus.Histogram
}

// NewServer returns a Server and registers its metrics in reg.
func NewServer(cfg Config, reg prometheus.Registerer, log *slog.Logger) *Server {
	s := &Server{
		cfg:      cfg,
		upstream: newUpstream(cfg.VLLMURL, cfg.Model),
		cache:    NewCache(cfg.CacheMaxItems, cfg.CacheItemKB),
		log:      log,
		requests: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "chat_requests_total",
			Help: "Chat requests by HTTP status code.",
		}, []string{"code"}),
		latency: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name:    "chat_request_seconds",
			Help:    "Time to answer a chat request, cache hits included.",
			Buckets: obs.LatencyBuckets,
		}),
	}
	// Start the usual codes at zero so rate() queries have a series from the start.
	for _, code := range []int{http.StatusOK, http.StatusBadRequest, http.StatusBadGateway, http.StatusGatewayTimeout} {
		s.requests.WithLabelValues(strconv.Itoa(code))
	}
	reg.MustRegister(
		s.requests,
		s.latency,
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{
			Name: "chat_cache_items",
			Help: "Responses in the cache.",
		}, func() float64 { return float64(s.cache.Len()) }),
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{
			Name: "chat_cache_bytes",
			Help: "Bytes held by the cache, padding included.",
		}, func() float64 { return float64(s.cache.Bytes()) }),
	)
	return s
}

// Cache returns the response cache, for tests and diagnostics.
func (s *Server) Cache() *Cache { return s.cache }

// Handler returns the routes: POST /v1/chat, GET /healthz and GET /metrics.
func (s *Server) Handler(metrics http.Handler) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/chat", s.chat)
	mux.HandleFunc("GET /healthz", serve.Healthz)
	mux.Handle("GET /metrics", metrics)
	return mux
}

func (s *Server) chat(w http.ResponseWriter, r *http.Request) {
	start := time.Now()
	code := s.answer(w, r, start)
	s.requests.WithLabelValues(strconv.Itoa(code)).Inc()
	s.latency.Observe(time.Since(start).Seconds())
}

// answer handles one chat request and returns the HTTP status code it used.
func (s *Server) answer(w http.ResponseWriter, r *http.Request, start time.Time) int {
	var req Request
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, maxRequestBytes))
	if err := dec.Decode(&req); err != nil {
		return writeError(w, http.StatusBadRequest, "body must be JSON: {\"prompt\": str, \"max_tokens\": int, \"user\": str}")
	}
	if strings.TrimSpace(req.Prompt) == "" {
		return writeError(w, http.StatusBadRequest, "prompt is required")
	}
	if req.MaxTokens <= 0 {
		req.MaxTokens = DefaultMaxTokens
	}
	if req.MaxTokens > MaxMaxTokens {
		return writeError(w, http.StatusBadRequest, fmt.Sprintf("max_tokens must be %d or less", MaxMaxTokens))
	}

	key := NewKey(req.Prompt, req.MaxTokens, req.User)
	if text, ok := s.cache.Get(key); ok {
		return writeJSON(w, http.StatusOK, Response{Text: text, LatencyMS: time.Since(start).Milliseconds(), Cached: true})
	}

	ctx, cancel := context.WithTimeout(r.Context(), s.cfg.Timeout)
	defer cancel()
	text, err := s.upstream.complete(ctx, req)
	if err != nil {
		code := errorCode(r.Context(), err)
		if code == StatusClientClosed {
			return code
		}
		s.log.Warn("model server call failed", "code", code, "error", err.Error())
		if code == http.StatusGatewayTimeout {
			return writeError(w, code, fmt.Sprintf("model server did not answer within %s", s.cfg.Timeout))
		}
		return writeError(w, code, "model server error: "+err.Error())
	}

	s.cache.Put(key, text)
	return writeJSON(w, http.StatusOK, Response{Text: text, LatencyMS: time.Since(start).Milliseconds()})
}

// errorCode maps an upstream failure to a status code: 504 for a timeout, 499
// when the caller went away first, and 502 for everything else.
func errorCode(callerCtx context.Context, err error) int {
	if callerCtx.Err() != nil {
		return StatusClientClosed
	}
	var netErr net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &netErr) && netErr.Timeout()) {
		return http.StatusGatewayTimeout
	}
	return http.StatusBadGateway
}

func writeJSON(w http.ResponseWriter, code int, v any) int {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
	return code
}

func writeError(w http.ResponseWriter, code int, msg string) int {
	return writeJSON(w, code, map[string]string{"error": msg})
}
