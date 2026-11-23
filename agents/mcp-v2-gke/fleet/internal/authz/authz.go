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

// Package authz admits callers to the fleet-ops write backend. A caller sends a
// projected Kubernetes service account token; the TokenReview API checks it for
// one audience, and only an allowlisted identity gets through. Everything else
// gets HTTP 401. Tokens are never logged.
package authz

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"slices"

	"github.com/modelcontextprotocol/go-sdk/auth"
	authnv1 "k8s.io/api/authentication/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"
)

// Review is what a token reviewer found out about a token.
type Review struct {
	Authenticated bool
	Username      string
	Audiences     []string
}

// Reviewer checks a bearer token for an audience.
type Reviewer interface {
	Review(ctx context.Context, token, audience string) (Review, error)
}

// TokenReviewer asks the Kubernetes TokenReview API. The service account that
// fleet-ops runs as needs the system:auth-delegator cluster role.
type TokenReviewer struct {
	Client kubernetes.Interface
}

// Review implements Reviewer.
func (r TokenReviewer) Review(ctx context.Context, token, audience string) (Review, error) {
	tr, err := r.Client.AuthenticationV1().TokenReviews().Create(ctx, &authnv1.TokenReview{
		Spec: authnv1.TokenReviewSpec{Token: token, Audiences: []string{audience}},
	}, metav1.CreateOptions{})
	if err != nil {
		return Review{}, err
	}
	return Review{
		Authenticated: tr.Status.Authenticated,
		Username:      tr.Status.User.Username,
		Audiences:     tr.Status.Audiences,
	}, nil
}

// StaticReviewer maps fixed tokens to usernames. It is for tests and the local
// fake backend only; production uses TokenReviewer.
type StaticReviewer map[string]string

// Review implements Reviewer: a known token is valid for any audience.
func (s StaticReviewer) Review(_ context.Context, token, audience string) (Review, error) {
	user, ok := s[token]
	if !ok {
		return Review{}, nil
	}
	return Review{Authenticated: true, Username: user, Audiences: []string{audience}}, nil
}

// Verifier returns an auth.TokenVerifier that admits a token only when rev
// authenticates it for audience and its username is in allowed. Denials wrap
// auth.ErrInvalidToken, so the middleware answers 401. The returned TokenInfo
// carries the username in UserID, which tool handlers read from
// CallToolRequest.Extra.TokenInfo.
func Verifier(rev Reviewer, audience string, allowed []string, log *slog.Logger) auth.TokenVerifier {
	allowed = slices.Clone(allowed)
	return func(ctx context.Context, token string, req *http.Request) (*auth.TokenInfo, error) {
		res, err := rev.Review(ctx, token, audience)
		if err != nil {
			// The TokenReview API failed; deny, and log the cause (never the token).
			log.Warn("token review failed", "error", err.Error(), "remote", req.RemoteAddr)
			return nil, deny("token review failed")
		}
		switch {
		case !res.Authenticated:
			log.Warn("token not authenticated", "remote", req.RemoteAddr)
			return nil, deny("token not valid")
		case !slices.Contains(res.Audiences, audience):
			log.Warn("token has another audience", "user", res.Username, "remote", req.RemoteAddr)
			return nil, deny("token not valid for this audience")
		case !slices.Contains(allowed, res.Username):
			log.Warn("caller not allowed", "user", res.Username, "remote", req.RemoteAddr)
			return nil, deny("caller not allowed")
		}
		return &auth.TokenInfo{UserID: res.Username}, nil
	}
}

// Require wraps next so that every request needs a bearer token the verifier
// admits. Missing or rejected tokens get HTTP 401.
func Require(next http.Handler, verifier auth.TokenVerifier) http.Handler {
	// The API server checks a token's expiry during the TokenReview, so the
	// verifier leaves the expiration unset.
	return auth.RequireBearerToken(verifier, &auth.RequireBearerTokenOptions{AllowMissingExpiration: true})(next)
}

// Subject returns the identity Require admitted for this request, or "".
func Subject(info *auth.TokenInfo) string {
	if info == nil {
		return ""
	}
	return info.UserID
}

func deny(why string) error { return fmt.Errorf("%w: %s", auth.ErrInvalidToken, why) }

// IsDenied reports whether err is a denial from Verifier.
func IsDenied(err error) bool { return errors.Is(err, auth.ErrInvalidToken) }
