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
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/auth"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	appsv1 "k8s.io/api/apps/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes/fake"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/fakes"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/k8s"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/plans"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/prom"
)

const agentUser = "system:serviceaccount:agent:sre-agent"

type fixture struct {
	t      *Tools
	cs     *fake.Clientset
	signer *plans.Signer
}

func newFixture(t *testing.T) *fixture {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	cs := fakes.NewClientset()
	cluster := k8s.New(cs, k8s.Namespaces())
	if err := cluster.Start(ctx, 10*time.Second); err != nil {
		t.Fatal(err)
	}
	promSrv := httptest.NewServer(fakes.PromHandler())
	t.Cleanup(promSrv.Close)
	signer, err := plans.NewSigner([]byte("0123456789abcdef0123456789abcdef"))
	if err != nil {
		t.Fatal(err)
	}
	return &fixture{
		t: New(Deps{
			Cluster: cluster,
			Prom:    prom.New(promSrv.URL+"/api/v1/query", promSrv.Client(), 10*time.Second),
			Signer:  signer,
			Pod:     "fleet-ops-write-a",
		}),
		cs:     cs,
		signer: signer,
	}
}

func callReq(subject string, state string, responses mcp.InputResponseMap) *mcp.CallToolRequest {
	return &mcp.CallToolRequest{
		Params: &mcp.CallToolParamsRaw{Name: ToolApplyPlan, RequestState: state, InputResponses: responses},
		Extra:  &mcp.RequestExtra{TokenInfo: &auth.TokenInfo{UserID: subject}},
	}
}

func accept(approved bool) mcp.InputResponseMap {
	return mcp.InputResponseMap{ApprovalKey: &mcp.ElicitResult{Action: "accept", Content: map[string]any{"approved": approved}}}
}

func TestServiceHealth(t *testing.T) {
	f := newFixture(t)
	_, out, err := f.t.health(context.Background(), nil, HealthIn{Service: "gemma-serve"})
	if err != nil {
		t.Fatal(err)
	}
	if out.P95Ms == nil || *out.P95Ms != 9900 || out.P50Ms == nil || *out.P50Ms != 6100 {
		t.Errorf("latency: p50 %v p95 %v", out.P50Ms, out.P95Ms)
	}
	if out.QueueDepth == nil || *out.QueueDepth != 10 || out.KVCacheUsage == nil || *out.KVCacheUsage != 0.31 {
		t.Errorf("queue %v kv %v", out.QueueDepth, out.KVCacheUsage)
	}
	if out.SLO.Status != "breach" || out.SLO.TargetP95Ms != 5000 {
		t.Errorf("slo %+v", out.SLO)
	}
	if out.CurrentRevision != 2 || out.DesiredReplicas != 1 || out.ReadyReplicas != 1 || out.ServedBy != "fleet-ops-write-a" {
		t.Errorf("deployment fields: %+v", out)
	}

	// loadgen's error rate is 0/0 in the fake (NaN): null, not a number. Its
	// queue and KV cache have no query: null too.
	_, out, err = f.t.health(context.Background(), nil, HealthIn{Service: "loadgen", WindowMinutes: 2})
	if err != nil {
		t.Fatal(err)
	}
	if out.ErrorRate != nil || out.QueueDepth != nil || out.KVCacheUsage != nil {
		t.Errorf("want nulls, got error_rate %v queue %v kv %v", out.ErrorRate, out.QueueDepth, out.KVCacheUsage)
	}
	if b, err := json.Marshal(out); err != nil || !strings.Contains(string(b), `"error_rate":null`) {
		t.Errorf("JSON %s, %v", b, err)
	}

	if _, _, err := f.t.health(context.Background(), nil, HealthIn{Service: "nope"}); err == nil {
		t.Error("unknown service accepted")
	}
	if _, _, err := f.t.health(context.Background(), nil, HealthIn{Service: "chat-api", WindowMinutes: 61}); err == nil {
		t.Error("window 61 accepted")
	}
}

// TestHealthQueriesParse renders every get_service_health query and checks it
// the way the real API would. The queries once went through fmt.Sprintf, which
// appended "%!(EXTRA string=30m)" to the ones without a window: Managed Service
// for Prometheus answered HTTP 400 and the tool failed for gemma-serve.
func TestHealthQueriesParse(t *testing.T) {
	for svc, q := range serviceQueries {
		exprs := map[string]string{"p50": q.p50, "p95": q.p95, "rps": q.rps, "errorRate": q.errorRate,
			"queueDepth": q.queueDepth, "kvCache": q.kvCache}
		for name, tmpl := range exprs {
			if tmpl == "" {
				continue
			}
			got := renderQuery(tmpl, "30m")
			if err := fakes.CheckPromQL(got); err != nil {
				t.Errorf("%s %s: %v", svc, name, err)
			}
			if strings.Contains(tmpl, "rate(") && !strings.Contains(got, "[30m]") {
				t.Errorf("%s %s: no [30m] window in %q", svc, name, got)
			}
		}
	}
	if err := fakes.CheckPromQL("sum(vllm:num_requests_waiting)%!(EXTRA string=30m)"); err == nil {
		t.Error("CheckPromQL accepted fmt's EXTRA marker")
	}
	if err := fakes.CheckPromQL(`sum(rate(chat_requests_total{code=~"5.."}[5m]))`); err != nil {
		t.Errorf("CheckPromQL rejected a good query: %v", err)
	}

	// Through the fake API, which answers 400 for a query that doesn't parse.
	f := newFixture(t)
	for _, svc := range []string{"gemma-serve", "chat-api", "loadgen"} {
		if _, _, err := f.t.health(context.Background(), nil, HealthIn{Service: svc, WindowMinutes: 30}); err != nil {
			t.Errorf("%s: %v", svc, err)
		}
	}
}

func TestListRollouts(t *testing.T) {
	f := newFixture(t)
	_, out, err := f.t.rollouts(context.Background(), nil, RolloutsIn{Service: "gemma-serve"})
	if err != nil {
		t.Fatal(err)
	}
	if len(out.Rollouts) != 2 {
		t.Fatalf("want 2 rollouts, got %+v", out.Rollouts)
	}
	newest, oldest := out.Rollouts[0], out.Rollouts[1]
	if newest.Revision != 2 || newest.ChangeCause != "tune batching" || newest.Env["MAX_NUM_SEQS"] != "2" || newest.ReadyReplicas != 1 {
		t.Errorf("newest: %+v", newest)
	}
	if oldest.Revision != 1 || oldest.Env["MAX_NUM_SEQS"] != "16" {
		t.Errorf("oldest: %+v", oldest)
	}
	if _, ok := newest.Env["MODEL_ID"]; ok {
		t.Errorf("env shows a variable outside the allowlist: %v", newest.Env)
	}
	if !slices.Contains(newest.Args, "--max-num-seqs=$(MAX_NUM_SEQS)") {
		t.Errorf("args: %v", newest.Args)
	}
	_, out, _ = f.t.rollouts(context.Background(), nil, RolloutsIn{Service: "gemma-serve", Limit: 1})
	if len(out.Rollouts) != 1 {
		t.Errorf("limit 1: got %d", len(out.Rollouts))
	}
}

func TestPodStatus(t *testing.T) {
	f := newFixture(t)
	_, out, err := f.t.pods(context.Background(), nil, PodsIn{Service: "chat-api"})
	if err != nil {
		t.Fatal(err)
	}
	if len(out.Pods) != 2 {
		t.Fatalf("want 2 pods, got %+v", out.Pods)
	}
	p := out.Pods[1]
	if p.Restarts != 1 || p.LastTermination == nil || p.LastTermination.Reason != "OOMKilled" || p.LastTermination.ExitCode != 137 {
		t.Errorf("restarted pod: %+v", p)
	}
	if out.Pods[0].LastTermination != nil || !out.Pods[0].Ready || out.Pods[0].Revision != 1 || out.Pods[0].Node == "" {
		t.Errorf("healthy pod: %+v", out.Pods[0])
	}
}

func TestCreatePlanValidation(t *testing.T) {
	f := newFixture(t)
	two, five := int32(2), int32(5)
	cases := map[string]PlanIn{
		"unknown action":        {Service: "chat-api", Action: "delete"},
		"scale without count":   {Service: "chat-api", Action: ActionScale},
		"gemma-serve has 1 GPU": {Service: "gemma-serve", Action: ActionScale, Replicas: &two},
		"loadgen max 1":         {Service: "loadgen", Action: ActionScale, Replicas: &five},
		"env not allowlisted":   {Service: "gemma-serve", Action: ActionSetEnv, Env: map[string]string{"MODEL_ID": "x"}},
		"env of another svc":    {Service: "chat-api", Action: ActionSetEnv, Env: map[string]string{"MAX_NUM_SEQS": "16"}},
		"env out of range":      {Service: "gemma-serve", Action: ActionSetEnv, Env: map[string]string{"MAX_NUM_SEQS": "0"}},
		"env not a number":      {Service: "gemma-serve", Action: ActionSetEnv, Env: map[string]string{"MAX_NUM_SEQS": "16; rm"}},
		"env unchanged":         {Service: "gemma-serve", Action: ActionSetEnv, Env: map[string]string{"MAX_NUM_SEQS": "2"}},
		"no such revision":      {Service: "gemma-serve", Action: ActionRollback, TargetRevision: 9},
		"rollback to current":   {Service: "gemma-serve", Action: ActionRollback, TargetRevision: 2},
		"nothing to roll back":  {Service: "chat-api", Action: ActionRollback},
	}
	for name, in := range cases {
		t.Run(name, func(t *testing.T) {
			if _, out, err := f.t.createPlan(context.Background(), nil, in); err == nil {
				t.Errorf("accepted: %+v", out)
			}
		})
	}
}

func TestRollbackPlanAndApply(t *testing.T) {
	f := newFixture(t)
	ctx := context.Background()
	_, plan, err := f.t.createPlan(ctx, nil, PlanIn{Service: "gemma-serve", Action: ActionRollback})
	if err != nil {
		t.Fatal(err)
	}
	if !plan.DryRun.OK || plan.PlanID == "" {
		t.Fatalf("plan: %+v", plan)
	}
	if !slices.Contains(plan.Diff, "env MAX_NUM_SEQS: 2 -> 16") || !strings.Contains(plan.Summary, "revision 1") {
		t.Errorf("plan: %+v", plan)
	}
	// The dry run stored nothing.
	if d := liveDeployment(t, f, "inference", "gemma-serve"); d.Generation != 2 {
		t.Fatalf("dry run changed the Deployment: generation %d", d.Generation)
	}

	// Round one asks for approval.
	res, _, err := f.t.apply(ctx, callReq(agentUser, "", nil), ApplyIn{PlanID: plan.PlanID})
	if err != nil {
		t.Fatal(err)
	}
	ask, ok := res.InputRequests[ApprovalKey].(*mcp.ElicitParams)
	if !ok || !strings.Contains(ask.Message, "MAX_NUM_SEQS: 2 -> 16") || res.RequestState == "" {
		t.Fatalf("round one: %+v", res)
	}
	st, err := f.signer.VerifyState(res.RequestState)
	if err != nil || st.AskedBy != "fleet-ops-write-a" || st.Subject != agentUser || st.PlanHash != plans.PlanHash(plan.PlanID) {
		t.Fatalf("state: %+v %v", st, err)
	}

	// Another replica (same key and cluster) applies it in round two.
	other := *f.t
	other.d.Pod = "fleet-ops-write-b"
	_, out, err := other.apply(ctx, callReq(agentUser, res.RequestState, accept(true)), ApplyIn{PlanID: plan.PlanID})
	if err != nil {
		t.Fatal(err)
	}
	if !out.Applied || out.AskedBy != "fleet-ops-write-a" || out.AppliedBy != "fleet-ops-write-b" || out.RevisionAfter != 3 {
		t.Errorf("round two: %+v", out)
	}
	d := liveDeployment(t, f, "inference", "gemma-serve")
	if v := d.Spec.Template.Spec.Containers[0].Env[1]; v.Name != "MAX_NUM_SEQS" || v.Value != "16" {
		t.Errorf("env after rollback: %+v", v)
	}
	if d.Annotations[k8s.ChangeCauseAnnotation] != "fleet-ops: roll back to revision 1" {
		t.Errorf("change cause: %q", d.Annotations[k8s.ChangeCauseAnnotation])
	}

	// Replaying round two is refused: the Deployment changed since the plan.
	if _, _, err := other.apply(ctx, callReq(agentUser, res.RequestState, accept(true)), ApplyIn{PlanID: plan.PlanID}); err == nil ||
		!strings.Contains(err.Error(), "changed since the plan was made") {
		t.Errorf("replay: %v", err)
	}
}

func TestApplyRefusals(t *testing.T) {
	f := newFixture(t)
	ctx := context.Background()
	_, plan, err := f.t.createPlan(ctx, nil, PlanIn{Service: "gemma-serve", Action: ActionSetEnv, Env: map[string]string{"MAX_NUM_SEQS": "16"}})
	if err != nil || plan.PlanID == "" {
		t.Fatalf("plan: %+v %v", plan, err)
	}
	res, _, err := f.t.apply(ctx, callReq(agentUser, "", nil), ApplyIn{PlanID: plan.PlanID})
	if err != nil {
		t.Fatal(err)
	}
	state := res.RequestState

	// Declined: nothing applied, not an error.
	_, out, err := f.t.apply(ctx, callReq(agentUser, state, accept(false)), ApplyIn{PlanID: plan.PlanID})
	if err != nil || out.Applied || out.AppliedBy != "" {
		t.Errorf("declined: %+v %v", out, err)
	}
	decline := mcp.InputResponseMap{ApprovalKey: &mcp.ElicitResult{Action: "decline"}}
	if _, out, err = f.t.apply(ctx, callReq(agentUser, state, decline), ApplyIn{PlanID: plan.PlanID}); err != nil || out.Applied {
		t.Errorf("declined: %+v %v", out, err)
	}

	cases := map[string]struct {
		req  *mcp.CallToolRequest
		in   ApplyIn
		want string
	}{
		"tampered state": {callReq(agentUser, state[:len(state)-2]+"xx", accept(true)), ApplyIn{PlanID: plan.PlanID}, "requestState is not valid"},
		"tampered plan":  {callReq(agentUser, "", nil), ApplyIn{PlanID: plan.PlanID[:len(plan.PlanID)-2] + "xx"}, "plan_id is not valid"},
		"other caller":   {callReq("system:serviceaccount:agent:stateless-test", state, accept(true)), ApplyIn{PlanID: plan.PlanID}, "issued to another caller"},
		"no answer":      {callReq(agentUser, state, nil), ApplyIn{PlanID: plan.PlanID}, "needs inputResponses"},
		"state as plan":  {callReq(agentUser, "", nil), ApplyIn{PlanID: state}, "plan_id is not valid"},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			_, _, err := f.t.apply(ctx, tc.req, tc.in)
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Errorf("got %v, want %q", err, tc.want)
			}
		})
	}

	// A state for another plan is refused.
	_, plan2, err := f.t.createPlan(ctx, nil, PlanIn{Service: "gemma-serve", Action: ActionSetEnv, Env: map[string]string{"MAX_NUM_SEQS": "8"}})
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := f.t.apply(ctx, callReq(agentUser, state, accept(true)), ApplyIn{PlanID: plan2.PlanID}); err == nil ||
		!strings.Contains(err.Error(), "another plan") {
		t.Errorf("state of another plan: %v", err)
	}

	// Expired: the approval window (1s) and the plan itself (15 min).
	res, _, err = f.t.apply(ctx, callReq(agentUser, "", nil), ApplyIn{PlanID: plan.PlanID, ApprovalTTLSeconds: 1})
	if err != nil {
		t.Fatal(err)
	}
	later := *f.t
	later.d.Signer = f.signer.WithClock(func() time.Time { return time.Now().Add(2 * time.Second) })
	if _, _, err := later.apply(ctx, callReq(agentUser, res.RequestState, accept(true)), ApplyIn{PlanID: plan.PlanID}); err == nil ||
		!strings.Contains(err.Error(), "requestState expired") {
		t.Errorf("expired state: %v", err)
	}
	later.d.Signer = f.signer.WithClock(func() time.Time { return time.Now().Add(16 * time.Minute) })
	if _, _, err := later.apply(ctx, callReq(agentUser, "", nil), ApplyIn{PlanID: plan.PlanID}); err == nil ||
		!strings.Contains(err.Error(), "plan_id expired") {
		t.Errorf("expired plan: %v", err)
	}

	// The Deployment changes before the apply: the plan is refused at round one.
	_, scalePlan, err := f.t.createPlan(ctx, nil, PlanIn{Service: "chat-api", Action: ActionScale, Replicas: ptr(int32(3))})
	if err != nil || !scalePlan.DryRun.OK {
		t.Fatalf("scale plan: %+v %v", scalePlan, err)
	}
	d := liveDeployment(t, f, "apps", "chat-api")
	d.Spec.Replicas = ptr(int32(4))
	if _, err := f.cs.AppsV1().Deployments("apps").Update(ctx, d, metav1.UpdateOptions{}); err != nil {
		t.Fatal(err)
	}
	if _, _, err := f.t.apply(ctx, callReq(agentUser, "", nil), ApplyIn{PlanID: scalePlan.PlanID}); err == nil ||
		!strings.Contains(err.Error(), "changed since the plan was made") {
		t.Errorf("changed Deployment: %v", err)
	}
}

func TestNoOpScalePlan(t *testing.T) {
	f := newFixture(t)
	ctx := context.Background()
	_, plan, err := f.t.createPlan(ctx, nil, PlanIn{Service: "chat-api", Action: ActionScale, Replicas: ptr(int32(2))})
	if err != nil || !plan.DryRun.OK || !strings.Contains(plan.Summary, "no change") {
		t.Fatalf("plan: %+v %v", plan, err)
	}
	res, _, err := f.t.apply(ctx, callReq(agentUser, "", nil), ApplyIn{PlanID: plan.PlanID})
	if err != nil {
		t.Fatal(err)
	}
	_, out, err := f.t.apply(ctx, callReq(agentUser, res.RequestState, accept(true)), ApplyIn{PlanID: plan.PlanID})
	if err != nil || !out.Applied || out.RevisionAfter != 1 {
		t.Errorf("apply: %+v %v", out, err)
	}
	if d := liveDeployment(t, f, "apps", "chat-api"); d.Generation != 1 {
		t.Errorf("a no-op plan changed the generation to %d", d.Generation)
	}
}

func TestDryRunWrites(t *testing.T) {
	f := newFixture(t)
	f.t.d.Writes = WritesDryRun
	ctx := context.Background()
	_, plan, err := f.t.createPlan(ctx, nil, PlanIn{Service: "gemma-serve", Action: ActionRollback})
	if err != nil {
		t.Fatal(err)
	}
	res, _, _ := f.t.apply(ctx, callReq(agentUser, "", nil), ApplyIn{PlanID: plan.PlanID})
	_, out, err := f.t.apply(ctx, callReq(agentUser, res.RequestState, accept(true)), ApplyIn{PlanID: plan.PlanID})
	if err != nil || out.Applied {
		t.Errorf("dry-run writes applied: %+v %v", out, err)
	}
	if d := liveDeployment(t, f, "inference", "gemma-serve"); d.Generation != 2 {
		t.Errorf("dry-run writes changed the Deployment")
	}
}

func liveDeployment(t *testing.T, f *fixture, ns, name string) *appsv1.Deployment {
	t.Helper()
	d, err := f.cs.AppsV1().Deployments(ns).Get(context.Background(), name, metav1.GetOptions{})
	if err != nil {
		t.Fatal(err)
	}
	return d
}
