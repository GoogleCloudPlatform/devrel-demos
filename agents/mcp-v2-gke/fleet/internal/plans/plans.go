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

// Package plans signs and verifies the handles that fleet-ops gives to clients:
// change plans (the plan_id from create_change_plan) and approval states (the
// requestState of an apply_change_plan round trip).
//
// Nothing is stored on the server. A handle is base64url(JSON) + "." +
// base64url(HMAC-SHA256), so any replica that holds the same key can check it.
// Each kind of handle signs with its own prefix, so a plan_id can never pass as
// a requestState or the other way around.
package plans

import (
	"bytes"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"time"
)

// Kinds of signed handles.
const (
	KindPlan  = "fleet-ops/plan/v1"
	KindState = "fleet-ops/approval-state/v1"
)

// MinKeyBytes is the shortest HMAC key NewSigner accepts.
const MinKeyBytes = 32

// MaxHandleBytes caps the size of a handle a client may send back. A rollback
// plan carries a whole pod template, which stays far below this.
const MaxHandleBytes = 64 << 10

var (
	// ErrMalformed means the handle isn't one this server issued in any form.
	ErrMalformed = errors.New("malformed handle")
	// ErrSignature means the handle was changed or signed with another key.
	ErrSignature = errors.New("signature does not match")
	// ErrExpired means the handle was valid but its expiry has passed.
	ErrExpired = errors.New("expired")
)

// b64 encodes handles. Decoding is strict: unpadded base64 has spare bits in
// its last character, and a lenient decoder would accept several spellings of
// the same signature.
var b64 = base64.RawURLEncoding.Strict()

// Plan is a change to one Deployment, proposed by create_change_plan and
// carried inside the plan_id until apply_change_plan applies it.
type Plan struct {
	Service    string          `json:"service"`
	Namespace  string          `json:"namespace"`
	Deployment string          `json:"deployment"`
	Action     string          `json:"action"`
	Summary    string          `json:"summary"`
	Diff       []string        `json:"diff"`
	Patch      json.RawMessage `json:"patch"`      // RFC 6902 JSON patch
	SpecHash   string          `json:"spec_hash"`  // SpecHash of the Deployment when the plan was made
	Generation int64           `json:"generation"` // metadata.generation when the plan was made
	Revision   int64           `json:"revision"`   // revision when the plan was made
	PlannedBy  string          `json:"planned_by"` // pod that made the plan
	Exp        int64           `json:"exp"`        // Unix seconds
}

// ApprovalState is the requestState that apply_change_plan returns with its
// approval request, and expects back in the retry.
type ApprovalState struct {
	PlanHash string `json:"plan_hash"` // PlanHash of the plan_id being approved
	AskedBy  string `json:"asked_by"`  // pod that asked for the approval
	Subject  string `json:"sub"`       // caller identity that asked
	Exp      int64  `json:"exp"`       // Unix seconds
}

type expiring interface{ expiry() int64 }

func (p *Plan) expiry() int64          { return p.Exp }
func (s *ApprovalState) expiry() int64 { return s.Exp }

// Signer signs and verifies handles with one HMAC key.
type Signer struct {
	key []byte
	now func() time.Time
}

// NewSigner returns a Signer for key, which must be at least MinKeyBytes long.
func NewSigner(key []byte) (*Signer, error) {
	if len(key) < MinKeyBytes {
		return nil, fmt.Errorf("HMAC key has %d bytes, need at least %d", len(key), MinKeyBytes)
	}
	return &Signer{key: bytes.Clone(key), now: time.Now}, nil
}

// LoadSigner reads the key from a file, such as a mounted Secret, ignoring
// surrounding whitespace.
func LoadSigner(path string) (*Signer, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("reading HMAC key: %w", err)
	}
	return NewSigner(bytes.TrimSpace(raw))
}

// WithClock returns a copy of s that reads the time from now (for tests).
func (s *Signer) WithClock(now func() time.Time) *Signer {
	c := *s
	c.now = now
	return &c
}

// Now is the signer's current time.
func (s *Signer) Now() time.Time { return s.now() }

// SignPlan returns the plan_id for p.
func (s *Signer) SignPlan(p *Plan) (string, error) { return s.sign(KindPlan, p) }

// SignState returns the requestState for st.
func (s *Signer) SignState(st *ApprovalState) (string, error) { return s.sign(KindState, st) }

// VerifyPlan checks a plan_id and returns its plan.
func (s *Signer) VerifyPlan(planID string) (*Plan, error) {
	var p Plan
	if err := s.verify(KindPlan, planID, &p); err != nil {
		return nil, err
	}
	return &p, nil
}

// VerifyState checks a requestState and returns its contents.
func (s *Signer) VerifyState(state string) (*ApprovalState, error) {
	var st ApprovalState
	if err := s.verify(KindState, state, &st); err != nil {
		return nil, err
	}
	return &st, nil
}

// PlanHash identifies a plan_id inside an approval state.
func PlanHash(planID string) string {
	sum := sha256.Sum256([]byte(planID))
	return hex.EncodeToString(sum[:])
}

// SameHash compares two hashes in constant time.
func SameHash(a, b string) bool { return hmac.Equal([]byte(a), []byte(b)) }

func (s *Signer) sign(kind string, v any) (string, error) {
	body, err := json.Marshal(v)
	if err != nil {
		return "", err
	}
	payload := b64.EncodeToString(body)
	return payload + "." + b64.EncodeToString(s.mac(kind, payload)), nil
}

func (s *Signer) verify(kind, handle string, v expiring) error {
	if handle == "" || len(handle) > MaxHandleBytes {
		return ErrMalformed
	}
	payload, sig, ok := strings.Cut(handle, ".")
	if !ok || payload == "" || sig == "" {
		return ErrMalformed
	}
	got, err := b64.DecodeString(sig)
	if err != nil {
		return ErrMalformed
	}
	// Check the signature before decoding anything else from the payload.
	if !hmac.Equal(got, s.mac(kind, payload)) {
		return ErrSignature
	}
	body, err := b64.DecodeString(payload)
	if err != nil {
		return ErrMalformed
	}
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		return ErrMalformed
	}
	if s.now().Unix() >= v.expiry() {
		return ErrExpired
	}
	return nil
}

func (s *Signer) mac(kind, payload string) []byte {
	m := hmac.New(sha256.New, s.key)
	m.Write([]byte(kind))
	m.Write([]byte{'.'})
	m.Write([]byte(payload))
	return m.Sum(nil)
}
