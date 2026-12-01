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

// Package proofs holds the checks mcpload runs through the Gateway. Against
// fleet-ops: a smoke test, S1 (an approval asked by one replica and applied by
// another after the first is deleted) and S2 (latency and errors while load
// ramps up and the HPA adds replicas). Against MCP Toolbox: a smoke test and
// S1b (calls keep working while one of two replicas is deleted). Each writes
// JSON lines.
package proofs

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"sort"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
)

// PodControl deletes a pod and reports when it is gone (S1 and S1b).
type PodControl interface {
	Delete(ctx context.Context, name string) error
	Gone(ctx context.Context, name string) (bool, error)
}

// ReplicaWatcher reports the read backend's HPA and ready pods (S2).
type ReplicaWatcher interface {
	HPA(ctx context.Context) (current, desired int32, err error)
	// ReadyPods maps each ready pod to the time it became ready.
	ReadyPods(ctx context.Context) (map[string]time.Time, error)
}

func emit(w io.Writer, v any) {
	b, err := json.Marshal(v)
	if err != nil {
		b, _ = json.Marshal(map[string]string{"error": err.Error()})
	}
	fmt.Fprintln(w, string(b))
}

// Smoke checks server/discover, tools/list, get_pod_status, and
// get_service_health for every service. Its output leaves out the protocol
// revision.
func Smoke(ctx context.Context, c *mcpraw.Client, service string, out io.Writer) error {
	if _, err := c.Negotiate(ctx); err != nil {
		return err
	}
	r, err := c.Call(ctx, "tools/list", map[string]any{}, mcpraw.Options{})
	if err != nil {
		return fmt.Errorf("tools/list: %w", err)
	}
	if !r.OK() {
		return fmt.Errorf("tools/list: %s", r.Describe())
	}
	var list struct {
		Tools []struct {
			Name         string          `json:"name"`
			OutputSchema json.RawMessage `json:"outputSchema"`
			Annotations  struct {
				ReadOnlyHint bool `json:"readOnlyHint"`
			} `json:"annotations"`
		} `json:"tools"`
		TTLMs      *int   `json:"ttlMs"`
		CacheScope string `json:"cacheScope"`
	}
	if err := json.Unmarshal(r.Result, &list); err != nil {
		return fmt.Errorf("tools/list: %w", err)
	}
	var names []string
	typed, readOnly := 0, 0
	for _, t := range list.Tools {
		names = append(names, t.Name)
		if len(t.OutputSchema) > 0 {
			typed++
		}
		if t.Annotations.ReadOnlyHint {
			readOnly++
		}
	}
	sort.Strings(names)
	ttl := -1
	if list.TTLMs != nil {
		ttl = *list.TTLMs
	}
	emit(out, map[string]any{
		"check": "tools/list", "served_by": r.ServedBy, "tools": names, "output_schema": typed,
		"read_only_hint": readOnly, "ttl_ms": ttl, "cache_scope": list.CacheScope, "session_header": r.SessionID != "",
	})
	if len(names) == 0 || typed != len(names) || r.SessionID != "" {
		return fmt.Errorf("tools/list: want typed tools and no session header, got %d tools, %d typed, session header %q", len(names), typed, r.SessionID)
	}

	r, err = c.CallTool(ctx, "get_pod_status", map[string]any{"service": service}, nil, "", mcpraw.Options{})
	if err != nil {
		return fmt.Errorf("get_pod_status: %w", err)
	}
	res, err := mcpraw.DecodeTool(r)
	if err != nil {
		return fmt.Errorf("get_pod_status: %w", err)
	}
	if res.IsError {
		return fmt.Errorf("get_pod_status: tool error: %s", res.Text())
	}
	var pods struct {
		Pods []struct {
			Name  string `json:"name"`
			Ready bool   `json:"ready"`
		} `json:"pods"`
	}
	if err := json.Unmarshal(res.StructuredContent, &pods); err != nil {
		return fmt.Errorf("get_pod_status: structuredContent: %w", err)
	}
	ready := 0
	for _, p := range pods.Pods {
		if p.Ready {
			ready++
		}
	}
	emit(out, map[string]any{"check": "get_pod_status", "service": service, "served_by": r.ServedBy,
		"pods": len(pods.Pods), "ready": ready, "latency_ms": r.Latency.Milliseconds()})

	// Each service has its own PromQL, and a query the API can't parse fails the
	// call; 30 minutes is a window agents ask for. A service with no traffic (a
	// model server scaled to zero) answers with null values, not an error.
	for _, svc := range []string{"gemma-serve", "chat-api", "loadgen"} {
		r, err := c.CallTool(ctx, "get_service_health", map[string]any{"service": svc, "window_minutes": 30}, nil, "", mcpraw.Options{})
		if err != nil {
			return fmt.Errorf("get_service_health %s: %w", svc, err)
		}
		res, err := mcpraw.DecodeTool(r)
		if err != nil {
			return fmt.Errorf("get_service_health %s: %w", svc, err)
		}
		if res.IsError {
			return fmt.Errorf("get_service_health %s: tool error: %s", svc, res.Text())
		}
		var h struct {
			P95Ms         *float64 `json:"p95_ms"`
			ReadyReplicas int      `json:"ready_replicas"`
			SLO           struct {
				Status string `json:"status"`
			} `json:"slo"`
		}
		if err := json.Unmarshal(res.StructuredContent, &h); err != nil {
			return fmt.Errorf("get_service_health %s: structuredContent: %w", svc, err)
		}
		emit(out, map[string]any{"check": "get_service_health", "service": svc, "served_by": r.ServedBy,
			"p95_ms": h.P95Ms, "slo": h.SLO.Status, "ready": h.ReadyReplicas, "latency_ms": r.Latency.Milliseconds()})
	}
	return nil
}

// percentile returns the p-th percentile (0-100) of sorted durations, in ms.
func percentile(sorted []time.Duration, p float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	idx := int(float64(len(sorted))*p/100+0.5) - 1
	idx = max(0, min(idx, len(sorted)-1))
	return float64(sorted[idx].Microseconds()) / 1000
}
