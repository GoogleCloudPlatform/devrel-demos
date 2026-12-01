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

package proofs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
)

// S1Config configures the approval-across-replicas proof.
type S1Config struct {
	Client  *mcpraw.Client // TokenFile holds the projected token (audience fleet-ops-write)
	Pods    PodControl
	Service string // the no-op plan scales this service to its current replica count
	// Replicas is the service's current replica count; 0 asks get_service_health.
	Replicas int
	// OtherAudienceToken, if set, is a valid token issued for another audience;
	// fleet-ops must refuse it.
	OtherAudienceToken string
	ExpirySeconds      int           // approval_ttl_seconds for the expiry check
	WaitGone           time.Duration // how long to wait for the deleted pod to disappear
	RetryFor           time.Duration // how long round two may retry while the Gateway's endpoints update
	Out                io.Writer
	Sleep              func(time.Duration) // time.Sleep unless a test replaces it
}

// S1Result is the summary line.
type S1Result struct {
	Test                 string `json:"test"`
	Pass                 bool   `json:"pass"`
	Protocol             string `json:"protocol"`
	Service              string `json:"service"`
	PlanSummary          string `json:"plan_summary"`
	AskedBy              string `json:"asked_by"`
	DeletedPod           string `json:"deleted_pod"`
	AppliedBy            string `json:"applied_by"`
	ServedRoundTwo       string `json:"served_round_two"`
	RoundTwoAttempts     int    `json:"round_two_attempts"`
	Applied              bool   `json:"applied"`
	NoTokenRefused       bool   `json:"no_token_refused"`
	OtherAudienceRefused *bool  `json:"other_audience_refused,omitempty"`
	TamperedStateRefused bool   `json:"tampered_state_refused"`
	TamperedPlanRefused  bool   `json:"tampered_plan_refused"`
	ExpiredStateRefused  bool   `json:"expired_state_refused"`
	SessionHeadersSeen   int    `json:"session_headers_seen"`
	Failure              string `json:"failure,omitempty"`
}

var approve = map[string]any{"approve": map[string]any{"action": "accept", "content": map[string]any{"approved": true}}}

// S1 runs the proof. It pins the sessionless protocol on purpose: the point
// is that round two needs nothing from the replica that served round one.
func S1(ctx context.Context, cfg S1Config) (S1Result, error) {
	res := S1Result{Test: "s1", Protocol: mcpraw.ProtocolVersion, Service: cfg.Service}
	if cfg.Sleep == nil {
		cfg.Sleep = time.Sleep
	}
	step := func(name string, v map[string]any) {
		v["step"] = name
		emit(cfg.Out, v)
	}
	fail := func(format string, args ...any) (S1Result, error) {
		res.Failure = fmt.Sprintf(format, args...)
		emit(cfg.Out, res)
		return res, errors.New(res.Failure)
	}
	c := cfg.Client
	watch := func(r *mcpraw.Response) *mcpraw.Response {
		if r != nil && r.SessionID != "" {
			res.SessionHeadersSeen++
		}
		return r
	}

	// 1. The current replica count, for a plan that changes nothing.
	replicas := cfg.Replicas
	if replicas <= 0 {
		r, err := c.CallTool(ctx, "get_service_health", map[string]any{"service": cfg.Service}, nil, "", mcpraw.Options{})
		if err != nil {
			return fail("get_service_health: %v", err)
		}
		var h struct {
			DesiredReplicas int `json:"desired_replicas"`
		}
		if err := structured(watch(r), &h); err != nil {
			return fail("get_service_health: %v", err)
		}
		replicas = h.DesiredReplicas
	}

	// 2. Write calls without a valid token get HTTP 401.
	noTok, err := c.CallTool(ctx, "create_change_plan", map[string]any{"service": cfg.Service, "action": "scale", "replicas": replicas}, nil, "", mcpraw.Options{})
	if err != nil {
		return fail("create_change_plan without a token: %v", err)
	}
	res.NoTokenRefused = watch(noTok).Status == http.StatusUnauthorized
	step("write without a token", map[string]any{"status": noTok.Status, "served_by": noTok.ServedBy})
	if cfg.OtherAudienceToken != "" {
		r, err := c.CallTool(ctx, "create_change_plan", map[string]any{"service": cfg.Service, "action": "scale", "replicas": replicas}, nil, "",
			mcpraw.Options{Header: map[string]string{"Authorization": "Bearer " + cfg.OtherAudienceToken}})
		if err != nil {
			return fail("create_change_plan with a token for another audience: %v", err)
		}
		refused := watch(r).Status == http.StatusUnauthorized
		res.OtherAudienceRefused = &refused
		step("write with a token for another audience", map[string]any{"status": r.Status, "served_by": r.ServedBy})
	}

	// 3. The no-op plan.
	r, err := c.CallTool(ctx, "create_change_plan", map[string]any{"service": cfg.Service, "action": "scale", "replicas": replicas}, nil, "", mcpraw.Options{Auth: true})
	if err != nil {
		return fail("create_change_plan: %v", err)
	}
	var plan struct {
		PlanID  string `json:"plan_id"`
		Summary string `json:"summary"`
		DryRun  struct {
			OK      bool   `json:"ok"`
			Message string `json:"message"`
		} `json:"dry_run"`
	}
	if err := structured(watch(r), &plan); err != nil {
		return fail("create_change_plan: %v", err)
	}
	if plan.PlanID == "" || !plan.DryRun.OK {
		return fail("create_change_plan: no plan (dry run: %s)", plan.DryRun.Message)
	}
	res.PlanSummary = plan.Summary
	step("plan", map[string]any{"summary": plan.Summary, "served_by": r.ServedBy})
	args := map[string]any{"plan_id": plan.PlanID}

	// 4. A tampered requestState and a tampered plan_id are refused.
	_, state, _, err := roundOne(ctx, c, args)
	if err != nil {
		return fail("round one (tamper check): %v", err)
	}
	r, err = c.CallTool(ctx, "apply_change_plan", args, approve, tamper(state), mcpraw.Options{Auth: true})
	if err != nil {
		return fail("tampered state: %v", err)
	}
	res.TamperedStateRefused = refusedWith(watch(r), "requestState is not valid")
	step("tampered requestState", map[string]any{"refused": res.TamperedStateRefused, "message": toolText(r)})
	r, err = c.CallTool(ctx, "apply_change_plan", map[string]any{"plan_id": tamper(plan.PlanID)}, nil, "", mcpraw.Options{Auth: true})
	if err != nil {
		return fail("tampered plan_id: %v", err)
	}
	res.TamperedPlanRefused = refusedWith(watch(r), "plan_id is not valid")
	step("tampered plan_id", map[string]any{"refused": res.TamperedPlanRefused, "message": toolText(r)})

	// 5. An expired requestState is refused.
	expiry := max(cfg.ExpirySeconds, 1)
	_, short, _, err := roundOne(ctx, c, map[string]any{"plan_id": plan.PlanID, "approval_ttl_seconds": expiry})
	if err != nil {
		return fail("round one (expiry check): %v", err)
	}
	cfg.Sleep(time.Duration(expiry)*time.Second + 1500*time.Millisecond)
	r, err = c.CallTool(ctx, "apply_change_plan", map[string]any{"plan_id": plan.PlanID, "approval_ttl_seconds": expiry}, approve, short, mcpraw.Options{Auth: true})
	if err != nil {
		return fail("expired state: %v", err)
	}
	res.ExpiredStateRefused = refusedWith(watch(r), "requestState expired")
	step("expired requestState", map[string]any{"refused": res.ExpiredStateRefused, "message": toolText(r)})

	// 6. Round one on pod A, delete pod A, round two on another pod.
	askedBy, state, r1, err := roundOne(ctx, c, args)
	if err != nil {
		return fail("round one: %v", err)
	}
	watch(r1)
	res.AskedBy = askedBy
	step("round one", map[string]any{"result_type": "input_required", "served_by": askedBy})
	if askedBy == "" {
		return fail("round one: no X-Served-By header")
	}
	if err := cfg.Pods.Delete(ctx, askedBy); err != nil {
		return fail("deleting %s: %v", askedBy, err)
	}
	res.DeletedPod = askedBy
	deadline := time.Now().Add(cfg.WaitGone)
	for {
		gone, err := cfg.Pods.Gone(ctx, askedBy)
		if err != nil {
			return fail("watching %s: %v", askedBy, err)
		}
		if gone {
			break
		}
		if time.Now().After(deadline) {
			return fail("%s still exists after %s", askedBy, cfg.WaitGone)
		}
		cfg.Sleep(2 * time.Second)
	}
	step("pod deleted", map[string]any{"pod": askedBy})

	retryUntil := time.Now().Add(cfg.RetryFor)
	var r2 *mcpraw.Response
	for {
		res.RoundTwoAttempts++
		r2, err = c.CallTool(ctx, "apply_change_plan", args, approve, state, mcpraw.Options{Auth: true})
		// Calls sent while the Gateway's endpoints update can fail; a stateless
		// retry is safe, so try again on transport errors and 5xx.
		if err == nil && r2.Status < 500 {
			break
		}
		if time.Now().After(retryUntil) {
			if err != nil {
				return fail("round two: %v", err)
			}
			return fail("round two: %s", r2.Describe())
		}
		cfg.Sleep(2 * time.Second)
	}
	var applied struct {
		Applied   bool   `json:"applied"`
		AskedBy   string `json:"asked_by"`
		AppliedBy string `json:"applied_by"`
	}
	if err := structured(watch(r2), &applied); err != nil {
		return fail("round two: %v", err)
	}
	res.ServedRoundTwo, res.AppliedBy, res.Applied = r2.ServedBy, applied.AppliedBy, applied.Applied
	step("round two", map[string]any{"applied": applied.Applied, "asked_by": applied.AskedBy, "applied_by": applied.AppliedBy,
		"served_by": r2.ServedBy, "attempts": res.RoundTwoAttempts})

	var problems []string
	check := func(ok bool, what string) {
		if !ok {
			problems = append(problems, what)
		}
	}
	check(res.NoTokenRefused, "a write without a token was not refused with 401")
	check(res.OtherAudienceRefused == nil || *res.OtherAudienceRefused, "a token for another audience was not refused with 401")
	check(res.TamperedStateRefused, "a tampered requestState was not refused")
	check(res.TamperedPlanRefused, "a tampered plan_id was not refused")
	check(res.ExpiredStateRefused, "an expired requestState was not refused")
	check(applied.Applied, "round two did not apply the plan")
	check(applied.AskedBy == askedBy, fmt.Sprintf("asked_by is %q, want %q", applied.AskedBy, askedBy))
	check(applied.AppliedBy != "" && applied.AppliedBy != askedBy, "round two was applied by the deleted pod")
	check(r2.ServedBy != askedBy, "round two was served by the deleted pod")
	check(res.SessionHeadersSeen == 0, "a response carried Mcp-Session-Id")
	if len(problems) > 0 {
		return fail("%s", strings.Join(problems, "; "))
	}
	res.Pass = true
	emit(cfg.Out, res)
	return res, nil
}

// roundOne calls apply_change_plan without answers and expects an approval
// request. It returns the replica that asked and the requestState.
func roundOne(ctx context.Context, c *mcpraw.Client, args map[string]any) (string, string, *mcpraw.Response, error) {
	r, err := c.CallTool(ctx, "apply_change_plan", args, nil, "", mcpraw.Options{Auth: true})
	if err != nil {
		return "", "", nil, err
	}
	res, err := mcpraw.DecodeTool(r)
	if err != nil {
		return "", "", r, err
	}
	if res.IsError {
		return "", "", r, fmt.Errorf("tool error: %s", res.Text())
	}
	if res.ResultType != "input_required" || res.RequestState == "" {
		return "", "", r, fmt.Errorf("want resultType input_required with a requestState, got %q", res.ResultType)
	}
	var ask struct {
		Method string `json:"method"`
	}
	if err := json.Unmarshal(res.InputRequests["approve"], &ask); err != nil || ask.Method != "elicitation/create" {
		return "", "", r, fmt.Errorf("want an elicitation in inputRequests.approve, got %s", res.InputRequests["approve"])
	}
	return r.ServedBy, res.RequestState, r, nil
}

func structured(r *mcpraw.Response, v any) error {
	res, err := mcpraw.DecodeTool(r)
	if err != nil {
		return err
	}
	if res.IsError {
		return fmt.Errorf("tool error: %s", res.Text())
	}
	if len(res.StructuredContent) == 0 {
		return errors.New("no structuredContent")
	}
	return json.Unmarshal(res.StructuredContent, v)
}

// refusedWith reports whether the call ended in a tool error that says why.
func refusedWith(r *mcpraw.Response, why string) bool {
	res, err := mcpraw.DecodeTool(r)
	return err == nil && res.IsError && strings.Contains(res.Text(), why)
}

func toolText(r *mcpraw.Response) string {
	res, err := mcpraw.DecodeTool(r)
	if err != nil {
		return r.Describe()
	}
	return res.Text()
}

// tamper changes one character in the middle of the signature (the part after
// the last "."), so the decoded signature differs.
func tamper(handle string) string {
	dot := strings.LastIndexByte(handle, '.')
	i := dot + (len(handle)-dot)/2
	if dot < 0 || i <= dot || i >= len(handle) {
		return handle + "x"
	}
	repl := byte('A')
	if handle[i] == 'A' {
		repl = 'B'
	}
	return handle[:i] + string(repl) + handle[i+1:]
}
