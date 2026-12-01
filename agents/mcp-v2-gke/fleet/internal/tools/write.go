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
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/equality"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/authz"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/k8s"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/plans"
)

// Plan actions.
const (
	ActionRollback = "rollback"
	ActionScale    = "scale"
	ActionSetEnv   = "set_env"
)

// ApprovalKey is the id of the approval request inside inputRequests.
const ApprovalKey = "approve"

type intRange struct{ min, max int }

// settable lists, per service, the variables set_env may change and their
// allowed values. These are the fleet's fault knobs.
var settable = map[string]map[string]intRange{
	"gemma-serve": {"MAX_NUM_SEQS": {1, 256}},
	"chat-api":    {"CACHE_MAX_ITEMS": {0, 100000}},
	"loadgen":     {"CONCURRENCY": {0, 256}},
}

// maxReplicas caps scale per service: gemma-serve has a single L4.
var maxReplicas = map[string]int32{"gemma-serve": 1, "chat-api": 6, "loadgen": 1}

// PlanIn is the input of create_change_plan.
type PlanIn struct {
	Service        string            `json:"service" jsonschema:"the service: gemma-serve (model server), chat-api or loadgen"`
	Action         string            `json:"action" jsonschema:"rollback, scale or set_env"`
	TargetRevision int64             `json:"target_revision,omitempty" jsonschema:"rollback: the revision to return to; default is the revision before the current one"`
	Replicas       *int32            `json:"replicas,omitempty" jsonschema:"scale: the new replica count"`
	Env            map[string]string `json:"env,omitempty" jsonschema:"set_env: variables to set, as name to value"`
}

// DryRun reports the API server's dry run of the change.
type DryRun struct {
	OK      bool   `json:"ok"`
	Message string `json:"message"`
}

// PlanOut is the output of create_change_plan.
type PlanOut struct {
	PlanID        string   `json:"plan_id" jsonschema:"signed handle for apply_change_plan; empty when the dry run failed"`
	Summary       string   `json:"summary"`
	Diff          []string `json:"diff" jsonschema:"what changes, one line per field"`
	Preconditions []string `json:"preconditions" jsonschema:"conditions checked now and again before applying"`
	DryRun        DryRun   `json:"dry_run"`
	ExpiresAt     string   `json:"expires_at" jsonschema:"RFC 3339; apply_change_plan refuses the plan after this time"`
}

// ApplyIn is the input of apply_change_plan.
type ApplyIn struct {
	PlanID             string `json:"plan_id" jsonschema:"the plan_id from create_change_plan"`
	ApprovalTTLSeconds int    `json:"approval_ttl_seconds,omitempty" jsonschema:"how long the approval request stays valid, in seconds (default 600)"`
}

// ApplyOut is the output of apply_change_plan.
type ApplyOut struct {
	Applied       bool   `json:"applied" jsonschema:"true when the change was applied; false when the approver declined"`
	RevisionAfter int64  `json:"revision_after" jsonschema:"the Deployment's revision after the call"`
	AskedBy       string `json:"asked_by" jsonschema:"the fleet-ops pod that asked for the approval"`
	AppliedBy     string `json:"applied_by" jsonschema:"the fleet-ops pod that applied the change; empty when nothing was applied"`
}

// approvalSchema is the form the approver fills in.
var approvalSchema = map[string]any{
	"type": "object",
	"properties": map[string]any{
		"approved": map[string]any{
			"type":        "boolean",
			"title":       "Approve",
			"description": "Apply this change now",
		},
	},
	"required": []string{"approved"},
}

type patchOp struct {
	Op    string `json:"op"`
	Path  string `json:"path"`
	Value any    `json:"value,omitempty"`
}

// MarshalJSON keeps "value" for ops that need it even when it is zero.
func (o patchOp) MarshalJSON() ([]byte, error) {
	m := map[string]any{"op": o.Op, "path": o.Path}
	if o.Op != "remove" {
		m["value"] = o.Value
	}
	return json.Marshal(m)
}

func (t *Tools) createPlan(ctx context.Context, _ *mcp.CallToolRequest, in PlanIn) (*mcp.CallToolResult, PlanOut, error) {
	svc, err := k8s.Lookup(in.Service)
	if err != nil {
		return nil, PlanOut{}, err
	}
	// Plans are made against the live object, the same one apply checks.
	d, err := t.d.Cluster.LiveDeployment(ctx, svc)
	if err != nil {
		return nil, PlanOut{}, fmt.Errorf("reading Deployment %s/%s: %w", svc.Namespace, svc.Name, err)
	}
	now := t.d.Signer.Now()
	exp := now.Add(t.d.PlanTTL)
	plan := &plans.Plan{
		Service:    svc.Name,
		Namespace:  svc.Namespace,
		Deployment: d.Name,
		Action:     in.Action,
		SpecHash:   k8s.SpecHash(d),
		Generation: d.Generation,
		Revision:   k8s.Revision(d.Annotations),
		PlannedBy:  t.d.Pod,
		Exp:        exp.Unix(),
	}
	preconditions := []string{
		fmt.Sprintf("the Deployment spec still matches this plan (generation %d); checked again before applying", d.Generation),
		"a human approves the change in apply_change_plan",
	}

	var ops []patchOp
	switch in.Action {
	case ActionRollback:
		ops, err = t.rollbackPlan(d, in, plan, &preconditions)
	case ActionScale:
		ops, err = scalePlan(d, in, plan, &preconditions)
	case ActionSetEnv:
		ops, err = setEnvPlan(d, in, plan, &preconditions)
	default:
		err = fmt.Errorf("action must be %s, got %q", joinOr([]string{ActionRollback, ActionScale, ActionSetEnv}), in.Action)
	}
	if err != nil {
		return nil, PlanOut{}, err
	}
	// The generation test makes the apply atomic: the API server refuses the
	// patch if the spec changed between the hash check and the write.
	ops = append([]patchOp{{Op: "test", Path: "/metadata/generation", Value: d.Generation}}, ops...)
	if plan.Patch, err = json.Marshal(ops); err != nil {
		return nil, PlanOut{}, err
	}

	out := PlanOut{
		Summary:       plan.Summary,
		Diff:          plan.Diff,
		Preconditions: preconditions,
		ExpiresAt:     exp.UTC().Format(time.RFC3339),
	}
	if _, err := t.d.Cluster.Patch(ctx, svc, plan.Patch, true); err != nil {
		out.DryRun = DryRun{OK: false, Message: "the API server rejected the change: " + err.Error()}
		t.d.Log.Info("plan rejected by dry run", "service", svc.Name, "action", in.Action, "error", err.Error())
		return nil, out, nil
	}
	out.DryRun = DryRun{OK: true, Message: "the API server accepted the change in a dry run (dryRun=All)"}
	if out.PlanID, err = t.d.Signer.SignPlan(plan); err != nil {
		return nil, PlanOut{}, err
	}
	t.d.Log.Info("plan created", "service", svc.Name, "action", in.Action, "summary", plan.Summary,
		"plan", shortHash(out.PlanID), "expires_at", out.ExpiresAt)
	return nil, out, nil
}

func (t *Tools) rollbackPlan(d *appsv1.Deployment, in PlanIn, plan *plans.Plan, pre *[]string) ([]patchOp, error) {
	rss, err := t.d.Cluster.ReplicaSets(d)
	if err != nil {
		return nil, err
	}
	current := k8s.Revision(d.Annotations)
	target := in.TargetRevision
	if target == 0 {
		for _, rs := range rss { // newest first
			if r := k8s.Revision(rs.Annotations); r < current {
				target = r
				break
			}
		}
		if target == 0 {
			return nil, fmt.Errorf("%s has no revision before %d to roll back to", d.Name, current)
		}
	}
	var rs *appsv1.ReplicaSet
	for _, c := range rss {
		if k8s.Revision(c.Annotations) == target {
			rs = c
		}
	}
	if rs == nil {
		return nil, fmt.Errorf("%s has no revision %d (list_rollouts shows the revisions)", d.Name, target)
	}
	tmpl := rs.Spec.Template.DeepCopy()
	delete(tmpl.Labels, appsv1.DefaultDeploymentUniqueLabelKey)
	if equality.Semantic.DeepEqual(*tmpl, d.Spec.Template) {
		return nil, fmt.Errorf("revision %d already matches the current pod template of %s; nothing to roll back", target, d.Name)
	}
	plan.Summary = fmt.Sprintf("roll back %s from revision %d to the pod template of revision %d", d.Name, current, target)
	plan.Diff = templateDiff(d.Spec.Template, *tmpl)
	*pre = append(*pre, fmt.Sprintf("revision %d (ReplicaSet %s, created %s) still exists", target, rs.Name,
		rs.CreationTimestamp.UTC().Format(time.RFC3339)))
	if d.Spec.Strategy.Type == appsv1.RecreateDeploymentStrategyType {
		*pre = append(*pre, "the Deployment uses the Recreate strategy: the service is down until the new pod is ready")
	}
	return append([]patchOp{{Op: "replace", Path: "/spec/template", Value: tmpl}},
		changeCause(d, fmt.Sprintf("fleet-ops: roll back to revision %d", target))...), nil
}

func scalePlan(d *appsv1.Deployment, in PlanIn, plan *plans.Plan, pre *[]string) ([]patchOp, error) {
	if in.Replicas == nil {
		return nil, errors.New("scale needs replicas")
	}
	n, limit := *in.Replicas, maxReplicas[plan.Service]
	if n < 0 || n > limit {
		return nil, fmt.Errorf("replicas for %s must be from 0 to %d, got %d", plan.Service, limit, n)
	}
	var cur int32 = 1
	if d.Spec.Replicas != nil {
		cur = *d.Spec.Replicas
	}
	plan.Summary = fmt.Sprintf("scale %s from %d to %d replicas", d.Name, cur, n)
	plan.Diff = []string{fmt.Sprintf("replicas: %d -> %d", cur, n)}
	if n == cur {
		plan.Summary += " (no change)"
		plan.Diff = []string{fmt.Sprintf("replicas: %d (unchanged)", cur)}
	}
	*pre = append(*pre, "scaling keeps the current revision")
	return []patchOp{{Op: "replace", Path: "/spec/replicas", Value: n}}, nil
}

func setEnvPlan(d *appsv1.Deployment, in PlanIn, plan *plans.Plan, pre *[]string) ([]patchOp, error) {
	allowed := settable[plan.Service]
	if len(in.Env) == 0 {
		return nil, fmt.Errorf("set_env needs env, for example {%q: \"16\"}", slices.Sorted(maps.Keys(allowed))[0])
	}
	var ops []patchOp
	var changes, parts []string
	for _, name := range slices.Sorted(maps.Keys(in.Env)) {
		value := in.Env[name]
		r, ok := allowed[name]
		if !ok {
			return nil, fmt.Errorf("set_env on %s may change only %s, not %q", plan.Service, joinOr(slices.Sorted(maps.Keys(allowed))), name)
		}
		n, err := strconv.Atoi(value)
		if err != nil || n < r.min || n > r.max || strconv.Itoa(n) != value {
			return nil, fmt.Errorf("%s must be a whole number from %d to %d, got %q", name, r.min, r.max, value)
		}
		ci := mainContainer(d, name)
		c := d.Spec.Template.Spec.Containers[ci]
		ei := slices.IndexFunc(c.Env, func(e corev1.EnvVar) bool { return e.Name == name })
		old := "(unset)"
		switch {
		case ei >= 0 && c.Env[ei].ValueFrom != nil:
			return nil, fmt.Errorf("%s is set from a reference in %s; set_env changes plain values only", name, d.Name)
		case ei >= 0 && c.Env[ei].Value == value:
			return nil, fmt.Errorf("%s is already %s on %s", name, value, d.Name)
		case ei >= 0:
			old = c.Env[ei].Value
			ops = append(ops, patchOp{Op: "replace", Path: fmt.Sprintf("/spec/template/spec/containers/%d/env/%d/value", ci, ei), Value: value})
		case len(c.Env) == 0:
			ops = append(ops, patchOp{Op: "add", Path: fmt.Sprintf("/spec/template/spec/containers/%d/env", ci), Value: []corev1.EnvVar{{Name: name, Value: value}}})
		default:
			ops = append(ops, patchOp{Op: "add", Path: fmt.Sprintf("/spec/template/spec/containers/%d/env/-", ci), Value: corev1.EnvVar{Name: name, Value: value}})
		}
		changes = append(changes, fmt.Sprintf("env %s: %s -> %s", name, old, value))
		parts = append(parts, fmt.Sprintf("%s from %s to %s", name, old, value))
	}
	plan.Summary = fmt.Sprintf("set %s on %s", strings.Join(parts, ", "), d.Name)
	plan.Diff = changes
	*pre = append(*pre, "changing the pod template rolls out a new revision")
	if d.Spec.Strategy.Type == appsv1.RecreateDeploymentStrategyType {
		*pre = append(*pre, "the Deployment uses the Recreate strategy: the service is down until the new pod is ready")
	}
	return append(ops, changeCause(d, "fleet-ops: "+plan.Summary)...), nil
}

// changeCause records why the Deployment changed; the Deployment controller
// copies it to the new ReplicaSet, so list_rollouts shows it.
func changeCause(d *appsv1.Deployment, cause string) []patchOp {
	if d.Annotations == nil {
		return []patchOp{{Op: "add", Path: "/metadata/annotations", Value: map[string]string{k8s.ChangeCauseAnnotation: cause}}}
	}
	return []patchOp{{Op: "add", Path: "/metadata/annotations/kubernetes.io~1change-cause", Value: cause}}
}

// templateDiff describes how a pod template changes, without showing values
// of variables outside EnvAllowlist.
func templateDiff(cur, next corev1.PodTemplateSpec) []string {
	var out []string
	for _, c := range next.Spec.Containers {
		i := slices.IndexFunc(cur.Spec.Containers, func(o corev1.Container) bool { return o.Name == c.Name })
		if i < 0 {
			out = append(out, fmt.Sprintf("container %s: added", c.Name))
			continue
		}
		o := cur.Spec.Containers[i]
		if o.Image != c.Image {
			out = append(out, fmt.Sprintf("image: %s -> %s", o.Image, c.Image))
		}
		if !slices.Equal(o.Command, c.Command) {
			out = append(out, fmt.Sprintf("container %s: command changes", c.Name))
		}
		for _, a := range c.Args {
			if !slices.Contains(o.Args, a) {
				out = append(out, "arg added: "+a)
			}
		}
		for _, a := range o.Args {
			if !slices.Contains(c.Args, a) {
				out = append(out, "arg removed: "+a)
			}
		}
		out = append(out, envDiff(o.Env, c.Env)...)
		if !equality.Semantic.DeepEqual(o.Resources, c.Resources) {
			out = append(out, fmt.Sprintf("container %s: resources change", c.Name))
		}
	}
	for _, o := range cur.Spec.Containers {
		if !slices.ContainsFunc(next.Spec.Containers, func(c corev1.Container) bool { return c.Name == o.Name }) {
			out = append(out, fmt.Sprintf("container %s: removed", o.Name))
		}
	}
	if len(out) == 0 {
		out = append(out, "pod template changes (labels, annotations or other fields)")
	}
	return out
}

func envDiff(cur, next []corev1.EnvVar) []string {
	val := func(e corev1.EnvVar) string {
		if e.ValueFrom != nil {
			return "(from a reference)"
		}
		return describeEnv(e.Name, e.Value)
	}
	old := map[string]corev1.EnvVar{}
	for _, e := range cur {
		old[e.Name] = e
	}
	var out []string
	seen := map[string]bool{}
	for _, e := range next {
		seen[e.Name] = true
		o, ok := old[e.Name]
		switch {
		case !ok:
			out = append(out, fmt.Sprintf("env %s: (unset) -> %s", e.Name, val(e)))
		case !equality.Semantic.DeepEqual(o, e):
			out = append(out, fmt.Sprintf("env %s: %s -> %s", e.Name, val(o), val(e)))
		}
	}
	for _, e := range cur {
		if !seen[e.Name] {
			out = append(out, fmt.Sprintf("env %s: %s -> (unset)", e.Name, val(e)))
		}
	}
	return out
}

func (t *Tools) apply(ctx context.Context, req *mcp.CallToolRequest, in ApplyIn) (*mcp.CallToolResult, ApplyOut, error) {
	plan, err := t.d.Signer.VerifyPlan(in.PlanID)
	if err != nil {
		return nil, ApplyOut{}, handleError("plan_id", err)
	}
	svc, err := k8s.Lookup(plan.Service)
	if err != nil {
		return nil, ApplyOut{}, err
	}
	subject := ""
	if req.Extra != nil {
		subject = authz.Subject(req.Extra.TokenInfo)
	}
	live, err := t.d.Cluster.LiveDeployment(ctx, svc)
	if err != nil {
		return nil, ApplyOut{}, fmt.Errorf("reading Deployment %s/%s: %w", svc.Namespace, svc.Name, err)
	}
	if !plans.SameHash(k8s.SpecHash(live), plan.SpecHash) {
		return nil, ApplyOut{}, fmt.Errorf("%s changed since the plan was made (revision %d then, %d now); create a new plan",
			plan.Deployment, plan.Revision, k8s.Revision(live.Annotations))
	}

	p := req.Params
	if p.RequestState == "" && len(p.InputResponses) == 0 {
		return t.askApproval(in, plan, subject)
	}

	// The retry: any replica can check the state, because it is signed.
	st, err := t.d.Signer.VerifyState(p.RequestState)
	if err != nil {
		return nil, ApplyOut{}, handleError("requestState", err)
	}
	if !plans.SameHash(st.PlanHash, plans.PlanHash(in.PlanID)) {
		return nil, ApplyOut{}, errors.New("requestState belongs to another plan")
	}
	if st.Subject != subject {
		return nil, ApplyOut{}, errors.New("requestState was issued to another caller")
	}
	answer, ok := p.InputResponses[ApprovalKey].(*mcp.ElicitResult)
	if !ok {
		return nil, ApplyOut{}, fmt.Errorf("the retry needs inputResponses[%q] with the approver's answer", ApprovalKey)
	}
	out := ApplyOut{RevisionAfter: k8s.Revision(live.Annotations), AskedBy: st.AskedBy}
	if answer.Action != "accept" || answer.Content["approved"] != true {
		t.d.Log.Info("plan declined", "service", svc.Name, "plan", shortHash(in.PlanID), "action", answer.Action,
			"caller", subject, "asked_by", st.AskedBy)
		return nil, out, nil
	}
	if t.d.Writes == WritesDryRun {
		if _, err := t.d.Cluster.Patch(ctx, svc, plan.Patch, true); err != nil {
			return nil, ApplyOut{}, fmt.Errorf("dry-run apply failed: %w", err)
		}
		t.d.Log.Info("plan approved; writes are in dry-run mode, nothing applied", "service", svc.Name, "plan", shortHash(in.PlanID))
		return nil, out, nil
	}
	patched, err := t.d.Cluster.Patch(ctx, svc, plan.Patch, false)
	if err != nil {
		return nil, ApplyOut{}, fmt.Errorf("applying the plan to %s: %w", plan.Deployment, err)
	}
	after, err := t.d.Cluster.WaitObserved(ctx, svc, patched.Generation, 10*time.Second)
	if err != nil {
		after = patched
	}
	out.Applied, out.AppliedBy, out.RevisionAfter = true, t.d.Pod, k8s.Revision(after.Annotations)
	t.d.Log.Info("plan applied", "service", svc.Name, "summary", plan.Summary, "plan", shortHash(in.PlanID),
		"caller", subject, "asked_by", st.AskedBy, "applied_by", t.d.Pod, "revision_after", out.RevisionAfter)
	return nil, out, nil
}

// askApproval is round one: return an elicitation and a signed requestState
// instead of a result. The SDK sends resultType "input_required".
func (t *Tools) askApproval(in ApplyIn, plan *plans.Plan, subject string) (*mcp.CallToolResult, ApplyOut, error) {
	ttl := t.d.ApprovalTTL
	if in.ApprovalTTLSeconds > 0 {
		ttl = time.Duration(in.ApprovalTTLSeconds) * time.Second
	}
	exp := t.d.Signer.Now().Add(ttl).Unix()
	if exp > plan.Exp {
		exp = plan.Exp
	}
	state, err := t.d.Signer.SignState(&plans.ApprovalState{
		PlanHash: plans.PlanHash(in.PlanID),
		AskedBy:  t.d.Pod,
		Subject:  subject,
		Exp:      exp,
	})
	if err != nil {
		return nil, ApplyOut{}, err
	}
	var msg strings.Builder
	fmt.Fprintf(&msg, "Approve this change? %s.\n", plan.Summary)
	for _, line := range plan.Diff {
		fmt.Fprintf(&msg, "- %s\n", line)
	}
	fmt.Fprintf(&msg, "The request expires at %s.", time.Unix(exp, 0).UTC().Format(time.RFC3339))
	t.d.Log.Info("approval requested", "service", plan.Service, "plan", shortHash(in.PlanID), "caller", subject)
	return &mcp.CallToolResult{
		InputRequests: mcp.InputRequestMap{ApprovalKey: &mcp.ElicitParams{
			Mode:            "form",
			Message:         msg.String(),
			RequestedSchema: approvalSchema,
		}},
		RequestState: state,
	}, ApplyOut{}, nil
}

// handleError turns a handle check failure into a message for the caller.
func handleError(field string, err error) error {
	switch {
	case errors.Is(err, plans.ErrExpired):
		return fmt.Errorf("%s expired; start again with create_change_plan", field)
	case errors.Is(err, plans.ErrSignature):
		return fmt.Errorf("%s is not valid: its signature does not match", field)
	default:
		return fmt.Errorf("%s is not valid", field)
	}
}

func shortHash(handle string) string { return plans.PlanHash(handle)[:12] }
