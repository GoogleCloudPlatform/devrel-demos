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

// Package prom runs instant PromQL queries against the Managed Service for
// Prometheus query API, with a short cache so that a burst of tool calls costs
// one query per expression.
package prom

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"net/url"
	"strconv"
	"sync"
	"time"

	"golang.org/x/oauth2/google"
	"golang.org/x/sync/singleflight"
)

// QueryURL is the Managed Service for Prometheus instant-query endpoint for a project.
func QueryURL(project string) string {
	return "https://monitoring.googleapis.com/v1/projects/" + url.PathEscape(project) +
		"/location/global/prometheus/api/v1/query"
}

// NewGoogleHTTPClient returns an HTTP client that authenticates with
// Application Default Credentials (on GKE: Workload Identity Federation).
func NewGoogleHTTPClient(ctx context.Context) (*http.Client, error) {
	hc, err := google.DefaultClient(ctx, "https://www.googleapis.com/auth/monitoring.read")
	if err != nil {
		return nil, fmt.Errorf("application default credentials: %w", err)
	}
	hc.Timeout = 15 * time.Second
	return hc, nil
}

// Sample is one series of an instant vector.
type Sample struct {
	Labels map[string]string
	Value  float64
}

type entry struct {
	at      time.Time
	samples []Sample
}

// Client queries one Prometheus-compatible endpoint.
type Client struct {
	url   string
	http  *http.Client
	ttl   time.Duration
	now   func() time.Time
	mu    sync.Mutex
	cache map[string]entry
	group singleflight.Group
}

// New returns a client for the instant-query endpoint at queryURL that caches
// each expression's result for ttl.
func New(queryURL string, hc *http.Client, ttl time.Duration) *Client {
	return &Client{url: queryURL, http: hc, ttl: ttl, now: time.Now, cache: map[string]entry{}}
}

// Query runs an instant query, or returns the cached result if it is younger
// than the TTL. Concurrent callers of the same expression share one request.
func (c *Client) Query(ctx context.Context, expr string) ([]Sample, error) {
	c.mu.Lock()
	if e, ok := c.cache[expr]; ok && c.now().Sub(e.at) < c.ttl {
		c.mu.Unlock()
		return e.samples, nil
	}
	c.mu.Unlock()

	v, err, _ := c.group.Do(expr, func() (any, error) {
		samples, err := c.fetch(ctx, expr)
		if err != nil {
			return nil, err
		}
		c.mu.Lock()
		c.cache[expr] = entry{at: c.now(), samples: samples}
		c.mu.Unlock()
		return samples, nil
	})
	if err != nil {
		return nil, err
	}
	return v.([]Sample), nil
}

// Scalar returns the value of the first sample, or nil when the query has no
// data or the value is not a finite number (for example 0/0 with no traffic).
func (c *Client) Scalar(ctx context.Context, expr string) (*float64, error) {
	samples, err := c.Query(ctx, expr)
	if err != nil {
		return nil, err
	}
	if len(samples) == 0 {
		return nil, nil
	}
	v := samples[0].Value
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return nil, nil
	}
	return &v, nil
}

type apiResponse struct {
	Status    string `json:"status"`
	ErrorType string `json:"errorType"`
	Error     string `json:"error"`
	Data      struct {
		ResultType string `json:"resultType"`
		Result     []struct {
			Metric map[string]string `json:"metric"`
			Value  []any             `json:"value"`
		} `json:"result"`
	} `json:"data"`
}

func (c *Client) fetch(ctx context.Context, expr string) ([]Sample, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.url+"?"+url.Values{"query": {expr}}.Encode(), nil)
	if err != nil {
		return nil, err
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, fmt.Errorf("promql: %w", err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return nil, fmt.Errorf("promql: reading response: %w", err)
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("promql: HTTP %d: %s", resp.StatusCode, truncate(string(body), 200))
	}
	var r apiResponse
	if err := json.Unmarshal(body, &r); err != nil {
		return nil, fmt.Errorf("promql: decoding response: %w", err)
	}
	if r.Status != "success" {
		return nil, fmt.Errorf("promql: %s: %s", r.ErrorType, truncate(r.Error, 200))
	}
	switch r.Data.ResultType {
	case "vector":
		out := make([]Sample, 0, len(r.Data.Result))
		for _, s := range r.Data.Result {
			v, err := parseValue(s.Value)
			if err != nil {
				return nil, err
			}
			out = append(out, Sample{Labels: s.Metric, Value: v})
		}
		return out, nil
	case "scalar":
		var pair []any
		if err := json.Unmarshal(mustJSON(r.Data.Result), &pair); err == nil && len(pair) == 2 {
			v, err := parseValue(pair)
			if err != nil {
				return nil, err
			}
			return []Sample{{Value: v}}, nil
		}
		return nil, nil
	default:
		return nil, fmt.Errorf("promql: unexpected result type %q", r.Data.ResultType)
	}
}

// parseValue reads a [timestamp, "value"] pair.
func parseValue(pair []any) (float64, error) {
	if len(pair) != 2 {
		return 0, fmt.Errorf("promql: unexpected value %v", pair)
	}
	s, ok := pair[1].(string)
	if !ok {
		return 0, fmt.Errorf("promql: unexpected value %v", pair[1])
	}
	return strconv.ParseFloat(s, 64) // also parses NaN and +Inf
}

func mustJSON(v any) []byte {
	b, _ := json.Marshal(v)
	return b
}

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n] + "..."
}
