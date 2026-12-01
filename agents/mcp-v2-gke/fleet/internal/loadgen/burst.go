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

package loadgen

import (
	"encoding/json"
	"fmt"
	"io"
	"slices"
	"time"
)

// A log burst is a fixed set of structured error lines for the log-counting tasks.
// The counts per error type and tenant depend only on the number of lines, and so
// does the order of the lines: nothing is random, so the ground truth for a burst
// of N lines is always the same.

type share struct {
	name    string
	percent int
}

var (
	burstErrorTypes = []share{{"upstream_timeout", 55}, {"tokenizer_error", 30}, {"rate_limited", 15}}
	burstTenants    = []share{{"tenant-a", 60}, {"tenant-b", 40}}

	burstMessages = map[string]string{
		"upstream_timeout": "request to the model server timed out",
		"tokenizer_error":  "tokenizer could not encode the prompt",
		"rate_limited":     "request rejected by the tenant rate limit",
	}
)

// Cell is one (error type, tenant) pair and the number of lines it gets.
type Cell struct {
	ErrorType string
	Tenant    string
	Count     int
}

// PlanBurst splits n lines over the six (error type, tenant) cells. A cell's exact
// share is n times its error type's weight times its tenant's weight. Largest
// remainder rounding gives every cell the whole part of its share, then hands the
// lines that are left to the cells with the largest fractional parts, the earlier
// cell first on ties. The arithmetic is in integers, so there is no float drift.
func PlanBurst(n int) []Cell {
	const denom = 100 * 100
	cells := make([]Cell, 0, len(burstErrorTypes)*len(burstTenants))
	rems := make([]int, 0, cap(cells))
	assigned := 0
	for _, et := range burstErrorTypes {
		for _, tn := range burstTenants {
			exact := n * et.percent * tn.percent
			cells = append(cells, Cell{ErrorType: et.name, Tenant: tn.name, Count: exact / denom})
			rems = append(rems, exact%denom)
			assigned += exact / denom
		}
	}
	order := make([]int, len(cells))
	for i := range order {
		order[i] = i
	}
	slices.SortStableFunc(order, func(a, b int) int { return rems[b] - rems[a] })
	for i := 0; i < n-assigned; i++ {
		cells[order[i]].Count++
	}
	return cells
}

// Interleave returns the order of the lines as indexes into cells. Smooth weighted
// round robin spreads every cell evenly over the burst: at each step every cell
// adds its count to a running score, the cell with the highest score (the earlier
// cell on ties) gets the line, and the total is taken off its score. Over the
// whole burst each cell gets exactly Count lines.
func Interleave(cells []Cell) []int {
	total := 0
	for _, c := range cells {
		total += c.Count
	}
	score := make([]int, len(cells))
	order := make([]int, 0, total)
	for range total {
		best := -1
		for i, c := range cells {
			if c.Count == 0 {
				continue
			}
			score[i] += c.Count
			if best < 0 || score[i] > score[best] {
				best = i
			}
		}
		score[best] -= total
		order = append(order, best)
	}
	return order
}

// Summary holds the exact counts of a burst.
type Summary struct {
	Total           int                       `json:"total"`
	ByErrorType     map[string]int            `json:"by_error_type"`
	ByTenant        map[string]int            `json:"by_tenant"`
	ByTypeAndTenant map[string]map[string]int `json:"by_type_and_tenant"`
}

// Summarize adds up the cells. Cells without lines are left out, so the summary
// matches what counting the lines themselves gives.
func Summarize(cells []Cell) Summary {
	s := Summary{
		ByErrorType:     map[string]int{},
		ByTenant:        map[string]int{},
		ByTypeAndTenant: map[string]map[string]int{},
	}
	for _, c := range cells {
		if c.Count == 0 {
			continue
		}
		s.Total += c.Count
		s.ByErrorType[c.ErrorType] += c.Count
		s.ByTenant[c.Tenant] += c.Count
		if s.ByTypeAndTenant[c.ErrorType] == nil {
			s.ByTypeAndTenant[c.ErrorType] = map[string]int{}
		}
		s.ByTypeAndTenant[c.ErrorType][c.Tenant] += c.Count
	}
	return s
}

// BurstLine is one error line of a burst.
type BurstLine struct {
	Severity  string `json:"severity"`
	Component string `json:"component"`
	BurstID   string `json:"burst_id"`
	Seq       int    `json:"seq"`
	ErrorType string `json:"error_type"`
	Tenant    string `json:"tenant"`
	Message   string `json:"message"`
}

// SummaryLine is the line written after a burst, with its exact counts.
type SummaryLine struct {
	Severity  string  `json:"severity"`
	Component string  `json:"component"`
	BurstID   string  `json:"burst_id"`
	Summary   Summary `json:"summary"`
}

// Burst writes a log burst.
type Burst struct {
	N     int     // number of error lines
	ID    string  // burst_id on every line
	Rate  float64 // lines per second; 0 or less writes as fast as possible
	Now   func() time.Time
	Sleep func(time.Duration)
}

// Write writes the N error lines to w, one JSON object per line with seq running
// from 1 to N, and returns the summary line. Write doesn't write the summary
// line; the caller decides where it goes.
func (b Burst) Write(w io.Writer) (SummaryLine, error) {
	if b.N <= 0 {
		return SummaryLine{}, fmt.Errorf("burst size must be more than 0, got %d", b.N)
	}
	now, sleep := b.Now, b.Sleep
	if now == nil {
		now = time.Now
	}
	if sleep == nil {
		sleep = time.Sleep
	}

	cells := PlanBurst(b.N)
	enc := json.NewEncoder(w)
	start := now()
	for i, ci := range Interleave(cells) {
		if b.Rate > 0 {
			due := start.Add(time.Duration(float64(i) / b.Rate * float64(time.Second)))
			if d := due.Sub(now()); d > 0 {
				sleep(d)
			}
		}
		c := cells[ci]
		if err := enc.Encode(BurstLine{
			Severity:  "ERROR",
			Component: "log-burst",
			BurstID:   b.ID,
			Seq:       i + 1,
			ErrorType: c.ErrorType,
			Tenant:    c.Tenant,
			Message:   burstMessages[c.ErrorType],
		}); err != nil {
			return SummaryLine{}, err
		}
	}
	return SummaryLine{Severity: "INFO", Component: "log-burst", BurstID: b.ID, Summary: Summarize(cells)}, nil
}
