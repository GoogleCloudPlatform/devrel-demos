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
	"errors"
	"fmt"
	"io"
	"maps"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
)

// ReadyPodLister reports the pods of a workload that are ready now, each with
// the time it became ready (S1b).
type ReadyPodLister interface {
	ReadyPods(ctx context.Context) (map[string]time.Time, error)
}

// S1bConfig configures the proof that MCP Toolbox keeps answering while one
// of its replicas is deleted.
type S1bConfig struct {
	Client *mcpraw.Client // speaks 2026-07-28: no session, so any replica can answer
	Pods   PodControl     // deletes only Toolbox pods
	Ready  ReadyPodLister // the Toolbox pods that are ready
	Tool   string         // the read call, search_runbooks
	Args   map[string]any // its arguments
	// Expect is a runbook id every answer must contain (empty: any rows).
	Expect   string
	Duration time.Duration // how long to call; one replica is deleted halfway
	Interval time.Duration // one call per interval
	// AfterReady keeps the calls going until the replacement pod has been
	// ready this long, so the Gateway has had time to send it traffic.
	AfterReady time.Duration
	// MaxDuration stops the run even if no replacement became ready.
	MaxDuration time.Duration
	// RetryPause is the pause before the one retry of a read that hit a
	// connection error.
	RetryPause  time.Duration
	CallTimeout time.Duration
	Out         io.Writer
}

// S1bCall is one line per call.
type S1bCall struct {
	Test      string  `json:"test"`
	Call      int     `json:"call"`
	At        string  `json:"at"`
	ElapsedS  float64 `json:"elapsed_s"`
	OK        bool    `json:"ok"`
	Attempts  int     `json:"attempts"`
	Status    int     `json:"status,omitempty"`
	LatencyMs float64 `json:"latency_ms"`
	// RetriedAfter is the connection error that made the call retry.
	RetriedAfter  string `json:"retried_after,omitempty"`
	SessionHeader bool   `json:"session_header,omitempty"`
	Error         string `json:"error,omitempty"`
}

// S1bResult is the summary line. The times are RFC 3339 in UTC, so the logs
// of each pod can be split at DeletedAt.
type S1bResult struct {
	Test               string   `json:"test"`
	Pass               bool     `json:"pass"`
	Protocol           string   `json:"protocol"`
	Tool               string   `json:"tool"`
	Calls              int      `json:"calls"`
	OK                 int      `json:"ok"`
	Failed             int      `json:"failed"`
	Retried            int      `json:"retried"`
	SessionHeaders     int      `json:"session_headers"`
	StartedAt          string   `json:"started_at"`
	EndedAt            string   `json:"ended_at"`
	PodsBefore         []string `json:"pods_before"`
	DeletedPod         string   `json:"deleted_pod"`
	DeletedAt          string   `json:"deleted_at"`
	DeletedGoneAt      string   `json:"deleted_gone_at,omitempty"`
	Replacement        string   `json:"replacement,omitempty"`
	ReplacementReadyAt string   `json:"replacement_ready_at,omitempty"`
	PodsAfter          []string `json:"pods_after"`
	Failure            string   `json:"failure,omitempty"`
}

func stamp(t time.Time) string { return t.UTC().Format(time.RFC3339Nano) }

// S1b calls one read tool once per Interval for Duration through the Gateway,
// deletes one of the Toolbox pods halfway, and keeps going until the
// Deployment's replacement pod has been ready for AfterReady. It pins the
// sessionless protocol on purpose: nothing ties a call to the replica that
// served the previous one. A call that hits a connection error (a transport
// error, or a 502, 503 or 504 from the Gateway) is retried once, which is
// safe for a read with no session. It passes when every call succeeded.
func S1b(ctx context.Context, cfg S1bConfig) (S1bResult, error) {
	res := S1bResult{Test: "s1b", Tool: cfg.Tool, PodsBefore: []string{}, PodsAfter: []string{}}
	if cfg.Interval <= 0 {
		cfg.Interval = time.Second
	}
	if cfg.CallTimeout <= 0 {
		cfg.CallTimeout = 10 * time.Second
	}
	if cfg.MaxDuration < cfg.Duration {
		cfg.MaxDuration = cfg.Duration
	}
	start := time.Now()
	res.StartedAt = stamp(start)
	fail := func(format string, args ...any) (S1bResult, error) {
		res.Failure = fmt.Sprintf(format, args...)
		res.EndedAt = stamp(time.Now())
		emit(cfg.Out, res)
		return res, errors.New(res.Failure)
	}
	step := func(name string, v map[string]any) {
		v["test"], v["step"] = "s1b", name
		emit(cfg.Out, v)
	}
	c := cfg.Client

	// 1. The server must offer the sessionless revision this client pins.
	proto, err := c.Negotiate(ctx)
	if err != nil {
		return fail("server/discover: %v", err)
	}
	res.Protocol = proto

	// 2. Two ready replicas to start with.
	before, err := cfg.Ready.ReadyPods(ctx)
	if err != nil {
		return fail("listing the Toolbox pods: %v", err)
	}
	res.PodsBefore = slices.Sorted(maps.Keys(before))
	step("pods before", map[string]any{"pods": res.PodsBefore})
	if len(before) < 2 {
		return fail("S1b needs at least two ready Toolbox pods, found %v", res.PodsBefore)
	}

	// 3. Call once per interval; delete a replica halfway.
	deleteAt := start.Add(cfg.Duration / 2)
	var deletedAt, replacementReady time.Time
	for i := 1; ; i++ {
		now := time.Now()
		if now.Sub(start) >= cfg.MaxDuration ||
			(now.Sub(start) >= cfg.Duration && !replacementReady.IsZero() && now.Sub(replacementReady) >= cfg.AfterReady) {
			break
		}
		if ctx.Err() != nil {
			return fail("cancelled: %v", ctx.Err())
		}
		call := s1bCall(ctx, cfg, now)
		call.Test, call.Call = "s1b", i
		call.ElapsedS = float64(now.Sub(start).Milliseconds()) / 1000
		res.Calls++
		if call.OK {
			res.OK++
		} else {
			res.Failed++
		}
		if call.RetriedAfter != "" {
			res.Retried++
		}
		if call.SessionHeader {
			res.SessionHeaders++
		}
		emit(cfg.Out, call)

		if deletedAt.IsZero() && !time.Now().Before(deleteAt) {
			ready, err := cfg.Ready.ReadyPods(ctx)
			if err != nil {
				return fail("listing the Toolbox pods: %v", err)
			}
			names := slices.Sorted(maps.Keys(ready))
			if len(names) < 2 {
				return fail("only %v ready at the halfway point; S1b needs two", names)
			}
			victim := names[0]
			if err := cfg.Pods.Delete(ctx, victim); err != nil {
				return fail("deleting %s: %v", victim, err)
			}
			deletedAt = time.Now()
			res.DeletedPod, res.DeletedAt = victim, stamp(deletedAt)
			step("pod deleted", map[string]any{"pod": victim, "at": res.DeletedAt})
		}
		if !deletedAt.IsZero() && (replacementReady.IsZero() || res.DeletedGoneAt == "") {
			if res.DeletedGoneAt == "" {
				if gone, err := cfg.Pods.Gone(ctx, res.DeletedPod); err == nil && gone {
					res.DeletedGoneAt = stamp(time.Now())
					step("deleted pod gone", map[string]any{"pod": res.DeletedPod, "at": res.DeletedGoneAt})
				}
			}
			if replacementReady.IsZero() {
				if ready, err := cfg.Ready.ReadyPods(ctx); err == nil {
					for _, name := range slices.Sorted(maps.Keys(ready)) {
						if _, old := before[name]; old {
							continue
						}
						// The time we saw it ready, unless the pod says when.
						replacementReady = time.Now()
						if t := ready[name]; !t.IsZero() && t.After(deletedAt) {
							replacementReady = t
						}
						res.Replacement, res.ReplacementReadyAt = name, stamp(replacementReady)
						step("replacement ready", map[string]any{"pod": name, "ready_at": res.ReplacementReadyAt})
						break
					}
				}
			}
		}
		if wait := time.Until(now.Add(cfg.Interval)); wait > 0 {
			select {
			case <-ctx.Done():
			case <-time.After(wait):
			}
		}
	}
	if after, err := cfg.Ready.ReadyPods(ctx); err == nil {
		res.PodsAfter = slices.Sorted(maps.Keys(after))
	}
	res.EndedAt = stamp(time.Now())

	var problems []string
	check := func(ok bool, what string) {
		if !ok {
			problems = append(problems, what)
		}
	}
	check(res.Calls > 0, "no calls were made")
	check(res.Failed == 0, fmt.Sprintf("%d of %d calls failed", res.Failed, res.Calls))
	check(res.SessionHeaders == 0, "a response carried Mcp-Session-Id")
	check(res.DeletedPod != "", "no pod was deleted (is the duration long enough?)")
	check(res.DeletedPod == "" || res.Replacement != "", "no replacement pod became ready")
	if len(problems) > 0 {
		res.Failure = strings.Join(problems, "; ")
		emit(cfg.Out, res)
		return res, errors.New(res.Failure)
	}
	res.Pass = true
	emit(cfg.Out, res)
	return res, nil
}

// s1bCall makes one call, retrying once after a connection error.
func s1bCall(ctx context.Context, cfg S1bConfig, at time.Time) S1bCall {
	call := S1bCall{At: stamp(at)}
	attempt := func() (*mcpraw.Response, error) {
		call.Attempts++
		cctx, cancel := context.WithTimeout(ctx, cfg.CallTimeout)
		defer cancel()
		return cfg.Client.CallTool(cctx, cfg.Tool, cfg.Args, nil, "", mcpraw.Options{})
	}
	r, err := attempt()
	if why := connectionError(r, err); why != "" && ctx.Err() == nil {
		call.RetriedAfter = why
		if cfg.RetryPause > 0 {
			time.Sleep(cfg.RetryPause)
		}
		r, err = attempt()
	}
	if err != nil {
		call.Error = err.Error()
		return call
	}
	call.Status = r.Status
	call.LatencyMs = float64(r.Latency.Microseconds()) / 1000
	ids, err := runbookIDs(r)
	switch {
	case err != nil:
		call.Error = err.Error()
	case cfg.Expect != "" && !slices.Contains(ids, cfg.Expect):
		call.Error = fmt.Sprintf("the answer has %v, not %s", ids, cfg.Expect)
	case cfg.Expect == "" && len(ids) == 0:
		call.Error = "the answer has no rows"
	default:
		call.OK = true
	}
	if r.SessionID != "" {
		call.OK, call.SessionHeader = false, true
		call.Error = "the response carried Mcp-Session-Id"
	}
	return call
}

// connectionError says why a call should be retried: a transport error, or
// a 502, 503 or 504 from the Gateway.
// Anything else, including a tool error, is final.
func connectionError(r *mcpraw.Response, err error) string {
	switch {
	case err != nil:
		return err.Error()
	case r.Status == http.StatusBadGateway || r.Status == http.StatusServiceUnavailable || r.Status == http.StatusGatewayTimeout:
		return fmt.Sprintf("HTTP %d", r.Status)
	default:
		return ""
	}
}
