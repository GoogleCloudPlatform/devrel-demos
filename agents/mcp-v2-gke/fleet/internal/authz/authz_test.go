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

package authz

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/auth"
	authnv1 "k8s.io/api/authentication/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
)

const (
	audience = "fleet-ops-write"
	agent    = "system:serviceaccount:agent:sre-agent"
	tester   = "system:serviceaccount:agent:stateless-test"
)

var allowed = []string{agent, tester}

// fakeTokenReviews answers TokenReview requests the way the API server would
// for a few known tokens.
func fakeTokenReviews() *fake.Clientset {
	cs := fake.NewClientset()
	cs.PrependReactor("create", "tokenreviews", func(action k8stesting.Action) (bool, runtime.Object, error) {
		tr := action.(k8stesting.CreateAction).GetObject().(*authnv1.TokenReview)
		out := tr.DeepCopy()
		switch tr.Spec.Token {
		case "agent-token":
			out.Status = authnv1.TokenReviewStatus{Authenticated: true, User: authnv1.UserInfo{Username: agent}, Audiences: tr.Spec.Audiences}
		case "tester-token":
			out.Status = authnv1.TokenReviewStatus{Authenticated: true, User: authnv1.UserInfo{Username: tester}, Audiences: tr.Spec.Audiences}
		case "sandbox-token":
			out.Status = authnv1.TokenReviewStatus{Authenticated: true, User: authnv1.UserInfo{Username: "system:serviceaccount:sandbox:code-runner"}, Audiences: tr.Spec.Audiences}
		case "api-audience-token":
			// Valid, but issued for the API server, not for fleet-ops.
			out.Status = authnv1.TokenReviewStatus{Authenticated: true, User: authnv1.UserInfo{Username: agent}, Audiences: []string{"https://kubernetes.default.svc"}}
		case "boom":
			return true, nil, errors.New("apiserver unavailable")
		default:
			out.Status = authnv1.TokenReviewStatus{Authenticated: false, Error: "invalid bearer token"}
		}
		return true, out, nil
	})
	return cs
}

func TestRequire(t *testing.T) {
	var logs bytes.Buffer
	log := slog.New(slog.NewTextHandler(&logs, nil))
	var gotSubject string
	inner := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotSubject = Subject(auth.TokenInfoFromContext(r.Context()))
		w.WriteHeader(http.StatusOK)
	})
	h := Require(inner, Verifier(TokenReviewer{Client: fakeTokenReviews()}, audience, allowed, log))

	cases := []struct {
		name   string
		header string
		want   int
		user   string
	}{
		{"agent", "Bearer agent-token", http.StatusOK, agent},
		{"stateless test", "Bearer tester-token", http.StatusOK, tester},
		{"lowercase scheme", "bearer agent-token", http.StatusOK, agent},
		{"no header", "", http.StatusUnauthorized, ""},
		{"basic auth", "Basic YWdlbnQ6cGFzcw==", http.StatusUnauthorized, ""},
		{"unknown token", "Bearer nope", http.StatusUnauthorized, ""},
		{"identity not allowed", "Bearer sandbox-token", http.StatusUnauthorized, ""},
		{"token for another audience", "Bearer api-audience-token", http.StatusUnauthorized, ""},
		{"review API down", "Bearer boom", http.StatusUnauthorized, ""},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			gotSubject = ""
			req := httptest.NewRequest(http.MethodPost, "/mcp", strings.NewReader("{}"))
			if tc.header != "" {
				req.Header.Set("Authorization", tc.header)
			}
			rec := httptest.NewRecorder()
			h.ServeHTTP(rec, req)
			if rec.Code != tc.want {
				t.Fatalf("status %d, want %d (body %q)", rec.Code, tc.want, rec.Body.String())
			}
			if gotSubject != tc.user {
				t.Errorf("subject %q, want %q", gotSubject, tc.user)
			}
		})
	}
	for _, secret := range []string{"agent-token", "tester-token", "sandbox-token", "api-audience-token", "nope"} {
		if strings.Contains(logs.String(), secret) {
			t.Errorf("logs contain the token %q:\n%s", secret, logs.String())
		}
	}
	if !strings.Contains(logs.String(), "caller not allowed") {
		t.Errorf("denials should be logged with a reason:\n%s", logs.String())
	}
}

func TestStaticReviewer(t *testing.T) {
	rev := StaticReviewer{"t1": agent}
	got, err := rev.Review(context.Background(), "t1", audience)
	if err != nil || !got.Authenticated || got.Username != agent {
		t.Errorf("known token: %+v %v", got, err)
	}
	got, _ = rev.Review(context.Background(), "t2", audience)
	if got.Authenticated {
		t.Error("unknown token authenticated")
	}
	v := Verifier(rev, audience, allowed, slog.New(slog.DiscardHandler))
	if _, err := v(context.Background(), "t2", httptest.NewRequest(http.MethodPost, "/", nil)); !IsDenied(err) {
		t.Errorf("unknown token: got %v, want a denial", err)
	}
}
