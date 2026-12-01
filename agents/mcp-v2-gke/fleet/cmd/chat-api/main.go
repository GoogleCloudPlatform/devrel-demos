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

// Command chat-api serves POST /v1/chat in front of the vLLM model server, with a
// response cache, GET /healthz and Prometheus metrics on GET /metrics.
//
// Settings come from the environment: ADDR (default :8080), VLLM_URL, MODEL_NAME,
// UPSTREAM_TIMEOUT (default 120s), CACHE_MAX_ITEMS (default 64, 0 means
// unbounded) and CACHE_ITEM_KB (default 256).
package main

import (
	"context"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/chat"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/envcfg"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/obs"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/serve"
)

func main() {
	log := obs.NewLogger(os.Stdout, "chat-api")
	if err := run(log); err != nil {
		log.Error("chat-api stopped", "error", err.Error())
		os.Exit(1)
	}
}

func run(log *slog.Logger) error {
	cfg, err := chat.ConfigFromEnv()
	if err != nil {
		return err
	}
	addr := envcfg.String("ADDR", ":8080")

	reg := obs.NewRegistry()
	s := chat.NewServer(cfg, reg, log)
	srv := &http.Server{
		Addr:              addr,
		Handler:           s.Handler(obs.Handler(reg)),
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       2 * time.Minute,
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	log.Info("chat-api listening", "addr", addr, "vllm_url", cfg.VLLMURL, "model", cfg.Model,
		"upstream_timeout", cfg.Timeout.String(), "cache_max_items", cfg.CacheMaxItems, "cache_item_kb", cfg.CacheItemKB)
	return serve.Run(ctx, srv, 20*time.Second)
}
