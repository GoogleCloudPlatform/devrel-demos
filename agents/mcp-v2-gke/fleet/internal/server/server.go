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

// Package server assembles the fleet-ops MCP server and its HTTP handler:
// stateless Streamable HTTP with JSON responses on /mcp, /healthz, and an
// X-Served-By header with the pod name on every response.
package server

import (
	"context"
	"io"
	"log/slog"
	"net/http"

	"github.com/modelcontextprotocol/go-sdk/auth"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/authz"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/telemetry"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/tools"
)

// Modes.
const (
	ModeRead  = "read"
	ModeWrite = "write"
)

// ServedByHeader names the pod that answered a request.
const ServedByHeader = "X-Served-By"

// ToolListTTLMs is how long clients may cache tools/list: the tool set changes
// only with a deploy.
const ToolListTTLMs = 300_000

// Config describes one fleet-ops process.
type Config struct {
	Mode     string
	Pod      string
	Version  string
	Logger   *slog.Logger
	Verifier auth.TokenVerifier // write mode: admits callers (see authz.Verifier)
	Ready    func() bool        // /healthz answers 503 until it returns true; nil means ready
}

// NewMCPServer returns the MCP server with the read tools, plus the write tools
// in write mode. The read backend never registers write tools.
func NewMCPServer(cfg Config, t *tools.Tools) *mcp.Server {
	s := mcp.NewServer(&mcp.Implementation{Name: "fleet-ops", Version: cfg.Version}, &mcp.ServerOptions{
		Instructions: "Read and change the sample's inference fleet (gemma-serve, chat-api, loadgen). " +
			"Changes go through create_change_plan and apply_change_plan, which asks a human to approve.",
		Logger: cfg.Logger,
		// Lists may be cached for five minutes by anyone: they hold no per-caller data.
		SetCacheable: func(_ context.Context, req mcp.Request, c *mcp.Cacheable) {
			if _, ok := req.(*mcp.ListToolsRequest); ok {
				c.TTLMs = ToolListTTLMs
				c.CacheScope = "public"
			}
		},
		Capabilities: &mcp.ServerCapabilities{Tools: &mcp.ToolCapabilities{}},
	})
	s.AddReceivingMiddleware(telemetry.ToolSpans(cfg.Pod))
	t.RegisterRead(s)
	if cfg.Mode == ModeWrite {
		t.RegisterWrite(s)
	}
	return s
}

// Handler serves srv on /mcp and a health check on /healthz.
func Handler(cfg Config, srv *mcp.Server) http.Handler {
	var mcpH http.Handler = mcp.NewStreamableHTTPHandler(
		func(*http.Request) *mcp.Server { return srv },
		&mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true, Logger: cfg.Logger},
	)
	if cfg.Mode == ModeWrite {
		mcpH = authz.Require(mcpH, cfg.Verifier)
	}
	mcpH = otelhttp.NewHandler(mcpH, "mcp")

	mux := http.NewServeMux()
	mux.Handle("/mcp", mcpH)
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/plain; charset=utf-8")
		if cfg.Ready != nil && !cfg.Ready() {
			w.WriteHeader(http.StatusServiceUnavailable)
			_, _ = io.WriteString(w, "starting\n")
			return
		}
		_, _ = io.WriteString(w, "ok\n")
	})
	return servedBy(cfg.Pod, mux)
}

// servedBy adds the X-Served-By header to every response, so clients and the
// stateless proofs can see which replica answered.
func servedBy(pod string, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set(ServedByHeader, pod)
		next.ServeHTTP(w, r)
	})
}
