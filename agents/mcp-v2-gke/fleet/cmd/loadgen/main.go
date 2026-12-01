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

// Command loadgen has two modes.
//
// By default it keeps CONCURRENCY chat requests in flight against TARGET_URL and
// serves its metrics on METRICS_ADDR (default :9090). Every request carries a
// unique user, so none of them hits the chat API cache. Other settings:
// MAX_TOKENS (default 96), REQUEST_TIMEOUT (default 150s), ERROR_BACKOFF (default
// 500ms) and REPORT_INTERVAL (default 30s, the progress log line).
//
// With --burst-logs=N it writes exactly N structured error lines to stdout, then a
// summary line with the exact counts, and exits. The counts and the order of the
// lines depend only on N. --summary-file sends the summary line to a file instead
// of stdout; the log-burst Job writes it to /dev/termination-log, so the answer to
// the log-counting task never lands in Cloud Logging.
package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/envcfg"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/loadgen"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/obs"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/serve"
)

func main() {
	burstLogs := flag.Int("burst-logs", 0, "write exactly N structured error log lines and a summary line, then exit")
	burstID := flag.String("burst-id", "", "burst_id for --burst-logs (default: burst-<UTC time>)")
	burstRate := flag.Float64("burst-rate", 50, "lines per second for --burst-logs; 0 writes them as fast as possible")
	summaryFile := flag.String("summary-file", "", "with --burst-logs, write the summary line to this file instead of stdout")
	flag.Parse()

	if *burstLogs != 0 {
		if err := runBurst(*burstLogs, *burstID, *burstRate, *summaryFile); err != nil {
			fmt.Fprintln(os.Stderr, "loadgen:", err)
			os.Exit(1)
		}
		return
	}

	log := obs.NewLogger(os.Stdout, "loadgen")
	if err := runLoad(log); err != nil {
		log.Error("loadgen stopped", "error", err.Error())
		os.Exit(1)
	}
}

func runBurst(n int, id string, rate float64, summaryFile string) error {
	if n < 0 {
		return fmt.Errorf("--burst-logs must be more than 0, got %d", n)
	}
	if id == "" {
		id = "burst-" + time.Now().UTC().Format("20060102-150405")
	}
	summary, err := loadgen.Burst{N: n, ID: id, Rate: rate}.Write(os.Stdout)
	if err != nil {
		return err
	}
	line, err := json.Marshal(summary)
	if err != nil {
		return err
	}
	line = append(line, '\n')
	if summaryFile == "" {
		_, err = os.Stdout.Write(line)
		return err
	}
	return os.WriteFile(summaryFile, line, 0o644)
}

func runLoad(log *slog.Logger) error {
	cfg := loadgen.Config{
		TargetURL: envcfg.String("TARGET_URL", "http://chat-api.apps.svc.cluster.local/v1/chat"),
		RunID:     randomID(),
	}
	var err error
	if cfg.Concurrency, err = envcfg.Int("CONCURRENCY", 12); err != nil {
		return err
	}
	if cfg.Concurrency < 1 {
		return fmt.Errorf("CONCURRENCY must be 1 or more, got %d", cfg.Concurrency)
	}
	if cfg.MaxTokens, err = envcfg.Int("MAX_TOKENS", 96); err != nil {
		return err
	}
	if cfg.Timeout, err = envcfg.Duration("REQUEST_TIMEOUT", 150*time.Second); err != nil {
		return err
	}
	if cfg.Backoff, err = envcfg.Duration("ERROR_BACKOFF", 500*time.Millisecond); err != nil {
		return err
	}
	reportEvery, err := envcfg.Duration("REPORT_INTERVAL", 30*time.Second)
	if err != nil {
		return err
	}
	addr := envcfg.String("METRICS_ADDR", ":9090")

	reg := obs.NewRegistry()
	runner := loadgen.NewRunner(cfg, loadgen.NewMetrics(reg), log)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", serve.Healthz)
	mux.Handle("GET /metrics", obs.Handler(reg))
	srv := &http.Server{Addr: addr, Handler: mux, ReadHeaderTimeout: 10 * time.Second}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()

	srvErr := make(chan error, 1)
	go func() {
		srvErr <- serve.Run(ctx, srv, 5*time.Second)
		cancel() // if the metrics server can't start, stop the workers too
	}()

	log.Info("loadgen started", "target_url", cfg.TargetURL, "concurrency", cfg.Concurrency,
		"max_tokens", cfg.MaxTokens, "metrics_addr", addr, "run_id", cfg.RunID)
	runner.Run(ctx, reportEvery)
	if err := <-srvErr; err != nil && !errors.Is(err, context.Canceled) {
		return err
	}
	return nil
}

func randomID() string {
	b := make([]byte, 4)
	_, _ = rand.Read(b) // crypto/rand.Read doesn't fail on supported platforms
	return hex.EncodeToString(b)
}
