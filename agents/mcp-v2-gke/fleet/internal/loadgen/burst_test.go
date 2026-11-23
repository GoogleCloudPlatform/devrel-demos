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
	"bufio"
	"bytes"
	"encoding/json"
	"reflect"
	"slices"
	"testing"
	"time"
)

func TestPlanBurstExactCounts(t *testing.T) {
	tests := []struct {
		n    int
		want Summary
	}{
		{
			n: 120,
			want: Summary{
				Total:       120,
				ByErrorType: map[string]int{"upstream_timeout": 66, "tokenizer_error": 36, "rate_limited": 18},
				ByTenant:    map[string]int{"tenant-a": 73, "tenant-b": 47},
				ByTypeAndTenant: map[string]map[string]int{
					"upstream_timeout": {"tenant-a": 40, "tenant-b": 26},
					"tokenizer_error":  {"tenant-a": 22, "tenant-b": 14},
					"rate_limited":     {"tenant-a": 11, "tenant-b": 7},
				},
			},
		},
		{
			n: 1200,
			want: Summary{
				Total:       1200,
				ByErrorType: map[string]int{"upstream_timeout": 660, "tokenizer_error": 360, "rate_limited": 180},
				ByTenant:    map[string]int{"tenant-a": 720, "tenant-b": 480},
				ByTypeAndTenant: map[string]map[string]int{
					"upstream_timeout": {"tenant-a": 396, "tenant-b": 264},
					"tokenizer_error":  {"tenant-a": 216, "tenant-b": 144},
					"rate_limited":     {"tenant-a": 108, "tenant-b": 72},
				},
			},
		},
	}
	for _, tt := range tests {
		got := Summarize(PlanBurst(tt.n))
		if !reflect.DeepEqual(got, tt.want) {
			t.Errorf("Summarize(PlanBurst(%d)) =\n  %+v\nwant\n  %+v", tt.n, got, tt.want)
		}
		if sum(got.ByErrorType) != tt.n || sum(got.ByTenant) != tt.n {
			t.Errorf("n=%d: by_error_type sums to %d and by_tenant to %d", tt.n, sum(got.ByErrorType), sum(got.ByTenant))
		}
		for et, byTenant := range got.ByTypeAndTenant {
			if sum(byTenant) != got.ByErrorType[et] {
				t.Errorf("n=%d: %s cells sum to %d, by_error_type says %d", tt.n, et, sum(byTenant), got.ByErrorType[et])
			}
		}
	}
}

func TestPlanBurstEveryCellWithinOneOfItsShare(t *testing.T) {
	for n := 1; n <= 2500; n++ {
		cells := PlanBurst(n)
		total := 0
		for _, c := range cells {
			total += c.Count
			exact := float64(n) * weight(burstErrorTypes, c.ErrorType) * weight(burstTenants, c.Tenant)
			if float64(c.Count) < exact-1 || float64(c.Count) > exact+1 {
				t.Fatalf("n=%d: %s/%s got %d lines, exact share %.2f", n, c.ErrorType, c.Tenant, c.Count, exact)
			}
		}
		if total != n {
			t.Fatalf("n=%d: cells add up to %d", n, total)
		}
	}
}

func TestInterleaveIsExactAndDeterministic(t *testing.T) {
	for _, n := range []int{1, 7, 120, 1200} {
		cells := PlanBurst(n)
		order := Interleave(cells)
		if len(order) != n {
			t.Fatalf("n=%d: %d lines in the order", n, len(order))
		}
		seen := make([]int, len(cells))
		for _, ci := range order {
			seen[ci]++
		}
		for i, c := range cells {
			if seen[i] != c.Count {
				t.Errorf("n=%d: %s/%s appears %d times, planned %d", n, c.ErrorType, c.Tenant, seen[i], c.Count)
			}
		}
		if !slices.Equal(order, Interleave(PlanBurst(n))) {
			t.Errorf("n=%d: two runs gave different orders", n)
		}
	}
}

func TestInterleaveSpreadsLines(t *testing.T) {
	// The biggest cell takes 33% of a 1,200-line burst, so no window of 100 lines
	// should hold more than about a third of them from that cell.
	cells := PlanBurst(1200)
	order := Interleave(cells)
	for start := 0; start+100 <= len(order); start += 100 {
		n := 0
		for _, ci := range order[start : start+100] {
			if ci == 0 {
				n++
			}
		}
		if n < 31 || n > 35 {
			t.Errorf("lines %d-%d hold %d lines of %s/%s, want about 33", start+1, start+100, n, cells[0].ErrorType, cells[0].Tenant)
		}
	}
}

func TestBurstWrite(t *testing.T) {
	for _, n := range []int{120, 1200} {
		var buf bytes.Buffer
		summary, err := Burst{N: n, ID: "burst-test"}.Write(&buf)
		if err != nil {
			t.Fatal(err)
		}
		first := buf.String()

		counted := Summary{ByErrorType: map[string]int{}, ByTenant: map[string]int{}, ByTypeAndTenant: map[string]map[string]int{}}
		sc := bufio.NewScanner(&buf)
		seq := 0
		for sc.Scan() {
			var line BurstLine
			dec := json.NewDecoder(bytes.NewReader(sc.Bytes()))
			dec.DisallowUnknownFields()
			if err := dec.Decode(&line); err != nil {
				t.Fatalf("line %d: %v: %s", seq+1, err, sc.Text())
			}
			seq++
			if line.Seq != seq || line.Severity != "ERROR" || line.Component != "log-burst" ||
				line.BurstID != "burst-test" || line.Message != burstMessages[line.ErrorType] || line.Message == "" {
				t.Fatalf("line %d = %+v", seq, line)
			}
			counted.Total++
			counted.ByErrorType[line.ErrorType]++
			counted.ByTenant[line.Tenant]++
			if counted.ByTypeAndTenant[line.ErrorType] == nil {
				counted.ByTypeAndTenant[line.ErrorType] = map[string]int{}
			}
			counted.ByTypeAndTenant[line.ErrorType][line.Tenant]++
		}
		if seq != n {
			t.Errorf("n=%d: wrote %d lines", n, seq)
		}
		if !reflect.DeepEqual(counted, summary.Summary) {
			t.Errorf("n=%d: lines count to %+v, summary says %+v", n, counted, summary.Summary)
		}
		if summary.Severity != "INFO" || summary.Component != "log-burst" || summary.BurstID != "burst-test" {
			t.Errorf("summary line = %+v", summary)
		}

		var again bytes.Buffer
		if _, err := (Burst{N: n, ID: "burst-test"}).Write(&again); err != nil {
			t.Fatal(err)
		}
		if again.String() != first {
			t.Errorf("n=%d: two bursts with the same id differ", n)
		}
	}
}

func TestBurstPacing(t *testing.T) {
	clock := time.Date(2026, 11, 16, 0, 0, 0, 0, time.UTC)
	var slept time.Duration
	b := Burst{
		N:     120,
		ID:    "paced",
		Rate:  50,
		Now:   func() time.Time { return clock },
		Sleep: func(d time.Duration) { slept += d; clock = clock.Add(d) },
	}
	if _, err := b.Write(&bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	// The last of 120 lines is due 119/50 s after the first.
	if want := 2380 * time.Millisecond; slept < want-time.Millisecond || slept > want+time.Millisecond {
		t.Errorf("slept %s in total, want about %s", slept, want)
	}
}

func TestBurstRejectsEmpty(t *testing.T) {
	if _, err := (Burst{N: 0}).Write(&bytes.Buffer{}); err == nil {
		t.Error("a burst of 0 lines should fail")
	}
}

func sum(m map[string]int) int {
	total := 0
	for _, v := range m {
		total += v
	}
	return total
}

func weight(shares []share, name string) float64 {
	for _, s := range shares {
		if s.name == name {
			return float64(s.percent) / 100
		}
	}
	return 0
}
