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

// Command fleet-ops is the sample's MCP server for operating the inference
// fleet. It serves MCP over stateless Streamable HTTP on /mcp, so any replica
// can answer any request, and a health check on /healthz.
//
// --mode=read serves get_service_health, list_rollouts and get_pod_status.
// --mode=write adds create_change_plan and apply_change_plan, and admits only
// callers whose projected service account token passes TokenReview for
// --audience and whose identity is in --allowed-subjects.
//
// Plans and approval states are signed with the HMAC key in --hmac-key-file;
// nothing is stored between requests. POD_NAME (from the downward API) names
// the replica in X-Served-By and in tool results.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/authz"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/envcfg"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/k8s"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/obs"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/plans"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/prom"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/serve"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/server"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/telemetry"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/tools"
)

const version = "0.1.0"

// backend is where fleet-ops reads and writes: the cluster and Managed Service
// for Prometheus in production, fakes in the test build.
type backend struct {
	client   kubernetes.Interface
	promURL  string
	promHTTP *http.Client
	reviewer authz.Reviewer
	close    func()
}

// fakeBackend is set only in builds with -tags fakebackend (fake.go).
var fakeBackend func() (*backend, error)

type config struct {
	mode, addr, project, promURL, hmacKeyFile, audience, writes string
	allowed                                                     []string
	planTTL, approvalTTL                                        time.Duration
	slo                                                         map[string]float64
	fake                                                        bool
}

func main() {
	log := obs.NewLogger(os.Stdout, "fleet-ops")
	cfg, err := parseFlags(os.Args[1:])
	if err != nil {
		log.Error("bad flags", "error", err.Error())
		os.Exit(2)
	}
	if err := run(log, cfg); err != nil {
		log.Error("fleet-ops stopped", "error", err.Error())
		os.Exit(1)
	}
}

func parseFlags(args []string) (config, error) {
	fs := flag.NewFlagSet("fleet-ops", flag.ContinueOnError)
	var cfg config
	var allowed, slo string
	fs.StringVar(&cfg.mode, "mode", server.ModeRead, "read or write")
	fs.StringVar(&cfg.addr, "addr", ":8080", "listen address")
	fs.StringVar(&cfg.project, "project", envcfg.String("PROJECT_ID", ""), "Google Cloud project for PromQL queries (default $PROJECT_ID)")
	fs.StringVar(&cfg.promURL, "prom-url", "", "PromQL instant-query URL (default: Managed Service for Prometheus for --project)")
	fs.StringVar(&cfg.hmacKeyFile, "hmac-key-file", "/etc/fleet-ops/hmac/hmac-key", "write mode: file with the HMAC key that signs plans and approval states")
	fs.StringVar(&cfg.audience, "audience", "fleet-ops-write", "write mode: token audience TokenReview checks")
	fs.StringVar(&allowed, "allowed-subjects", "system:serviceaccount:agent:sre-agent,system:serviceaccount:agent:stateless-test",
		"write mode: comma-separated identities allowed to call")
	fs.StringVar(&cfg.writes, "writes", tools.WritesLive, "write mode: live, or dry-run to approve but only dry-run the final patch (debugging)")
	fs.DurationVar(&cfg.planTTL, "plan-ttl", 15*time.Minute, "how long a plan_id stays valid")
	fs.DurationVar(&cfg.approvalTTL, "approval-ttl", 10*time.Minute, "default lifetime of an approval request")
	fs.StringVar(&slo, "slo-p95-ms", "gemma-serve=5000,chat-api=5000,loadgen=5000", "p95 objective per service, in milliseconds")
	if fakeBackend != nil {
		fs.BoolVar(&cfg.fake, "fake-backend", false, "use the fake fleet and a static test token (test build only)")
	}
	if err := fs.Parse(args); err != nil {
		return config{}, err
	}
	if cfg.mode != server.ModeRead && cfg.mode != server.ModeWrite {
		return config{}, fmt.Errorf("--mode must be read or write, got %q", cfg.mode)
	}
	if cfg.writes != tools.WritesLive && cfg.writes != tools.WritesDryRun {
		return config{}, fmt.Errorf("--writes must be live or dry-run, got %q", cfg.writes)
	}
	for _, s := range strings.Split(allowed, ",") {
		if s = strings.TrimSpace(s); s != "" {
			cfg.allowed = append(cfg.allowed, s)
		}
	}
	var err error
	if cfg.slo, err = parseSLO(slo); err != nil {
		return config{}, err
	}
	if cfg.promURL == "" && cfg.project == "" && !cfg.fake {
		return config{}, errors.New("set --project or PROJECT_ID (or --prom-url)")
	}
	return cfg, nil
}

func parseSLO(s string) (map[string]float64, error) {
	out := tools.DefaultSLOP95Ms()
	for _, kv := range strings.Split(s, ",") {
		if kv = strings.TrimSpace(kv); kv == "" {
			continue
		}
		name, val, ok := strings.Cut(kv, "=")
		ms, err := strconv.ParseFloat(val, 64)
		if _, known := k8s.Services[name]; !ok || err != nil || !known || ms <= 0 {
			return nil, fmt.Errorf("--slo-p95-ms: %q is not service=milliseconds for a known service", kv)
		}
		out[name] = ms
	}
	return out, nil
}

func run(log *slog.Logger, cfg config) error {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	pod := envcfg.String("POD_NAME", "")
	if pod == "" {
		pod, _ = os.Hostname()
	}
	shutdownTracing, err := telemetry.Setup(ctx, "fleet-ops", version, pod)
	if err != nil {
		return fmt.Errorf("tracing: %w", err)
	}
	defer func() { _ = shutdownTracing(context.Background()) }()

	be, err := newBackend(ctx, cfg)
	if err != nil {
		return err
	}
	defer be.close()

	cluster := k8s.New(be.client, k8s.Namespaces())
	if err := cluster.Start(ctx, 60*time.Second); err != nil {
		return err
	}
	deps := tools.Deps{
		Cluster:     cluster,
		Prom:        prom.New(be.promURL, be.promHTTP, 10*time.Second),
		Pod:         pod,
		Log:         log,
		Writes:      cfg.writes,
		PlanTTL:     cfg.planTTL,
		ApprovalTTL: cfg.approvalTTL,
		SLOP95Ms:    cfg.slo,
	}
	scfg := server.Config{Mode: cfg.mode, Pod: pod, Version: version, Logger: log, Ready: cluster.Synced}
	if cfg.mode == server.ModeWrite {
		if deps.Signer, err = plans.LoadSigner(cfg.hmacKeyFile); err != nil {
			return err
		}
		scfg.Verifier = authz.Verifier(be.reviewer, cfg.audience, cfg.allowed, log)
	}
	srv := server.NewMCPServer(scfg, tools.New(deps))
	httpSrv := &http.Server{
		Addr:              cfg.addr,
		Handler:           server.Handler(scfg, srv),
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       2 * time.Minute,
	}
	log.Info("fleet-ops listening", "addr", cfg.addr, "mode", cfg.mode, "pod", pod, "writes", cfg.writes,
		"tracing", telemetry.Enabled(), "fake_backend", cfg.fake)
	return serve.Run(ctx, httpSrv, 20*time.Second)
}

func newBackend(ctx context.Context, cfg config) (*backend, error) {
	if cfg.fake {
		return fakeBackend()
	}
	rc, err := rest.InClusterConfig()
	if err != nil {
		return nil, fmt.Errorf("kubernetes config: %w", err)
	}
	client, err := kubernetes.NewForConfig(rc)
	if err != nil {
		return nil, err
	}
	hc, err := prom.NewGoogleHTTPClient(ctx)
	if err != nil {
		return nil, err
	}
	url := cfg.promURL
	if url == "" {
		url = prom.QueryURL(cfg.project)
	}
	return &backend{
		client:   client,
		promURL:  url,
		promHTTP: hc,
		reviewer: authz.TokenReviewer{Client: client},
		close:    func() {},
	}, nil
}
