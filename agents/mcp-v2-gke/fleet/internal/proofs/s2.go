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
	"fmt"
	"io"
	"maps"
	"slices"
	"strconv"
	"sync"
	"time"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
)

// S2Config configures the scale-out proof.
type S2Config struct {
	Client       *mcpraw.Client
	Service      string        // argument of get_pod_status
	Duration     time.Duration // length of the ramp
	StartWorkers int
	MaxWorkers   int
	Window       time.Duration // one JSON line per window
	Think        time.Duration // pause between one worker's calls
	Replicas     ReplicaWatcher
	Out          io.Writer
}

// S2Window is one line of S2 output.
type S2Window struct {
	Test        string         `json:"test"`
	Window      int            `json:"window"`
	ElapsedS    float64        `json:"elapsed_s"`
	Workers     int            `json:"workers"`
	Requests    int            `json:"requests"`
	RPS         float64        `json:"rps"`
	P50Ms       float64        `json:"p50_ms"`
	P95Ms       float64        `json:"p95_ms"`
	Errors      int            `json:"errors"`
	ErrorKinds  map[string]int `json:"error_kinds,omitempty"`
	PerReplica  map[string]int `json:"per_replica"`
	HPACurrent  *int32         `json:"hpa_current,omitempty"`
	HPADesired  *int32         `json:"hpa_desired,omitempty"`
	SessionHdrs int            `json:"session_headers"`
}

// S2Summary is the last line.
type S2Summary struct {
	Test                string         `json:"test"`
	Pass                bool           `json:"pass"`
	Requests            int            `json:"requests"`
	Errors              int            `json:"errors"`
	ErrorKinds          map[string]int `json:"error_kinds"`
	ProtocolErrors      int            `json:"protocol_errors"`
	SessionHeaders      int            `json:"session_headers"`
	PerReplica          map[string]int `json:"per_replica"`
	MaxHPAReplicas      int32          `json:"max_hpa_replicas"`
	ReadyAtEnd          []string       `json:"ready_at_end"`
	ReadyWithoutTraffic []string       `json:"ready_without_traffic"`
	ReadyRecently       []string       `json:"ready_recently,omitempty"`
	Failure             string         `json:"failure,omitempty"`
}

// readyGrace is how long a pod must have been ready before S2 expects it to
// have served traffic: the load balancer's health check admits it a little
// after its readiness probe passes.
const readyGrace = time.Minute

type sample struct {
	latency  time.Duration
	servedBy string
	errKind  string // empty when the call succeeded
	session  bool
}

type tally struct {
	mu      sync.Mutex
	samples []sample
}

func (t *tally) add(s sample) {
	t.mu.Lock()
	t.samples = append(t.samples, s)
	t.mu.Unlock()
}

func (t *tally) drain() []sample {
	t.mu.Lock()
	defer t.mu.Unlock()
	out := t.samples
	t.samples = nil
	return out
}

// protocolKind reports whether an error kind means the server rejected the
// request as malformed or outside a session, which S2 must never see.
func protocolKind(kind string) bool {
	if len(kind) > 4 && kind[:4] == "rpc_" {
		return true
	}
	if len(kind) == 8 && kind[:5] == "http_" && kind[5] == '4' {
		return true
	}
	return kind == "session_header"
}

// S2 ramps workers from StartWorkers to MaxWorkers over Duration, each calling
// get_pod_status in a loop, and reports latency, errors and which replica
// answered per window.
func S2(ctx context.Context, cfg S2Config) (S2Summary, error) {
	sum := S2Summary{Test: "s2", ErrorKinds: map[string]int{}, PerReplica: map[string]int{}}
	if _, err := cfg.Client.Negotiate(ctx); err != nil {
		sum.Failure = err.Error()
		emit(cfg.Out, sum)
		return sum, err
	}
	runCtx, cancel := context.WithTimeout(ctx, cfg.Duration)
	defer cancel()

	var t tally
	var wg sync.WaitGroup
	workers := 0
	startWorker := func() {
		workers++
		wg.Go(func() {
			for runCtx.Err() == nil {
				t.add(callOnce(runCtx, cfg.Client, cfg.Service))
				if cfg.Think > 0 {
					select {
					case <-runCtx.Done():
					case <-time.After(cfg.Think):
					}
				}
			}
		})
	}
	for range cfg.StartWorkers {
		startWorker()
	}

	start := time.Now()
	tick := time.NewTicker(min(time.Second, cfg.Window))
	defer tick.Stop()
	nextWindow := start.Add(cfg.Window)
	window := 0
	flush := func(now time.Time) {
		window++
		w := summarize(t.drain(), cfg.Window)
		w.Test, w.Window, w.Workers = "s2", window, workers
		w.ElapsedS = float64(now.Sub(start).Milliseconds()) / 1000
		if cfg.Replicas != nil {
			if cur, des, err := cfg.Replicas.HPA(ctx); err == nil {
				w.HPACurrent, w.HPADesired = &cur, &des
				sum.MaxHPAReplicas = max(sum.MaxHPAReplicas, cur)
			}
		}
		sum.Requests += w.Requests
		sum.Errors += w.Errors
		sum.SessionHeaders += w.SessionHdrs
		for k, v := range w.ErrorKinds {
			sum.ErrorKinds[k] += v
			if protocolKind(k) {
				sum.ProtocolErrors += v
			}
		}
		for k, v := range w.PerReplica {
			sum.PerReplica[k] += v
		}
		emit(cfg.Out, w)
	}
loop:
	for {
		select {
		case <-runCtx.Done():
			break loop
		case now := <-tick.C:
			elapsed := now.Sub(start)
			want := cfg.StartWorkers + int(float64(cfg.MaxWorkers-cfg.StartWorkers)*elapsed.Seconds()/cfg.Duration.Seconds())
			for workers < min(want, cfg.MaxWorkers) {
				startWorker()
			}
			if !now.Before(nextWindow) {
				flush(now)
				nextWindow = nextWindow.Add(cfg.Window)
			}
		}
	}
	wg.Wait()
	if rest := t.drain(); len(rest) > 0 {
		t.samples = rest
		flush(time.Now())
	}

	if cfg.Replicas != nil {
		if ready, err := cfg.Replicas.ReadyPods(ctx); err == nil {
			end := time.Now()
			for _, p := range slices.Sorted(maps.Keys(ready)) {
				sum.ReadyAtEnd = append(sum.ReadyAtEnd, p)
				switch {
				case sum.PerReplica[p] > 0:
				case end.Sub(ready[p]) < readyGrace:
					sum.ReadyRecently = append(sum.ReadyRecently, p)
				default:
					sum.ReadyWithoutTraffic = append(sum.ReadyWithoutTraffic, p)
				}
			}
		}
	}
	switch {
	case sum.Requests == 0:
		sum.Failure = "no requests completed"
	case sum.ProtocolErrors > 0 || sum.SessionHeaders > 0:
		sum.Failure = fmt.Sprintf("%d protocol errors and %d session headers", sum.ProtocolErrors, sum.SessionHeaders)
	case len(sum.ReadyWithoutTraffic) > 0:
		sum.Failure = fmt.Sprintf("ready replicas without traffic: %v", sum.ReadyWithoutTraffic)
	default:
		sum.Pass = true
	}
	emit(cfg.Out, sum)
	if !sum.Pass {
		return sum, fmt.Errorf("s2: %s", sum.Failure)
	}
	return sum, nil
}

func callOnce(ctx context.Context, c *mcpraw.Client, service string) sample {
	r, err := c.CallTool(ctx, "get_pod_status", map[string]any{"service": service}, nil, "", mcpraw.Options{})
	if err != nil {
		if ctx.Err() != nil {
			return sample{errKind: "cancelled"}
		}
		return sample{errKind: "transport"}
	}
	s := sample{latency: r.Latency, servedBy: r.ServedBy, session: r.SessionID != ""}
	switch {
	case r.Error != nil:
		s.errKind = "rpc_" + strconv.Itoa(r.Error.Code)
	case r.Status != 200:
		s.errKind = "http_" + strconv.Itoa(r.Status)
	default:
		var res struct {
			IsError bool `json:"isError"`
		}
		if json.Unmarshal(r.Result, &res) != nil {
			s.errKind = "bad_result"
		} else if res.IsError {
			s.errKind = "tool_error"
		}
	}
	return s
}

func summarize(samples []sample, window time.Duration) S2Window {
	w := S2Window{PerReplica: map[string]int{}}
	var lat []time.Duration
	for _, s := range samples {
		if s.errKind == "cancelled" {
			continue
		}
		w.Requests++
		if s.servedBy != "" {
			w.PerReplica[s.servedBy]++
		}
		if s.session {
			w.SessionHdrs++
		}
		if s.errKind != "" {
			w.Errors++
			if w.ErrorKinds == nil {
				w.ErrorKinds = map[string]int{}
			}
			w.ErrorKinds[s.errKind]++
			continue
		}
		lat = append(lat, s.latency)
	}
	slices.Sort(lat)
	w.P50Ms, w.P95Ms = percentile(lat, 50), percentile(lat, 95)
	if window > 0 {
		w.RPS = float64(w.Requests) / window.Seconds()
	}
	return w
}

// ReplicaNames lists the replicas in a summary, sorted.
func ReplicaNames(perReplica map[string]int) []string {
	return slices.Sorted(maps.Keys(perReplica))
}
