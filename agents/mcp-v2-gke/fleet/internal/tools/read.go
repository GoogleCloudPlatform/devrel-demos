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

package tools

import (
	"context"
	"fmt"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/k8s"
)

// EnvAllowlist are the environment variables list_rollouts and diffs show
// values for: the tuning knobs of the fleet. Other variables never appear.
var EnvAllowlist = []string{"MAX_NUM_SEQS", "CACHE_MAX_ITEMS", "CACHE_ITEM_KB", "CONCURRENCY", "MAX_TOKENS", "UPSTREAM_TIMEOUT"}

// HealthIn is the input of get_service_health.
type HealthIn struct {
	Service       string `json:"service" jsonschema:"the service: gemma-serve (model server), chat-api or loadgen"`
	WindowMinutes int    `json:"window_minutes,omitempty" jsonschema:"rate window in minutes for latency, error and request rates"`
}

// SLO is a service's latency objective and how it is doing against it.
type SLO struct {
	TargetP95Ms float64 `json:"target_p95_ms" jsonschema:"p95 latency objective in milliseconds"`
	Status      string  `json:"status" jsonschema:"ok, breach, or unknown when there is no latency data"`
}

// HealthOut is the output of get_service_health.
type HealthOut struct {
	P50Ms           *float64 `json:"p50_ms" jsonschema:"median request latency in milliseconds"`
	P95Ms           *float64 `json:"p95_ms" jsonschema:"95th percentile request latency in milliseconds"`
	ErrorRate       *float64 `json:"error_rate" jsonschema:"share of failed requests from 0 to 1; for gemma-serve, the share of chat-api calls that failed upstream (502 or 504)"`
	RPS             *float64 `json:"rps" jsonschema:"requests per second"`
	QueueDepth      *float64 `json:"queue_depth" jsonschema:"requests waiting in the model server queue (gemma-serve only)"`
	KVCacheUsage    *float64 `json:"kv_cache_usage" jsonschema:"model server KV cache usage from 0 to 1 (gemma-serve only)"`
	ReadyReplicas   int32    `json:"ready_replicas" jsonschema:"pods that are ready"`
	DesiredReplicas int32    `json:"desired_replicas" jsonschema:"replicas the Deployment asks for"`
	CurrentRevision int64    `json:"current_revision" jsonschema:"the Deployment's current revision"`
	SLO             SLO      `json:"slo"`
	ServedBy        string   `json:"served_by" jsonschema:"the fleet-ops pod that answered"`
}

// RolloutsIn is the input of list_rollouts.
type RolloutsIn struct {
	Service string `json:"service" jsonschema:"the service: gemma-serve (model server), chat-api or loadgen"`
	Limit   int    `json:"limit,omitempty" jsonschema:"how many of the most recent revisions to return"`
}

// Rollout is one revision of a service.
type Rollout struct {
	Revision      int64             `json:"revision"`
	ReplicaSet    string            `json:"replicaset"`
	CreatedAt     string            `json:"created_at" jsonschema:"RFC 3339 time this revision's ReplicaSet was created; a rollback to an older pod template reuses its ReplicaSet, which keeps its original time"`
	ChangeCause   string            `json:"change_cause" jsonschema:"the kubernetes.io/change-cause annotation, empty if none"`
	Image         string            `json:"image"`
	Args          []string          `json:"args" jsonschema:"container arguments"`
	Env           map[string]string `json:"env" jsonschema:"tuning environment variables (allowlisted keys only)"`
	ReadyReplicas int32             `json:"ready_replicas"`
}

// RolloutsOut is the output of list_rollouts.
type RolloutsOut struct {
	Rollouts []Rollout `json:"rollouts" jsonschema:"revisions, newest first"`
}

// PodsIn is the input of get_pod_status.
type PodsIn struct {
	Service string `json:"service" jsonschema:"the service: gemma-serve (model server), chat-api or loadgen"`
}

// Termination is the last time a container stopped.
type Termination struct {
	Reason     string `json:"reason" jsonschema:"for example OOMKilled, Error or Completed"`
	ExitCode   int32  `json:"exit_code"`
	FinishedAt string `json:"finished_at" jsonschema:"RFC 3339"`
}

// PodStatus is one pod of a service.
type PodStatus struct {
	Name            string       `json:"name"`
	Node            string       `json:"node"`
	Phase           string       `json:"phase"`
	Ready           bool         `json:"ready"`
	Restarts        int32        `json:"restarts" jsonschema:"container restarts, summed over containers"`
	LastTermination *Termination `json:"last_termination" jsonschema:"the most recent container termination, null if none"`
	Revision        int64        `json:"revision" jsonschema:"revision of the ReplicaSet the pod belongs to"`
}

// PodsOut is the output of get_pod_status.
type PodsOut struct {
	Pods []PodStatus `json:"pods"`
}

// promQueries are the PromQL expressions behind get_service_health, per
// service. They follow tools/fleet_health.py; {w} is the rate window, filled in
// by renderQuery. (Not a fmt verb: fmt.Sprintf appends "%!(EXTRA ...)" to the
// expressions that have no window, and the query then fails to parse.)
type promQueries struct {
	p50, p95, rps, errorRate, queueDepth, kvCache string
}

var serviceQueries = map[string]promQueries{
	"gemma-serve": {
		p50:        `histogram_quantile(0.50, sum by (le)(rate(vllm:e2e_request_latency_seconds_bucket[{w}])))`,
		p95:        `histogram_quantile(0.95, sum by (le)(rate(vllm:e2e_request_latency_seconds_bucket[{w}])))`,
		rps:        `sum(rate(vllm:e2e_request_latency_seconds_count[{w}]))`,
		errorRate:  `sum(rate(chat_requests_total{code=~"502|504"}[{w}])) / sum(rate(chat_requests_total[{w}]))`,
		queueDepth: `sum(vllm:num_requests_waiting)`,
		kvCache:    `max(vllm:kv_cache_usage_perc)`,
	},
	"chat-api": {
		p50:       `histogram_quantile(0.50, sum by (le)(rate(chat_request_seconds_bucket[{w}])))`,
		p95:       `histogram_quantile(0.95, sum by (le)(rate(chat_request_seconds_bucket[{w}])))`,
		rps:       `sum(rate(chat_requests_total[{w}]))`,
		errorRate: `sum(rate(chat_requests_total{code=~"5.."}[{w}])) / sum(rate(chat_requests_total[{w}]))`,
	},
	"loadgen": {
		p50:       `histogram_quantile(0.50, sum by (le)(rate(loadgen_request_seconds_bucket[{w}])))`,
		p95:       `histogram_quantile(0.95, sum by (le)(rate(loadgen_request_seconds_bucket[{w}])))`,
		rps:       `sum(rate(loadgen_requests_total[{w}]))`,
		errorRate: `sum(rate(loadgen_requests_total{code!="200"}[{w}])) / sum(rate(loadgen_requests_total[{w}]))`,
	},
}

// renderQuery fills the rate window into a promQueries expression.
func renderQuery(tmpl, window string) string {
	return strings.ReplaceAll(tmpl, "{w}", window)
}

func (t *Tools) health(ctx context.Context, _ *mcp.CallToolRequest, in HealthIn) (*mcp.CallToolResult, HealthOut, error) {
	svc, err := k8s.Lookup(in.Service)
	if err != nil {
		return nil, HealthOut{}, err
	}
	window := in.WindowMinutes
	if window == 0 {
		window = 5
	}
	if window < 1 || window > 60 {
		return nil, HealthOut{}, fmt.Errorf("window_minutes must be from 1 to 60, got %d", window)
	}
	d, err := t.d.Cluster.Deployment(svc)
	if err != nil {
		return nil, HealthOut{}, fmt.Errorf("reading Deployment %s/%s: %w", svc.Namespace, svc.Name, err)
	}

	q := serviceQueries[svc.Name]
	w := fmt.Sprintf("%dm", window)
	exprs := map[string]string{"p50": q.p50, "p95": q.p95, "rps": q.rps, "errorRate": q.errorRate, "queueDepth": q.queueDepth, "kvCache": q.kvCache}
	vals := map[string]*float64{}
	var mu sync.Mutex
	var wg sync.WaitGroup
	var firstErr error
	for name, tmpl := range exprs {
		if tmpl == "" {
			continue
		}
		wg.Go(func() {
			v, err := t.d.Prom.Scalar(ctx, renderQuery(tmpl, w))
			mu.Lock()
			defer mu.Unlock()
			if err != nil && firstErr == nil {
				firstErr = err
			}
			vals[name] = v
		})
	}
	wg.Wait()
	if firstErr != nil {
		return nil, HealthOut{}, fmt.Errorf("querying Managed Service for Prometheus: %w", firstErr)
	}

	out := HealthOut{
		P50Ms:           round(scale(vals["p50"], 1000), 1),
		P95Ms:           round(scale(vals["p95"], 1000), 1),
		ErrorRate:       round(vals["errorRate"], 4),
		RPS:             round(vals["rps"], 3),
		QueueDepth:      round(vals["queueDepth"], 1),
		KVCacheUsage:    round(vals["kvCache"], 3),
		ReadyReplicas:   d.Status.ReadyReplicas,
		CurrentRevision: k8s.Revision(d.Annotations),
		ServedBy:        t.d.Pod,
	}
	if d.Spec.Replicas != nil {
		out.DesiredReplicas = *d.Spec.Replicas
	}
	out.SLO = SLO{TargetP95Ms: t.d.SLOP95Ms[svc.Name], Status: "unknown"}
	if out.P95Ms != nil && out.SLO.TargetP95Ms > 0 {
		out.SLO.Status = "ok"
		if *out.P95Ms > out.SLO.TargetP95Ms {
			out.SLO.Status = "breach"
		}
	}
	return nil, out, nil
}

func (t *Tools) rollouts(_ context.Context, _ *mcp.CallToolRequest, in RolloutsIn) (*mcp.CallToolResult, RolloutsOut, error) {
	svc, err := k8s.Lookup(in.Service)
	if err != nil {
		return nil, RolloutsOut{}, err
	}
	limit := in.Limit
	if limit == 0 {
		limit = 5
	}
	if limit < 1 || limit > 20 {
		return nil, RolloutsOut{}, fmt.Errorf("limit must be from 1 to 20, got %d", limit)
	}
	d, err := t.d.Cluster.Deployment(svc)
	if err != nil {
		return nil, RolloutsOut{}, fmt.Errorf("reading Deployment %s/%s: %w", svc.Namespace, svc.Name, err)
	}
	rss, err := t.d.Cluster.ReplicaSets(d)
	if err != nil {
		return nil, RolloutsOut{}, err
	}
	out := RolloutsOut{Rollouts: []Rollout{}}
	for _, rs := range rss {
		if len(out.Rollouts) == limit {
			break
		}
		r := Rollout{
			Revision:      k8s.Revision(rs.Annotations),
			ReplicaSet:    rs.Name,
			CreatedAt:     rs.CreationTimestamp.UTC().Format(time.RFC3339),
			ChangeCause:   rs.Annotations[k8s.ChangeCauseAnnotation],
			Args:          []string{},
			Env:           map[string]string{},
			ReadyReplicas: rs.Status.ReadyReplicas,
		}
		if cs := rs.Spec.Template.Spec.Containers; len(cs) > 0 {
			r.Image = cs[0].Image
			r.Args = append(r.Args, cs[0].Args...)
			r.Env = allowlistedEnv(cs[0].Env)
		}
		out.Rollouts = append(out.Rollouts, r)
	}
	return nil, out, nil
}

func (t *Tools) pods(_ context.Context, _ *mcp.CallToolRequest, in PodsIn) (*mcp.CallToolResult, PodsOut, error) {
	svc, err := k8s.Lookup(in.Service)
	if err != nil {
		return nil, PodsOut{}, err
	}
	d, err := t.d.Cluster.Deployment(svc)
	if err != nil {
		return nil, PodsOut{}, fmt.Errorf("reading Deployment %s/%s: %w", svc.Namespace, svc.Name, err)
	}
	pods, revisions, err := t.d.Cluster.Pods(d)
	if err != nil {
		return nil, PodsOut{}, err
	}
	out := PodsOut{Pods: []PodStatus{}}
	for _, p := range pods {
		out.Pods = append(out.Pods, podStatus(p, revisions[p.UID]))
	}
	return nil, out, nil
}

func podStatus(p *corev1.Pod, revision int64) PodStatus {
	ps := PodStatus{
		Name:     p.Name,
		Node:     p.Spec.NodeName,
		Phase:    string(p.Status.Phase),
		Revision: revision,
	}
	if p.DeletionTimestamp != nil {
		ps.Phase = "Terminating"
	}
	for _, c := range p.Status.Conditions {
		if c.Type == corev1.PodReady {
			ps.Ready = c.Status == corev1.ConditionTrue
		}
	}
	var last *corev1.ContainerStateTerminated
	for _, cs := range p.Status.ContainerStatuses {
		ps.Restarts += cs.RestartCount
		for _, term := range []*corev1.ContainerStateTerminated{cs.LastTerminationState.Terminated, cs.State.Terminated} {
			if term != nil && (last == nil || term.FinishedAt.After(last.FinishedAt.Time)) {
				last = term
			}
		}
	}
	if last != nil {
		ps.LastTermination = &Termination{
			Reason:     last.Reason,
			ExitCode:   last.ExitCode,
			FinishedAt: last.FinishedAt.UTC().Format(time.RFC3339),
		}
	}
	return ps
}

func allowlistedEnv(env []corev1.EnvVar) map[string]string {
	out := map[string]string{}
	for _, e := range env {
		if e.ValueFrom == nil && slices.Contains(EnvAllowlist, e.Name) {
			out[e.Name] = e.Value
		}
	}
	return out
}

// mainContainer is the container a set_env applies to: the first one that
// already has the variable, else the first container.
func mainContainer(d *appsv1.Deployment, envName string) int {
	for i, c := range d.Spec.Template.Spec.Containers {
		for _, e := range c.Env {
			if e.Name == envName {
				return i
			}
		}
	}
	return 0
}

// describeEnv shows a variable's value only when it is allowlisted.
func describeEnv(name, value string) string {
	if slices.Contains(EnvAllowlist, name) {
		return value
	}
	return "(hidden)"
}

func joinOr(items []string) string {
	switch len(items) {
	case 0:
		return ""
	case 1:
		return items[0]
	default:
		return strings.Join(items[:len(items)-1], ", ") + " or " + items[len(items)-1]
	}
}
