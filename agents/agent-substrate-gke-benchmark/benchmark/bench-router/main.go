// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     https://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package main

import (
	"encoding/json"
	"fmt"
	"log"
	"math"
	"math/rand/v2"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
)

type Config struct {
	ListenAddr       string
	LatencyMedianMS  float64
	LatencySigma     float64
	LatencyMinMS     float64
	LatencyMaxMS     float64
	WorkspaceBytesKB int    // Size of synthetic file written via write_workspace_file tool call
	K8sProxyNS       string // Optional: enables /actors/<session>/<rest> proxy to agent-<session>.<ns>.svc.cluster.local:8080
}

var validSessionName = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,50}$`)

type Stats struct {
	TotalRequests  atomic.Int64
	ToolCalls      atomic.Int64
	TextResponses  atomic.Int64
	TotalLatencyMS atomic.Int64
}

type generateRequest struct {
	Contents []struct {
		Role  string `json:"role"`
		Parts []struct {
			Text             string          `json:"text,omitempty"`
			FunctionCall     json.RawMessage `json:"functionCall,omitempty"`
			FunctionResponse json.RawMessage `json:"functionResponse,omitempty"`
		} `json:"parts"`
	} `json:"contents"`
	Tools []struct {
		FunctionDeclarations []struct {
			Name string `json:"name"`
		} `json:"functionDeclarations"`
	} `json:"tools"`
}

type MockServer struct {
	cfg   Config
	stats Stats
}

func (s *MockServer) sampleLatency() time.Duration {
	if s.cfg.LatencyMedianMS <= 0 {
		return 0
	}
	ms := s.cfg.LatencyMedianMS
	if s.cfg.LatencySigma > 0 {
		// Log-normal around LatencyMedianMS
		z := rand.NormFloat64()
		ms = s.cfg.LatencyMedianMS * math.Exp(s.cfg.LatencySigma*z)
	}
	if s.cfg.LatencyMinMS > 0 && ms < s.cfg.LatencyMinMS {
		ms = s.cfg.LatencyMinMS
	}
	if s.cfg.LatencyMaxMS > 0 && ms > s.cfg.LatencyMaxMS {
		ms = s.cfg.LatencyMaxMS
	}
	return time.Duration(ms * float64(time.Millisecond))
}

func hasTool(req *generateRequest, name string) bool {
	for _, t := range req.Tools {
		for _, fd := range t.FunctionDeclarations {
			if fd.Name == name {
				return true
			}
		}
	}
	return false
}

func lastTurnHasFunctionResponse(req *generateRequest) bool {
	if len(req.Contents) == 0 {
		return false
	}
	last := req.Contents[len(req.Contents)-1]
	for _, p := range last.Parts {
		if len(p.FunctionResponse) > 0 {
			return true
		}
	}
	return false
}

func extractLastUserText(req *generateRequest) string {
	for i := len(req.Contents) - 1; i >= 0; i-- {
		for _, p := range req.Contents[i].Parts {
			if strings.TrimSpace(p.Text) != "" {
				return strings.TrimSpace(p.Text)
			}
		}
	}
	return ""
}

func (s *MockServer) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"status":"ok"}`))
	})
	mux.HandleFunc("/metrics", func(w http.ResponseWriter, _ *http.Request) {
		total := s.stats.TotalRequests.Load()
		avg := 0.0
		if total > 0 {
			avg = float64(s.stats.TotalLatencyMS.Load()) / float64(total)
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"total_requests": total,
			"tool_calls":     s.stats.ToolCalls.Load(),
			"text_responses": s.stats.TextResponses.Load(),
			"avg_latency_ms": math.Round(avg*100) / 100,
			"median_cfg_ms":  s.cfg.LatencyMedianMS,
		})
	})

	// Optional stateless K8s bench proxy: mirrors agent-gateway's /actors/<session>/<path>
	// route so the load driver uses one single port-forward across all 3 arms.
	if s.cfg.K8sProxyNS != "" {
		transport := &http.Transport{
			MaxIdleConns:        512,
			MaxIdleConnsPerHost: 16,
			IdleConnTimeout:     30 * time.Second,
		}
		mux.HandleFunc("/actors/", func(w http.ResponseWriter, r *http.Request) {
			trimmed := strings.TrimPrefix(r.URL.Path, "/actors/")
			parts := strings.SplitN(trimmed, "/", 2)
			if len(parts) == 0 || !validSessionName.MatchString(parts[0]) {
				http.Error(w, "invalid session name", http.StatusBadRequest)
				return
			}
			subPath := "/"
			if len(parts) == 2 {
				subPath = "/" + parts[1]
			}
			targetHost := fmt.Sprintf("agent-%s.%s.svc.cluster.local:8080", parts[0], s.cfg.K8sProxyNS)
			targetURL := &url.URL{Scheme: "http", Host: targetHost}
			proxy := &httputil.ReverseProxy{
				Transport: transport,
				Rewrite: func(pr *httputil.ProxyRequest) {
					pr.SetURL(targetURL)
					pr.Out.URL.Path = subPath
					pr.Out.URL.RawQuery = r.URL.RawQuery
				},
			}
			proxy.ServeHTTP(w, r)
		})
	}

	// Matches /v1beta1/projects/.../models/<model>:generateContent and /v1/...
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || !strings.HasSuffix(r.URL.Path, ":generateContent") {
			http.Error(w, "only POST *:generateContent is supported", http.StatusNotFound)
			return
		}
		var req generateRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, "invalid generateContent JSON: "+err.Error(), http.StatusBadRequest)
			return
		}

		delay := s.sampleLatency()
		if delay > 0 {
			select {
			case <-time.After(delay):
			case <-r.Context().Done():
				return
			}
		}

		reqNum := s.stats.TotalRequests.Add(1)
		s.stats.TotalLatencyMS.Add(delay.Milliseconds())

		userText := extractLastUserText(&req)
		turnCount := len(req.Contents)

		var parts []map[string]any
		if !lastTurnHasFunctionResponse(&req) && hasTool(&req, "write_workspace_file") {
			// Emit a realistic Gemini functionCall so ADK executes a real tool inside the sandbox/Pod.
			s.stats.ToolCalls.Add(1)
			payloadSize := s.cfg.WorkspaceBytesKB * 1024
			if payloadSize <= 0 {
				payloadSize = 4096
			}
			line := fmt.Sprintf("turn=%d req=%d msg=%q\n", turnCount, reqNum, userText)
			body := line
			if len(body) < payloadSize {
				body += strings.Repeat("x", payloadSize-len(body))
			}
			parts = []map[string]any{
				{
					"functionCall": map[string]any{
						"name": "write_workspace_file",
						"args": map[string]any{
							"path":    fmt.Sprintf("turn_%d.txt", (turnCount%8)+1),
							"content": body,
						},
					},
				},
			}
		} else {
			s.stats.TextResponses.Add(1)
			parts = []map[string]any{
				{
					"text": fmt.Sprintf("Done (turn=%d): verified workspace state for %q.", turnCount, userText),
				},
			}
		}

		resp := map[string]any{
			"candidates": []map[string]any{
				{
					"content": map[string]any{
						"role":  "model",
						"parts": parts,
					},
					"finishReason": "STOP",
					"index":        0,
				},
			},
			"usageMetadata": map[string]any{
				"promptTokenCount":     256,
				"candidatesTokenCount": 64,
				"totalTokenCount":      320,
			},
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(resp)
	})
	return mux
}

func envFloat(key string, fallback float64) float64 {
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback
	}
	v, err := strconv.ParseFloat(raw, 64)
	if err != nil {
		return fallback
	}
	return v
}

func envInt(key string, fallback int) int {
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback
	}
	v, err := strconv.Atoi(raw)
	if err != nil {
		return fallback
	}
	return v
}

func main() {
	addr := strings.TrimSpace(os.Getenv("LISTEN_ADDR"))
	if addr == "" {
		addr = ":8080"
	}
	cfg := Config{
		ListenAddr:       addr,
		LatencyMedianMS:  envFloat("MOCK_LATENCY_MEDIAN_MS", 450),
		LatencySigma:     envFloat("MOCK_LATENCY_SIGMA", 0.35),
		LatencyMinMS:     envFloat("MOCK_LATENCY_MIN_MS", 150),
		LatencyMaxMS:     envFloat("MOCK_LATENCY_MAX_MS", 1800),
		WorkspaceBytesKB: envInt("MOCK_WORKSPACE_BYTES_KB", 32),
		K8sProxyNS:       strings.TrimSpace(os.Getenv("K8S_PROXY_ALLOWED_NS")),
	}
	srv := &MockServer{cfg: cfg}
	log.Printf("bench-router listening on %s (median=%.0fms sigma=%.2f min=%.0fms max=%.0fms workspaceKB=%d k8sProxyNS=%q)",
		cfg.ListenAddr, cfg.LatencyMedianMS, cfg.LatencySigma, cfg.LatencyMinMS, cfg.LatencyMaxMS, cfg.WorkspaceBytesKB, cfg.K8sProxyNS)
	if err := http.ListenAndServe(cfg.ListenAddr, srv.Handler()); err != nil {
		log.Fatalf("bench-router exited: %v", err)
	}
}
