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

package proofs_test

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"k8s.io/client-go/kubernetes/fake"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/authz"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/fakes"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/k8s"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/plans"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/prom"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/proofs"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/server"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/tools"
)

// gateway stands in for the Gateway and its HTTPRoute: requests whose Mcp-Name
// is a write tool go to the write replicas, everything else to the read
// replicas, round robin. "Deleting" a pod takes it out of rotation.
type gateway struct {
	mu          sync.Mutex
	read, write pool
}

type pool struct {
	names []string
	urls  map[string]*url.URL
	next  int
}

func (g *gateway) add(write bool, name, rawURL string) {
	u, _ := url.Parse(rawURL)
	g.mu.Lock()
	defer g.mu.Unlock()
	p := &g.read
	if write {
		p = &g.write
	}
	if p.urls == nil {
		p.urls = map[string]*url.URL{}
	}
	p.names = append(p.names, name)
	p.urls[name] = u
}

func (g *gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	g.mu.Lock()
	p := &g.read
	if n := r.Header.Get("Mcp-Name"); n == "create_change_plan" || n == "apply_change_plan" {
		p = &g.write
	}
	if len(p.names) == 0 {
		g.mu.Unlock()
		http.Error(w, "no healthy upstream", http.StatusServiceUnavailable)
		return
	}
	name := p.names[p.next%len(p.names)]
	p.next++
	u := p.urls[name]
	g.mu.Unlock()
	httputil.NewSingleHostReverseProxy(u).ServeHTTP(w, r)
}

func (g *gateway) Delete(_ context.Context, name string) error {
	g.mu.Lock()
	defer g.mu.Unlock()
	for _, p := range []*pool{&g.read, &g.write} {
		p.names = slices.DeleteFunc(p.names, func(n string) bool { return n == name })
	}
	return nil
}

func (g *gateway) Gone(_ context.Context, name string) (bool, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	return !slices.Contains(g.read.names, name) && !slices.Contains(g.write.names, name), nil
}

func (g *gateway) HPA(context.Context) (int32, int32, error) { return 2, 2, nil }

func (g *gateway) ReadyPods(context.Context) (map[string]time.Time, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	out := map[string]time.Time{}
	for _, n := range g.read.names {
		out[n] = time.Time{} // ready long ago
	}
	return out, nil
}

func replica(t *testing.T, mode, pod string, cs *fake.Clientset) string {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	cluster := k8s.New(cs, k8s.Namespaces())
	if err := cluster.Start(ctx, 10*time.Second); err != nil {
		t.Fatal(err)
	}
	promSrv := httptest.NewServer(fakes.PromHandler())
	t.Cleanup(promSrv.Close)
	log := slog.New(slog.DiscardHandler)
	deps := tools.Deps{Cluster: cluster, Prom: prom.New(promSrv.URL+"/api/v1/query", promSrv.Client(), time.Second), Pod: pod, Log: log}
	cfg := server.Config{Mode: mode, Pod: pod, Version: "test", Logger: log}
	if mode == server.ModeWrite {
		signer, err := plans.NewSigner([]byte("0123456789abcdef0123456789abcdef"))
		if err != nil {
			t.Fatal(err)
		}
		deps.Signer = signer
		cfg.Verifier = authz.Verifier(authz.StaticReviewer{fakes.TestToken: fakes.AgentUser, "api-token": "other"},
			"fleet-ops-write", []string{fakes.AgentUser}, log)
	}
	srv := httptest.NewServer(server.Handler(cfg, server.NewMCPServer(cfg, tools.New(deps))))
	t.Cleanup(srv.Close)
	return srv.URL
}

func TestS1(t *testing.T) {
	cs := fakes.NewClientset()
	gw := &gateway{}
	gw.add(false, "fleet-ops-read-a", replica(t, server.ModeRead, "fleet-ops-read-a", cs))
	gw.add(true, "fleet-ops-write-a", replica(t, server.ModeWrite, "fleet-ops-write-a", cs))
	gw.add(true, "fleet-ops-write-b", replica(t, server.ModeWrite, "fleet-ops-write-b", cs))
	front := httptest.NewServer(gw)
	defer front.Close()

	tok := filepath.Join(t.TempDir(), "token")
	if err := os.WriteFile(tok, []byte(fakes.TestToken), 0o600); err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	res, err := proofs.S1(context.Background(), proofs.S1Config{
		Client:             &mcpraw.Client{URL: front.URL + "/mcp", TokenFile: tok},
		Pods:               gw,
		Service:            "chat-api",
		OtherAudienceToken: "api-token",
		ExpirySeconds:      1,
		WaitGone:           5 * time.Second,
		RetryFor:           5 * time.Second,
		Out:                &out,
	})
	if err != nil {
		t.Fatalf("S1 failed: %v\n%s", err, out.String())
	}
	if !res.Pass || res.AskedBy == res.AppliedBy || res.AppliedBy == "" || res.DeletedPod != res.AskedBy ||
		!res.TamperedStateRefused || !res.ExpiredStateRefused || !res.NoTokenRefused || res.OtherAudienceRefused == nil || !*res.OtherAudienceRefused {
		t.Errorf("S1 result %+v\n%s", res, out.String())
	}
	if !strings.Contains(res.PlanSummary, "no change") {
		t.Errorf("the S1 plan should change nothing: %q", res.PlanSummary)
	}
	lines := jsonLines(t, out.Bytes())
	if last := lines[len(lines)-1]; last["test"] != "s1" || last["pass"] != true || last["protocol"] != mcpraw.ProtocolVersion {
		t.Errorf("last line %v", last)
	}
}

func TestS1FailsWhenTheSamePodApplies(t *testing.T) {
	// With one replica, round two can only land on the pod that asked, which
	// the proof deletes: no other pod can apply, so S1 must fail.
	cs := fakes.NewClientset()
	gw := &gateway{}
	gw.add(false, "fleet-ops-read-a", replica(t, server.ModeRead, "fleet-ops-read-a", cs))
	gw.add(true, "fleet-ops-write-a", replica(t, server.ModeWrite, "fleet-ops-write-a", cs))
	front := httptest.NewServer(gw)
	defer front.Close()
	tok := filepath.Join(t.TempDir(), "token")
	_ = os.WriteFile(tok, []byte(fakes.TestToken), 0o600)
	var out bytes.Buffer
	res, err := proofs.S1(context.Background(), proofs.S1Config{
		Client: &mcpraw.Client{URL: front.URL + "/mcp", TokenFile: tok}, Pods: gw, Service: "chat-api", Replicas: 2,
		ExpirySeconds: 1, WaitGone: time.Second, RetryFor: time.Second, Out: &out, Sleep: func(time.Duration) {},
	})
	if err == nil || res.Pass {
		t.Errorf("S1 passed with a single replica: %+v", res)
	}
}

func TestS2(t *testing.T) {
	cs := fakes.NewClientset()
	gw := &gateway{}
	gw.add(false, "fleet-ops-read-a", replica(t, server.ModeRead, "fleet-ops-read-a", cs))
	gw.add(false, "fleet-ops-read-b", replica(t, server.ModeRead, "fleet-ops-read-b", cs))
	front := httptest.NewServer(gw)
	defer front.Close()

	var out bytes.Buffer
	sum, err := proofs.S2(context.Background(), proofs.S2Config{
		Client: &mcpraw.Client{URL: front.URL + "/mcp"}, Service: "chat-api",
		Duration: 2 * time.Second, StartWorkers: 2, MaxWorkers: 4, Window: 500 * time.Millisecond,
		Think: 10 * time.Millisecond, Replicas: gw, Out: &out,
	})
	if err != nil {
		t.Fatalf("S2 failed: %v\n%s", err, out.String())
	}
	if !sum.Pass || sum.Errors != 0 || len(sum.PerReplica) != 2 || sum.MaxHPAReplicas != 2 || sum.Requests == 0 {
		t.Errorf("summary %+v", sum)
	}
	lines := jsonLines(t, out.Bytes())
	if len(lines) < 4 {
		t.Fatalf("want a line per window and a summary, got %d lines", len(lines))
	}
	first := lines[0]
	for _, k := range []string{"window", "workers", "p50_ms", "p95_ms", "errors", "per_replica", "hpa_current"} {
		if _, ok := first[k]; !ok {
			t.Errorf("window line has no %q: %v", k, first)
		}
	}
}

func TestSmoke(t *testing.T) {
	gw := &gateway{}
	gw.add(false, "fleet-ops-read-a", replica(t, server.ModeRead, "fleet-ops-read-a", fakes.NewClientset()))
	front := httptest.NewServer(gw)
	defer front.Close()
	var out bytes.Buffer
	if err := proofs.Smoke(context.Background(), &mcpraw.Client{URL: front.URL + "/mcp"}, "gemma-serve", &out); err != nil {
		t.Fatalf("smoke: %v\n%s", err, out.String())
	}
	lines := jsonLines(t, out.Bytes())
	if lines[0]["ttl_ms"] != float64(300000) || lines[0]["cache_scope"] != "public" || lines[1]["pods"] != float64(1) {
		t.Errorf("smoke output %v", lines)
	}
	var health []string
	for _, l := range lines[2:] {
		if l["check"] == "get_service_health" {
			health = append(health, fmt.Sprint(l["service"]))
		}
	}
	if strings.Join(health, ",") != "gemma-serve,chat-api,loadgen" {
		t.Errorf("get_service_health lines for %v, want all three services:\n%s", health, out.String())
	}
	if strings.Contains(out.String(), mcpraw.ProtocolVersion) {
		t.Errorf("smoke output names a protocol version:\n%s", out.String())
	}
}

func jsonLines(t *testing.T, b []byte) []map[string]any {
	t.Helper()
	var out []map[string]any
	sc := bufio.NewScanner(bytes.NewReader(b))
	for sc.Scan() {
		var m map[string]any
		if err := json.Unmarshal(sc.Bytes(), &m); err != nil {
			t.Fatalf("not JSON: %q", sc.Text())
		}
		out = append(out, m)
	}
	if len(out) == 0 {
		t.Fatal("no output")
	}
	return out
}
