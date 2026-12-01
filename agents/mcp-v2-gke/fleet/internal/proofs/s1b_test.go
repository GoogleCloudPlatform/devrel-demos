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
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/proofs"
)

// fakeToolbox answers like MCP Toolbox on protocol 2026-07-28: server/discover,
// tools/list with read-only annotations and a TTL, and SQL tool results as one
// JSON text block per row.
type fakeToolbox struct {
	session  bool // set Mcp-Session-Id, which a stateless server never does
	readOnly bool
}

func (f fakeToolbox) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	var req struct {
		ID     any    `json:"id"`
		Method string `json:"method"`
		Params struct {
			Name      string         `json:"name"`
			Arguments map[string]any `json:"arguments"`
		} `json:"params"`
	}
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	var result map[string]any
	switch req.Method {
	case "server/discover":
		result = map[string]any{"supportedVersions": []string{"2025-11-25", mcpraw.ProtocolVersion}}
	case "tools/list":
		var tools []map[string]any
		for _, name := range []string{"search_runbooks", "get_runbook", "recent_incidents"} {
			tools = append(tools, map[string]any{"name": name, "inputSchema": map[string]any{"type": "object"},
				"annotations": map[string]any{"readOnlyHint": f.readOnly}})
		}
		result = map[string]any{"tools": tools, "ttlMs": 300000, "cacheScope": "public"}
	case "tools/call":
		var content []map[string]any
		if s, _ := req.Params.Arguments["symptom"].(string); strings.Contains(s, "latency") {
			for _, row := range []string{`{"id":"RB-104","title":"Model server latency regression after rollout"}`,
				`{"id":"RB-106","title":"Model server latency under a traffic spike"}`} {
				content = append(content, map[string]any{"type": "text", "text": row})
			}
		}
		result = map[string]any{"content": content}
	default:
		http.Error(w, "unknown method", http.StatusBadRequest)
		return
	}
	result["resultType"] = "complete"
	w.Header().Set("Content-Type", "application/json")
	if f.session {
		w.Header().Set("Mcp-Session-Id", "session-1")
	}
	_ = json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": result})
}

// toolboxGateway stands in for the Gateway, the Toolbox Deployment and the
// Kubernetes API: it sends requests to the ready pods. Deleting a pod sends
// the next failOnDelete requests to that pod, which drops them (simulating a
// pooled connection to the terminating pod), then takes the pod out of
// rotation; after replaceAfter a new pod becomes ready.
type toolboxGateway struct {
	mu           sync.Mutex
	pods         []string
	backend      http.Handler
	failOnDelete int
	failNext     int
	victim       string
	gone         map[string]bool
	replaceAfter time.Duration // negative: no replacement
	replacement  string
	deletes      []string
}

func newToolboxGateway(backend http.Handler, pods ...string) *toolboxGateway {
	return &toolboxGateway{pods: pods, backend: backend, gone: map[string]bool{}, replaceAfter: 50 * time.Millisecond, replacement: "toolbox-c"}
}

func (g *toolboxGateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	g.mu.Lock()
	if g.failNext > 0 {
		g.failNext--
		if g.failNext == 0 {
			g.removeLocked(g.victim)
		}
		g.mu.Unlock()
		hj, ok := w.(http.Hijacker)
		if !ok {
			http.Error(w, "upstream reset", http.StatusBadGateway)
			return
		}
		conn, _, err := hj.Hijack()
		if err == nil {
			_ = conn.Close()
		}
		return
	}
	if len(g.pods) == 0 {
		g.mu.Unlock()
		http.Error(w, "no healthy upstream", http.StatusServiceUnavailable)
		return
	}
	g.mu.Unlock()
	g.backend.ServeHTTP(w, r)
}

func (g *toolboxGateway) removeLocked(name string) {
	g.pods = slices.DeleteFunc(g.pods, func(p string) bool { return p == name })
	g.gone[name] = true
}

// Delete implements proofs.PodControl.
func (g *toolboxGateway) Delete(_ context.Context, name string) error {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.deletes = append(g.deletes, name)
	if g.failOnDelete > 0 {
		g.victim, g.failNext = name, g.failOnDelete
	} else {
		g.removeLocked(name)
	}
	if g.replaceAfter >= 0 {
		time.AfterFunc(g.replaceAfter, func() {
			g.mu.Lock()
			defer g.mu.Unlock()
			g.pods = append(g.pods, g.replacement)
		})
	}
	return nil
}

// Gone implements proofs.PodControl.
func (g *toolboxGateway) Gone(_ context.Context, name string) (bool, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	return g.gone[name], nil
}

// ReadyPods implements proofs.ReadyPodLister: a pod being deleted is no longer
// ready, as with a DeletionTimestamp.
func (g *toolboxGateway) ReadyPods(context.Context) (map[string]time.Time, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	out := map[string]time.Time{}
	for _, p := range g.pods {
		if p != g.victim {
			out[p] = time.Time{}
		}
	}
	return out, nil
}

func s1bConfig(url string, g *toolboxGateway, out *bytes.Buffer) proofs.S1bConfig {
	return proofs.S1bConfig{
		Client:      &mcpraw.Client{URL: url, Version: mcpraw.ProtocolVersion},
		Pods:        g,
		Ready:       g,
		Tool:        "search_runbooks",
		Args:        map[string]any{"symptom": "latency"},
		Expect:      "RB-104",
		Duration:    600 * time.Millisecond,
		Interval:    25 * time.Millisecond,
		AfterReady:  100 * time.Millisecond,
		MaxDuration: 3 * time.Second,
		RetryPause:  time.Millisecond,
		CallTimeout: 2 * time.Second,
		Out:         out,
	}
}

func TestS1b(t *testing.T) {
	g := newToolboxGateway(fakeToolbox{readOnly: true}, "toolbox-a", "toolbox-b")
	g.failOnDelete = 1 // the first request after the deletion fails at the connection level
	front := httptest.NewServer(g)
	defer front.Close()

	var out bytes.Buffer
	res, err := proofs.S1b(context.Background(), s1bConfig(front.URL+"/toolbox/mcp", g, &out))
	if err != nil {
		t.Fatalf("S1b failed: %v\n%s", err, out.String())
	}
	if !res.Pass || res.Failed != 0 || res.OK != res.Calls || res.Retried != 1 || res.Protocol != mcpraw.ProtocolVersion {
		t.Errorf("result %+v", res)
	}
	if res.DeletedPod != "toolbox-a" || !slices.Equal(g.deletes, []string{"toolbox-a"}) || res.Replacement != "toolbox-c" ||
		res.DeletedGoneAt == "" || !slices.Equal(res.PodsBefore, []string{"toolbox-a", "toolbox-b"}) ||
		!slices.Equal(res.PodsAfter, []string{"toolbox-b", "toolbox-c"}) {
		t.Errorf("pods in result %+v (deletes %v)", res, g.deletes)
	}
	if _, err := time.Parse(time.RFC3339Nano, res.DeletedAt); err != nil {
		t.Errorf("deleted_at %q: %v", res.DeletedAt, err)
	}
	lines := jsonLines(t, out.Bytes())
	retried := 0
	for _, l := range lines {
		if l["retried_after"] != nil {
			retried++
			if l["ok"] != true || l["attempts"] != float64(2) {
				t.Errorf("retried call %v", l)
			}
		}
	}
	if retried != 1 {
		t.Errorf("want one retried call line, got %d", retried)
	}
	if last := lines[len(lines)-1]; last["test"] != "s1b" || last["pass"] != true || last["protocol"] != mcpraw.ProtocolVersion {
		t.Errorf("last line %v", last)
	}
}

func TestS1bFailsWhenTheRetryFailsToo(t *testing.T) {
	g := newToolboxGateway(fakeToolbox{readOnly: true}, "toolbox-a", "toolbox-b")
	g.failOnDelete = 2 // the retry hits the deleted pod as well
	front := httptest.NewServer(g)
	defer front.Close()
	var out bytes.Buffer
	res, err := proofs.S1b(context.Background(), s1bConfig(front.URL, g, &out))
	if err == nil || res.Pass || res.Failed != 1 || !strings.Contains(res.Failure, "1 of") {
		t.Errorf("S1b passed although a call failed twice: %+v\n%s", res, out.String())
	}
}

func TestS1bNeedsTwoReplicas(t *testing.T) {
	g := newToolboxGateway(fakeToolbox{readOnly: true}, "toolbox-a")
	front := httptest.NewServer(g)
	defer front.Close()
	var out bytes.Buffer
	res, err := proofs.S1b(context.Background(), s1bConfig(front.URL, g, &out))
	if err == nil || res.Pass || res.Calls != 0 || len(g.deletes) != 0 {
		t.Errorf("S1b ran with one replica: %+v", res)
	}
}

func TestS1bFailsWithoutAReplacement(t *testing.T) {
	g := newToolboxGateway(fakeToolbox{readOnly: true}, "toolbox-a", "toolbox-b")
	g.replaceAfter = -1
	front := httptest.NewServer(g)
	defer front.Close()
	var out bytes.Buffer
	cfg := s1bConfig(front.URL, g, &out)
	cfg.MaxDuration = time.Second
	res, err := proofs.S1b(context.Background(), cfg)
	if err == nil || res.Pass || res.Failed != 0 || !strings.Contains(res.Failure, "no replacement") {
		t.Errorf("S1b passed without a replacement pod: %+v", res)
	}
}

func TestS1bFailsOnASessionHeader(t *testing.T) {
	g := newToolboxGateway(fakeToolbox{readOnly: true, session: true}, "toolbox-a", "toolbox-b")
	front := httptest.NewServer(g)
	defer front.Close()
	var out bytes.Buffer
	res, err := proofs.S1b(context.Background(), s1bConfig(front.URL, g, &out))
	if err == nil || res.Pass || res.SessionHeaders == 0 || res.Failed == 0 {
		t.Errorf("S1b passed with session headers: %+v", res)
	}
}

func TestS1bFailsOnAWrongAnswer(t *testing.T) {
	g := newToolboxGateway(fakeToolbox{readOnly: true}, "toolbox-a", "toolbox-b")
	front := httptest.NewServer(g)
	defer front.Close()
	var out bytes.Buffer
	cfg := s1bConfig(front.URL, g, &out)
	cfg.Expect = "RB-201"
	res, err := proofs.S1b(context.Background(), cfg)
	if err == nil || res.Pass || res.OK != 0 {
		t.Errorf("S1b passed although no answer had RB-201: %+v", res)
	}
}

func TestToolboxSmoke(t *testing.T) {
	front := httptest.NewServer(fakeToolbox{readOnly: true})
	defer front.Close()
	var out bytes.Buffer
	c := &mcpraw.Client{URL: front.URL + "/toolbox/mcp"}
	if err := proofs.ToolboxSmoke(context.Background(), c, "latency", "RB-104", &out); err != nil {
		t.Fatalf("toolbox smoke: %v\n%s", err, out.String())
	}
	lines := jsonLines(t, out.Bytes())
	if lines[0]["read_only_hint"] != float64(3) || lines[0]["ttl_ms"] != float64(300000) ||
		lines[1]["runbooks"].([]any)[0] != "RB-104" {
		t.Errorf("smoke output %v", lines)
	}
	if strings.Contains(out.String(), mcpraw.ProtocolVersion) {
		t.Errorf("smoke output names a protocol version:\n%s", out.String())
	}
	if err := proofs.ToolboxSmoke(context.Background(), c, "latency", "RB-999", &out); err == nil {
		t.Error("smoke passed although the search lacked the expected runbook")
	}
	if err := proofs.ToolboxSmoke(context.Background(), c, "nothing", "", &out); err == nil {
		t.Error("smoke passed although the search returned no rows")
	}
}

func TestToolboxSmokeWantsReadOnlyTools(t *testing.T) {
	front := httptest.NewServer(fakeToolbox{readOnly: false})
	defer front.Close()
	var out bytes.Buffer
	if err := proofs.ToolboxSmoke(context.Background(), &mcpraw.Client{URL: front.URL}, "latency", "RB-104", &out); err == nil ||
		!strings.Contains(err.Error(), "readOnlyHint") {
		t.Errorf("smoke accepted tools without readOnlyHint: %v", err)
	}
}
