// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     https://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package main

import (
	"bytes"
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	ateapi "go.ate.dev/substrate/api/ateapi/v1"
	"golang.org/x/oauth2"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

type fakeControlClient struct {
	ateapi.ControlClient
	createdActors int
	createdEgress int
	suspendModes  []ateapi.DurabilityMode
	suspendCh     chan ateapi.DurabilityMode
	alreadyExists bool
}

func (f *fakeControlClient) CreateActor(_ context.Context, _ *ateapi.CreateActorRequest, _ ...grpc.CallOption) (*ateapi.Actor, error) {
	f.createdActors++
	if f.alreadyExists {
		return nil, status.Error(codes.AlreadyExists, "exists")
	}
	return &ateapi.Actor{}, nil
}

func (f *fakeControlClient) CreateActorEgressPolicy(_ context.Context, _ *ateapi.CreateActorEgressPolicyRequest, _ ...grpc.CallOption) (*ateapi.EgressPolicy, error) {
	f.createdEgress++
	if f.alreadyExists {
		return nil, status.Error(codes.AlreadyExists, "exists")
	}
	return &ateapi.EgressPolicy{}, nil
}

func (f *fakeControlClient) SuspendActor(ctx context.Context, in *ateapi.SuspendActorRequest, _ ...grpc.CallOption) (*ateapi.SuspendActorResponse, error) {
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	mode := in.GetOptions().GetMode()
	f.suspendModes = append(f.suspendModes, mode)
	if f.suspendCh != nil {
		f.suspendCh <- mode
	}
	return &ateapi.SuspendActorResponse{}, nil
}

func TestActivityTrackerIdleWindow(t *testing.T) {
	tr := NewActivityTracker()
	now := time.Date(2026, 12, 1, 12, 0, 0, 0, time.UTC)
	tr.nowFunc = func() time.Time { return now }

	tr.Begin("session-1")
	now = now.Add(20 * time.Second)
	if idle := tr.IdleActors(5 * time.Second); len(idle) != 0 {
		t.Fatalf("expected 0 idle while in-flight, got %v", idle)
	}

	tr.End("session-1")
	now = now.Add(6 * time.Second)
	idle := tr.IdleActors(5 * time.Second)
	if len(idle) != 1 || idle[0] != "session-1" {
		t.Fatalf("expected [session-1] idle, got %v", idle)
	}
}

func TestEnsureActorIdempotentAndDrainTriggersSyncSuspend(t *testing.T) {
	fake := &fakeControlClient{alreadyExists: true, suspendCh: make(chan ateapi.DurabilityMode, 1)}
	cfg := GatewayConfig{
		Atespace:      "adk-substrate",
		TemplateName:  "adk-coder-v1",
		GatewayHost:   "agent-gateway.adk-substrate.svc.cluster.local",
		GenAIProject:  "example-project",
		GenAILocation: "global",
	}
	gw := &Gateway{
		cfg:         cfg,
		ctrl:        fake,
		tracker:     NewActivityTracker(),
		egressRules: buildDefaultEgressRules(cfg),
	}

	if len(gw.egressRules) != 1 || gw.egressRules[0].Http == nil {
		t.Fatalf("expected single gateway-only HTTP egress rule, got %+v", gw.egressRules)
	}

	if err := gw.EnsureActor(context.Background(), "session-42"); err != nil {
		t.Fatalf("EnsureActor should treat AlreadyExists as idempotent: %v", err)
	}
	if fake.createdActors != 1 || fake.createdEgress != 1 {
		t.Fatalf("unexpected RPC counts: actors=%d egress=%d", fake.createdActors, fake.createdEgress)
	}

	// Cancel the inbound HTTP request context immediately after ServeHTTP to prove
	// /internal/drain runs SuspendActor on a detached context.
	reqCtx, cancelReq := context.WithCancel(context.Background())
	req := httptest.NewRequest(http.MethodPost, "/internal/drain", bytes.NewBufferString(`{"atespace":"adk-substrate","actor":"session-42"}`)).WithContext(reqCtx)
	rec := httptest.NewRecorder()
	gw.Handler().ServeHTTP(rec, req)
	cancelReq()
	if rec.Code != http.StatusAccepted {
		t.Fatalf("expected 202 from /internal/drain, got %d: %s", rec.Code, rec.Body.String())
	}
	select {
	case mode := <-fake.suspendCh:
		if mode != ateapi.DurabilityMode_DURABILITY_MODE_SYNCHRONOUS {
			t.Fatalf("expected SYNCHRONOUS suspend on drain, got %v", mode)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for detached drain SuspendActor")
	}
}

func TestGenAIProxyAllowlistAndADCInjection(t *testing.T) {
	var gotAuth, gotAPIKey, gotPath string
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotAuth = r.Header.Get("Authorization")
		gotAPIKey = r.Header.Get("x-goog-api-key")
		gotPath = r.URL.Path
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"candidates":[]}`))
	}))
	defer upstream.Close()

	cfg := GatewayConfig{
		GenAIProject:         "example-project",
		GenAILocation:        "global",
		GenAIUpstreamBaseURL: upstream.URL,
	}
	gw := &Gateway{
		cfg:         cfg,
		genaiTokens: oauth2.StaticTokenSource(&oauth2.Token{AccessToken: "adc-token-123"}),
		genaiPathRe: buildGenAIPathAllowlist(cfg.GenAIProject, cfg.GenAILocation),
	}

	// 1. Allowed generateContent request succeeds and replaces auth header with ADC token.
	okPath := "/genai/v1beta1/projects/example-project/locations/global/publishers/google/models/gemini-4-hydrogen:generateContent"
	req := httptest.NewRequest(http.MethodPost, okPath, bytes.NewBufferString(`{"contents":[]}`))
	req.Header.Set("Authorization", "Bearer actor-jwt-from-atenet")
	req.Header.Set("x-goog-api-key", "should-be-stripped")
	rec := httptest.NewRecorder()
	gw.Handler().ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 for allowed Gemini platform path, got %d: %s", rec.Code, rec.Body.String())
	}
	if gotAuth != "Bearer adc-token-123" {
		t.Fatalf("expected ADC bearer token upstream, got %q", gotAuth)
	}
	if gotAPIKey != "" {
		t.Fatalf("expected x-goog-api-key stripped, got %q", gotAPIKey)
	}
	if gotPath != "/v1beta1/projects/example-project/locations/global/publishers/google/models/gemini-4-hydrogen:generateContent" {
		t.Fatalf("unexpected upstream path: %q", gotPath)
	}

	// 2. Disallowed project or admin path returns 403 Forbidden.
	for _, bad := range []string{
		"/genai/v1beta1/projects/other-project/locations/global/publishers/google/models/gemini-4-hydrogen:generateContent",
		"/genai/v1/projects/example-project/locations/global/endpoints",
	} {
		badReq := httptest.NewRequest(http.MethodPost, bad, bytes.NewBufferString(`{}`))
		badRec := httptest.NewRecorder()
		gw.Handler().ServeHTTP(badRec, badReq)
		if badRec.Code != http.StatusForbidden {
			t.Fatalf("expected 403 for %s, got %d", bad, badRec.Code)
		}
	}
}

func TestStatusRecorderDistinguishesV101StillResumingFromNoRoom(t *testing.T) {
	// v1.0.1 (#3361): "503 actor <ref> is still resuming, retry" must stay tracked.
	rec1 := httptest.NewRecorder()
	sr1 := &statusRecorder{ResponseWriter: rec1, status: http.StatusOK}
	sr1.WriteHeader(http.StatusServiceUnavailable)
	_, _ = sr1.Write([]byte("actor bench-substrate/s0001 is still resuming, retry"))
	if sr1.shouldForgetOnError() {
		t.Fatalf("expected v1.0.1 'still resuming' 503 to remain tracked")
	}

	// Capacity rejection ("no worker has room") never woke the Actor -> Forget().
	rec2 := httptest.NewRecorder()
	sr2 := &statusRecorder{ResponseWriter: rec2, status: http.StatusOK}
	sr2.WriteHeader(http.StatusServiceUnavailable)
	_, _ = sr2.Write([]byte("actor bench-substrate/s0002 unavailable: no worker has room for the actor"))
	if !sr2.shouldForgetOnError() {
		t.Fatalf("expected 'no worker has room' 503 to trigger Forget()")
	}
}
