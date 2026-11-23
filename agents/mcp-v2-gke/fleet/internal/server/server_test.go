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

package server

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"k8s.io/client-go/kubernetes/fake"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/authz"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/fakes"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/k8s"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/plans"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/prom"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/tools"
)

var testKey = []byte("0123456789abcdef0123456789abcdef")

// replica starts one fleet-ops replica over the shared fake cluster and returns
// its URL.
func replica(t *testing.T, mode, pod string, cs *fake.Clientset) *httptest.Server {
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
	cfg := Config{Mode: mode, Pod: pod, Version: "test", Logger: log, Ready: cluster.Synced}
	if mode == ModeWrite {
		signer, err := plans.NewSigner(testKey)
		if err != nil {
			t.Fatal(err)
		}
		deps.Signer = signer
		cfg.Verifier = authz.Verifier(authz.StaticReviewer{fakes.TestToken: fakes.AgentUser}, "fleet-ops-write", []string{fakes.AgentUser}, log)
	}
	srv := httptest.NewServer(Handler(cfg, NewMCPServer(cfg, tools.New(deps))))
	t.Cleanup(srv.Close)
	return srv
}

func tokenFile(t *testing.T) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "token")
	if err := os.WriteFile(path, []byte(fakes.TestToken+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestStatelessHTTP(t *testing.T) {
	srv := replica(t, ModeRead, "fleet-ops-read-a", fakes.NewClientset())
	c := &mcpraw.Client{URL: srv.URL + "/mcp"}
	ctx := context.Background()

	check := func(what string, r *mcpraw.Response, err error) {
		t.Helper()
		if err != nil {
			t.Fatalf("%s: %v", what, err)
		}
		if !r.OK() {
			t.Fatalf("%s: %s", what, r.Describe())
		}
		if r.SessionID != "" {
			t.Errorf("%s: response carries Mcp-Session-Id %q", what, r.SessionID)
		}
		if r.ServedBy != "fleet-ops-read-a" {
			t.Errorf("%s: X-Served-By %q", what, r.ServedBy)
		}
	}

	r, err := c.Call(ctx, "server/discover", map[string]any{}, mcpraw.Options{})
	check("server/discover", r, err)
	var disc struct {
		SupportedVersions []string `json:"supportedVersions"`
	}
	_ = json.Unmarshal(r.Result, &disc)
	if !slices.Contains(disc.SupportedVersions, mcpraw.ProtocolVersion) {
		t.Errorf("discover lists %v", disc.SupportedVersions)
	}

	r, err = c.Call(ctx, "tools/list", map[string]any{}, mcpraw.Options{})
	check("tools/list", r, err)
	var list struct {
		Tools []struct {
			Name         string          `json:"name"`
			OutputSchema json.RawMessage `json:"outputSchema"`
			Annotations  map[string]any  `json:"annotations"`
		} `json:"tools"`
		TTLMs      int    `json:"ttlMs"`
		CacheScope string `json:"cacheScope"`
		ResultType string `json:"resultType"`
	}
	if err := json.Unmarshal(r.Result, &list); err != nil {
		t.Fatal(err)
	}
	if list.TTLMs != ToolListTTLMs || list.CacheScope != "public" || list.ResultType != "complete" {
		t.Errorf("tools/list ttlMs %d cacheScope %q resultType %q", list.TTLMs, list.CacheScope, list.ResultType)
	}
	var names []string
	for _, tool := range list.Tools {
		names = append(names, tool.Name)
		if len(tool.OutputSchema) == 0 {
			t.Errorf("%s has no outputSchema", tool.Name)
		}
		if tool.Annotations["readOnlyHint"] != true || tool.Annotations["idempotentHint"] != true || tool.Annotations["openWorldHint"] != false {
			t.Errorf("%s annotations %v", tool.Name, tool.Annotations)
		}
	}
	slices.Sort(names)
	if want := []string{"get_pod_status", "get_service_health", "list_rollouts"}; !slices.Equal(names, want) {
		t.Errorf("the read backend lists %v, want %v", names, want)
	}

	r, err = c.CallTool(ctx, "get_pod_status", map[string]any{"service": "gemma-serve"}, nil, "", mcpraw.Options{})
	check("get_pod_status", r, err)
	res, err := mcpraw.DecodeTool(r)
	if err != nil || res.IsError || res.ResultType != "complete" || !strings.Contains(string(res.StructuredContent), "gemma-serve-") {
		t.Errorf("get_pod_status: %+v %v", res, err)
	}

	// The read backend has no write tools.
	r, err = c.CallTool(ctx, "create_change_plan", map[string]any{"service": "chat-api", "action": "scale", "replicas": 2}, nil, "", mcpraw.Options{})
	if err != nil || r.Error == nil || r.ServedBy != "fleet-ops-read-a" {
		t.Errorf("create_change_plan on the read backend: %+v %v", r, err)
	}

	// X-Served-By on the health check too.
	resp, err := http.Get(srv.URL + "/healthz")
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK || resp.Header.Get(ServedByHeader) != "fleet-ops-read-a" || string(body) != "ok\n" {
		t.Errorf("/healthz: %d %q %q", resp.StatusCode, resp.Header.Get(ServedByHeader), body)
	}
}

func TestMcpNameMustMatchBody(t *testing.T) {
	srv := replica(t, ModeRead, "fleet-ops-read-a", fakes.NewClientset())
	c := &mcpraw.Client{URL: srv.URL + "/mcp"}
	// A request that claims to call apply_change_plan in its header (which the
	// Gateway routes on) but calls get_pod_status in its body.
	r, err := c.CallTool(context.Background(), "get_pod_status", map[string]any{"service": "chat-api"}, nil, "",
		mcpraw.Options{Header: map[string]string{"Mcp-Name": "apply_change_plan"}})
	if err != nil {
		t.Fatal(err)
	}
	if r.Status != http.StatusBadRequest || r.Error == nil || r.Error.Code != -32020 {
		t.Errorf("want HTTP 400 with -32020, got %s", r.Describe())
	}
	if r.ServedBy != "fleet-ops-read-a" {
		t.Errorf("X-Served-By %q", r.ServedBy)
	}
	// So does a missing Mcp-Name.
	r, _ = c.CallTool(context.Background(), "get_pod_status", map[string]any{"service": "chat-api"}, nil, "",
		mcpraw.Options{Header: map[string]string{"Mcp-Name": ""}})
	if r.Status != http.StatusBadRequest || r.Error == nil || r.Error.Code != -32020 {
		t.Errorf("missing Mcp-Name: want HTTP 400 with -32020, got %s", r.Describe())
	}
}

func TestWriteBackendNeedsToken(t *testing.T) {
	srv := replica(t, ModeWrite, "fleet-ops-write-a", fakes.NewClientset())
	c := &mcpraw.Client{URL: srv.URL + "/mcp", TokenFile: tokenFile(t)}
	ctx := context.Background()
	args := map[string]any{"service": "chat-api", "action": "scale", "replicas": 2}

	for name, opts := range map[string]mcpraw.Options{
		"no token":    {},
		"wrong token": {Header: map[string]string{"Authorization": "Bearer not-the-token"}},
	} {
		r, err := c.CallTool(ctx, "create_change_plan", args, nil, "", opts)
		if err != nil {
			t.Fatal(err)
		}
		if r.Status != http.StatusUnauthorized || r.ServedBy != "fleet-ops-write-a" {
			t.Errorf("%s: got %s, X-Served-By %q", name, r.Describe(), r.ServedBy)
		}
	}
	r, err := c.CallTool(ctx, "create_change_plan", args, nil, "", mcpraw.Options{Auth: true})
	if err != nil {
		t.Fatal(err)
	}
	res, err := mcpraw.DecodeTool(r)
	if err != nil || res.IsError {
		t.Fatalf("with the token: %+v %v", res, err)
	}

	// The write backend lists all five tools, with the write annotations.
	r, _ = c.Call(ctx, "tools/list", map[string]any{}, mcpraw.Options{Auth: true})
	var list struct {
		Tools []struct {
			Name        string         `json:"name"`
			Annotations map[string]any `json:"annotations"`
		} `json:"tools"`
	}
	_ = json.Unmarshal(r.Result, &list)
	got := map[string]map[string]any{}
	for _, tool := range list.Tools {
		got[tool.Name] = tool.Annotations
	}
	if len(got) != 5 {
		t.Errorf("write backend lists %d tools", len(got))
	}
	if a := got["apply_change_plan"]; a["destructiveHint"] != true || a["readOnlyHint"] != false {
		t.Errorf("apply_change_plan annotations %v", a)
	}
	if a := got["create_change_plan"]; a["destructiveHint"] != false || a["idempotentHint"] != true || a["readOnlyHint"] != false {
		t.Errorf("create_change_plan annotations %v", a)
	}
}

// TestApprovalAcrossReplicas is S1 in miniature: round one on replica A,
// round two on replica B.
func TestApprovalAcrossReplicas(t *testing.T) {
	cs := fakes.NewClientset()
	a := replica(t, ModeWrite, "fleet-ops-write-a", cs)
	b := replica(t, ModeWrite, "fleet-ops-write-b", cs)
	tok := tokenFile(t)
	ca := &mcpraw.Client{URL: a.URL + "/mcp", TokenFile: tok}
	cb := &mcpraw.Client{URL: b.URL + "/mcp", TokenFile: tok}
	ctx := context.Background()

	r, err := ca.CallTool(ctx, "create_change_plan", map[string]any{"service": "gemma-serve", "action": "rollback"}, nil, "", mcpraw.Options{Auth: true})
	if err != nil {
		t.Fatal(err)
	}
	res, err := mcpraw.DecodeTool(r)
	if err != nil || res.IsError {
		t.Fatalf("plan: %+v %v", res, err)
	}
	var plan struct {
		PlanID string `json:"plan_id"`
	}
	_ = json.Unmarshal(res.StructuredContent, &plan)
	args := map[string]any{"plan_id": plan.PlanID}

	r, err = ca.CallTool(ctx, "apply_change_plan", args, nil, "", mcpraw.Options{Auth: true})
	if err != nil {
		t.Fatal(err)
	}
	one, err := mcpraw.DecodeTool(r)
	if err != nil || one.ResultType != "input_required" || one.RequestState == "" || r.ServedBy != "fleet-ops-write-a" {
		t.Fatalf("round one: %+v %v", one, err)
	}
	if len(one.Content) != 0 || len(one.StructuredContent) != 0 {
		t.Errorf("round one carries content next to inputRequests: %s", r.Result)
	}
	var ask struct {
		Method string `json:"method"`
		Params struct {
			Mode            string         `json:"mode"`
			Message         string         `json:"message"`
			RequestedSchema map[string]any `json:"requestedSchema"`
		} `json:"params"`
	}
	if err := json.Unmarshal(one.InputRequests["approve"], &ask); err != nil || ask.Method != "elicitation/create" ||
		ask.Params.Mode != "form" || !strings.Contains(ask.Params.Message, "MAX_NUM_SEQS: 2 -> 16") {
		t.Errorf("approval request: %+v %v", ask, err)
	}

	approve := map[string]any{"approve": map[string]any{"action": "accept", "content": map[string]any{"approved": true}}}
	r, err = cb.CallTool(ctx, "apply_change_plan", args, approve, one.RequestState, mcpraw.Options{Auth: true})
	if err != nil {
		t.Fatal(err)
	}
	two, err := mcpraw.DecodeTool(r)
	if err != nil || two.IsError || two.ResultType != "complete" {
		t.Fatalf("round two: %+v %v (%s)", two, err, r.Body)
	}
	var out tools.ApplyOut
	_ = json.Unmarshal(two.StructuredContent, &out)
	if !out.Applied || out.AskedBy != "fleet-ops-write-a" || out.AppliedBy != "fleet-ops-write-b" || out.RevisionAfter != 3 || r.ServedBy != "fleet-ops-write-b" {
		t.Errorf("round two: %+v served by %q", out, r.ServedBy)
	}
}
