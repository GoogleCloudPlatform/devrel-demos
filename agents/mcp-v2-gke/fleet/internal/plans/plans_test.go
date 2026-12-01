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

package plans

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

var testKey = []byte("0123456789abcdef0123456789abcdef")

func testSigner(t *testing.T, at time.Time) *Signer {
	t.Helper()
	s, err := NewSigner(testKey)
	if err != nil {
		t.Fatal(err)
	}
	return s.WithClock(func() time.Time { return at })
}

func samplePlan(exp time.Time) *Plan {
	return &Plan{
		Service:    "gemma-serve",
		Namespace:  "inference",
		Deployment: "gemma-serve",
		Action:     "rollback",
		Summary:    "roll back gemma-serve to revision 1",
		Diff:       []string{"env MAX_NUM_SEQS: 2 -> 16"},
		Patch:      json.RawMessage(`[{"op":"test","path":"/metadata/generation","value":2}]`),
		SpecHash:   "abc",
		Generation: 2,
		Revision:   2,
		PlannedBy:  "fleet-ops-write-a",
		Exp:        exp.Unix(),
	}
}

func TestPlanRoundTrip(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	s := testSigner(t, now)
	want := samplePlan(now.Add(15 * time.Minute))
	id, err := s.SignPlan(want)
	if err != nil {
		t.Fatal(err)
	}
	got, err := s.VerifyPlan(id)
	if err != nil {
		t.Fatalf("VerifyPlan: %v", err)
	}
	if got.Summary != want.Summary || got.SpecHash != want.SpecHash || string(got.Patch) != string(want.Patch) {
		t.Errorf("round trip changed the plan: got %+v", got)
	}
	// Another replica with the same key accepts it; one with another key doesn't.
	other, _ := NewSigner(testKey)
	if _, err := other.WithClock(s.Now).VerifyPlan(id); err != nil {
		t.Errorf("same key on another signer: %v", err)
	}
	wrong, _ := NewSigner([]byte(strings.Repeat("x", 32)))
	if _, err := wrong.WithClock(s.Now).VerifyPlan(id); !errors.Is(err, ErrSignature) {
		t.Errorf("other key: got %v, want ErrSignature", err)
	}
}

func TestStateRoundTrip(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	s := testSigner(t, now)
	st := &ApprovalState{PlanHash: PlanHash("p"), AskedBy: "pod-a", Subject: "system:serviceaccount:agent:sre-agent", Exp: now.Add(time.Minute).Unix()}
	tok, err := s.SignState(st)
	if err != nil {
		t.Fatal(err)
	}
	got, err := s.VerifyState(tok)
	if err != nil {
		t.Fatalf("VerifyState: %v", err)
	}
	if *got != *st {
		t.Errorf("got %+v, want %+v", got, st)
	}
}

func TestTamperedHandlesAreRefused(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	s := testSigner(t, now)
	id, err := s.SignPlan(samplePlan(now.Add(time.Hour)))
	if err != nil {
		t.Fatal(err)
	}
	payload, sig, _ := strings.Cut(id, ".")

	// Change the payload: raise the replica count the patch sets, keep the signature.
	body, _ := base64.RawURLEncoding.DecodeString(payload)
	forged := strings.Replace(string(body), `"value":2`, `"value":9`, 1)
	forgedID := base64.RawURLEncoding.EncodeToString([]byte(forged)) + "." + sig

	// Flip one character of the signature.
	flipped := []byte(sig)
	if flipped[0] == 'A' {
		flipped[0] = 'B'
	} else {
		flipped[0] = 'A'
	}

	cases := map[string]struct {
		handle string
		want   error
	}{
		"forged payload":   {forgedID, ErrSignature},
		"flipped sig":      {payload + "." + string(flipped), ErrSignature},
		"no signature":     {payload, ErrMalformed},
		"empty":            {"", ErrMalformed},
		"bad base64":       {payload + ".!!!", ErrMalformed},
		"too long":         {strings.Repeat("a", MaxHandleBytes+1), ErrMalformed},
		"signature only":   {"." + sig, ErrMalformed},
		"state as plan_id": {mustState(t, s, now), ErrSignature},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := s.VerifyPlan(tc.handle); !errors.Is(err, tc.want) {
				t.Errorf("got %v, want %v", err, tc.want)
			}
		})
	}
	// A plan_id can't pass as a requestState either.
	if _, err := s.VerifyState(id); !errors.Is(err, ErrSignature) {
		t.Errorf("plan_id as state: got %v, want ErrSignature", err)
	}
}

// Unpadded base64 leaves spare bits in the last character of the signature.
// Setting them must not produce a second valid spelling of the same handle.
func TestSpareBitsAreRefused(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	s := testSigner(t, now)
	const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
	for i := range 64 {
		st, err := s.SignState(&ApprovalState{PlanHash: PlanHash("p"), AskedBy: "a", Subject: strings.Repeat("s", i), Exp: now.Add(time.Hour).Unix()})
		if err != nil {
			t.Fatal(err)
		}
		last := strings.IndexByte(alphabet, st[len(st)-1])
		// The 32-byte MAC is 43 characters: the last one holds 4 data bits and 2 spare bits.
		for spare := 1; spare < 4; spare++ {
			variant := st[:len(st)-1] + string(alphabet[last|spare])
			if _, err := s.VerifyState(variant); err == nil {
				t.Fatalf("a variant with spare bits set was accepted: %q", variant)
			}
		}
	}
}

func mustState(t *testing.T, s *Signer, now time.Time) string {
	t.Helper()
	tok, err := s.SignState(&ApprovalState{PlanHash: "h", AskedBy: "a", Exp: now.Add(time.Hour).Unix()})
	if err != nil {
		t.Fatal(err)
	}
	return tok
}

func TestExpiry(t *testing.T) {
	start := time.Unix(1_800_000_000, 0)
	s := testSigner(t, start)
	id, err := s.SignPlan(samplePlan(start.Add(15 * time.Minute)))
	if err != nil {
		t.Fatal(err)
	}
	st, err := s.SignState(&ApprovalState{PlanHash: PlanHash(id), AskedBy: "a", Exp: start.Add(10 * time.Second).Unix()})
	if err != nil {
		t.Fatal(err)
	}
	later := func(d time.Duration) *Signer { return s.WithClock(func() time.Time { return start.Add(d) }) }

	if _, err := later(14 * time.Minute).VerifyPlan(id); err != nil {
		t.Errorf("plan before expiry: %v", err)
	}
	if _, err := later(15 * time.Minute).VerifyPlan(id); !errors.Is(err, ErrExpired) {
		t.Errorf("plan at expiry: got %v, want ErrExpired", err)
	}
	if _, err := later(9 * time.Second).VerifyState(st); err != nil {
		t.Errorf("state before expiry: %v", err)
	}
	if _, err := later(11 * time.Second).VerifyState(st); !errors.Is(err, ErrExpired) {
		t.Errorf("state after expiry: got %v, want ErrExpired", err)
	}
}

func TestKeyChecks(t *testing.T) {
	if _, err := NewSigner([]byte("short")); err == nil {
		t.Error("a 5-byte key was accepted")
	}
	dir := t.TempDir()
	path := filepath.Join(dir, "key")
	if err := os.WriteFile(path, append(append([]byte{}, testKey...), '\n'), 0o600); err != nil {
		t.Fatal(err)
	}
	s, err := LoadSigner(path)
	if err != nil {
		t.Fatalf("LoadSigner: %v", err)
	}
	// The trailing newline is not part of the key.
	ref, _ := NewSigner(testKey)
	id, _ := ref.SignPlan(samplePlan(time.Now().Add(time.Hour)))
	if _, err := s.VerifyPlan(id); err != nil {
		t.Errorf("key from file differs from the same key in memory: %v", err)
	}
	if _, err := LoadSigner(filepath.Join(dir, "missing")); err == nil {
		t.Error("a missing key file was accepted")
	}
}

func TestPlanHash(t *testing.T) {
	a, b := PlanHash("plan-a"), PlanHash("plan-b")
	if a == b || len(a) != 64 {
		t.Errorf("PlanHash: %q %q", a, b)
	}
	if !SameHash(a, PlanHash("plan-a")) || SameHash(a, b) {
		t.Error("SameHash disagrees with ==")
	}
}
