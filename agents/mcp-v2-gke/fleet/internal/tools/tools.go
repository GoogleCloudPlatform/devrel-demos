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

// Package tools defines the fleet-ops MCP tools. The Go input and output
// structs become each tool's inputSchema and outputSchema.
//
// Read tools (any mode): get_service_health, list_rollouts, get_pod_status.
// Write tools (write mode only): create_change_plan, apply_change_plan.
package tools

import (
	"fmt"
	"log/slog"
	"math"
	"time"

	"github.com/google/jsonschema-go/jsonschema"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/k8s"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/plans"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/prom"
)

// Write modes for apply_change_plan.
const (
	WritesLive   = "live"
	WritesDryRun = "dry-run" // for debugging: approvals work, the final patch is a dry run
)

// Deps are what the tools need.
type Deps struct {
	Cluster     *k8s.Cluster
	Prom        *prom.Client
	Signer      *plans.Signer // write mode only
	Pod         string        // this pod's name, reported as served_by, asked_by and applied_by
	Log         *slog.Logger
	Writes      string             // WritesLive or WritesDryRun
	PlanTTL     time.Duration      // how long a plan_id stays valid
	ApprovalTTL time.Duration      // default lifetime of an approval request
	SLOP95Ms    map[string]float64 // p95 objective per service, in milliseconds
}

// Tools implements the tool handlers.
type Tools struct {
	d Deps
}

// New returns the tools for d, filling in defaults.
func New(d Deps) *Tools {
	if d.Log == nil {
		d.Log = slog.New(slog.DiscardHandler)
	}
	if d.Writes == "" {
		d.Writes = WritesLive
	}
	if d.PlanTTL <= 0 {
		d.PlanTTL = 15 * time.Minute
	}
	if d.ApprovalTTL <= 0 {
		d.ApprovalTTL = 10 * time.Minute
	}
	if d.SLOP95Ms == nil {
		d.SLOP95Ms = DefaultSLOP95Ms()
	}
	return &Tools{d: d}
}

// DefaultSLOP95Ms are the p95 objectives: comfortably above the baseline at
// the sample's load, and well below what fault state B produces.
func DefaultSLOP95Ms() map[string]float64 {
	return map[string]float64{"gemma-serve": 5000, "chat-api": 5000, "loadgen": 5000}
}

// Tool names.
const (
	ToolServiceHealth = "get_service_health"
	ToolListRollouts  = "list_rollouts"
	ToolPodStatus     = "get_pod_status"
	ToolCreatePlan    = "create_change_plan"
	ToolApplyPlan     = "apply_change_plan"
)

// ReadToolNames and WriteToolNames list the tools each mode adds.
var (
	ReadToolNames  = []string{ToolServiceHealth, ToolListRollouts, ToolPodStatus}
	WriteToolNames = []string{ToolCreatePlan, ToolApplyPlan}
)

// RegisterRead adds the read tools to s.
func (t *Tools) RegisterRead(s *mcp.Server) {
	readOnly := func(title string) *mcp.ToolAnnotations {
		return &mcp.ToolAnnotations{Title: title, ReadOnlyHint: true, IdempotentHint: true, OpenWorldHint: ptr(false)}
	}
	mcp.AddTool(s, &mcp.Tool{
		Name: ToolServiceHealth,
		Description: "Current health of one service: latency percentiles, error rate, request rate, " +
			"model server queue depth and KV cache usage (gemma-serve), replicas, the current revision " +
			"and whether p95 meets its objective. Metrics come from Managed Service for Prometheus; " +
			"a value is null when there is no data for the window.",
		Annotations: readOnly("Service health"),
		InputSchema: inputSchema[HealthIn](func(s *jsonschema.Schema) {
			serviceEnum(s)
			bounds(s, "window_minutes", 1, 60, "5")
		}),
	}, t.health)
	mcp.AddTool(s, &mcp.Tool{
		Name: ToolListRollouts,
		Description: "Recent revisions of one service, newest first: ReplicaSet, creation time, change cause, " +
			"image, container args, tuning environment variables and ready replicas. Use it to see what " +
			"changed between revisions.",
		Annotations: readOnly("List rollouts"),
		InputSchema: inputSchema[RolloutsIn](func(s *jsonschema.Schema) {
			serviceEnum(s)
			bounds(s, "limit", 1, 20, "5")
		}),
	}, t.rollouts)
	mcp.AddTool(s, &mcp.Tool{
		Name: ToolPodStatus,
		Description: "Pods of one service: node, phase, readiness, restarts, the last container " +
			"termination (reason such as OOMKilled, exit code, time) and the revision each pod runs.",
		Annotations: readOnly("Pod status"),
		InputSchema: inputSchema[PodsIn](serviceEnum),
	}, t.pods)
}

// RegisterWrite adds the write tools to s. It needs Deps.Signer.
func (t *Tools) RegisterWrite(s *mcp.Server) {
	if t.d.Signer == nil {
		panic("tools: RegisterWrite needs a signer")
	}
	mcp.AddTool(s, &mcp.Tool{
		Name: ToolCreatePlan,
		Description: "Propose a change to one service without applying it. Actions: rollback (to " +
			"target_revision, default the previous revision), scale (to replicas) and set_env (allowlisted " +
			"tuning variables only: MAX_NUM_SEQS on gemma-serve, CACHE_MAX_ITEMS on chat-api, CONCURRENCY " +
			"on loadgen). The API server validates the change with a dry run. Returns a signed plan_id, " +
			"valid for 15 minutes, that apply_change_plan takes.",
		Annotations: &mcp.ToolAnnotations{
			Title: "Create change plan", ReadOnlyHint: false, IdempotentHint: true,
			DestructiveHint: ptr(false), OpenWorldHint: ptr(false),
		},
		InputSchema: inputSchema[PlanIn](func(s *jsonschema.Schema) {
			serviceEnum(s)
			s.Properties["action"].Enum = []any{ActionRollback, ActionScale, ActionSetEnv}
			bounds(s, "target_revision", 1, math.MaxInt32, "")
			bounds(s, "replicas", 0, 10, "")
			s.Properties["env"].MaxProperties = ptr(3)
		}),
	}, t.createPlan)
	mcp.AddTool(s, &mcp.Tool{
		Name: ToolApplyPlan,
		Description: "Apply a plan from create_change_plan. A human must approve it first: the first call " +
			"returns an approval request (input_required) and the retry with the answer applies the plan. " +
			"Refuses plans that expired or whose Deployment changed since the plan was made.",
		Annotations: &mcp.ToolAnnotations{
			Title: "Apply change plan", ReadOnlyHint: false, IdempotentHint: false,
			DestructiveHint: ptr(true), OpenWorldHint: ptr(false),
		},
		InputSchema: inputSchema[ApplyIn](func(s *jsonschema.Schema) {
			s.Properties["plan_id"].MaxLength = ptr(plans.MaxHandleBytes)
			bounds(s, "approval_ttl_seconds", 1, 900, "")
		}),
	}, t.apply)
}

// inputSchema infers the schema of T and lets edit add enums and bounds.
func inputSchema[T any](edit func(*jsonschema.Schema)) *jsonschema.Schema {
	s, err := jsonschema.For[T](nil)
	if err != nil {
		panic(fmt.Sprintf("tools: schema for %T: %v", *new(T), err))
	}
	if edit != nil {
		edit(s)
	}
	return s
}

func serviceEnum(s *jsonschema.Schema) {
	names := k8s.ServiceNames()
	enum := make([]any, len(names))
	for i, n := range names {
		enum[i] = n
	}
	s.Properties["service"].Enum = enum
}

func bounds(s *jsonschema.Schema, prop string, min, max float64, def string) {
	p := s.Properties[prop]
	p.Minimum, p.Maximum = ptr(min), ptr(max)
	if def != "" {
		p.Default = []byte(def)
	}
}

func ptr[T any](v T) *T { return &v }

// round keeps a few significant decimals so tool results stay short.
func round(v *float64, places int) *float64 {
	if v == nil {
		return nil
	}
	p := math.Pow(10, float64(places))
	r := math.Round(*v*p) / p
	return &r
}

func scale(v *float64, factor float64) *float64 {
	if v == nil {
		return nil
	}
	r := *v * factor
	return &r
}
