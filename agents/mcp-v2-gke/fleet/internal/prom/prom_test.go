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

package prom

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func fakeAPI(t *testing.T, body string, status int) (*httptest.Server, *atomic.Int32) {
	t.Helper()
	var calls atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.URL.Query().Get("query") == "" {
			t.Errorf("no query parameter in %s", r.URL)
		}
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(srv.Close)
	return srv, &calls
}

func vector(value string) string {
	return `{"status":"success","data":{"resultType":"vector","result":[{"metric":{"pod":"a"},"value":[1700000000.1,"` + value + `"]}]}}`
}

func TestScalarAndCache(t *testing.T) {
	srv, calls := fakeAPI(t, vector("9.9"), http.StatusOK)
	c := New(srv.URL, srv.Client(), 10*time.Second)
	now := time.Unix(1_800_000_000, 0)
	c.now = func() time.Time { return now }

	for range 3 {
		v, err := c.Scalar(context.Background(), "sum(vllm:num_requests_waiting)")
		if err != nil || v == nil || *v != 9.9 {
			t.Fatalf("Scalar: %v %v", v, err)
		}
	}
	if calls.Load() != 1 {
		t.Errorf("3 queries within the TTL made %d requests, want 1", calls.Load())
	}
	now = now.Add(11 * time.Second)
	if _, err := c.Scalar(context.Background(), "sum(vllm:num_requests_waiting)"); err != nil {
		t.Fatal(err)
	}
	if calls.Load() != 2 {
		t.Errorf("a query after the TTL made %d requests in total, want 2", calls.Load())
	}
	samples, err := c.Query(context.Background(), "up")
	if err != nil || len(samples) != 1 || samples[0].Labels["pod"] != "a" {
		t.Errorf("Query: %+v %v", samples, err)
	}
}

func TestNoDataAndNaN(t *testing.T) {
	for name, body := range map[string]string{
		"empty": `{"status":"success","data":{"resultType":"vector","result":[]}}`,
		"NaN":   vector("NaN"),
		"Inf":   vector("+Inf"),
	} {
		t.Run(name, func(t *testing.T) {
			srv, _ := fakeAPI(t, body, http.StatusOK)
			v, err := New(srv.URL, srv.Client(), time.Second).Scalar(context.Background(), "x")
			if err != nil || v != nil {
				t.Errorf("got %v %v, want nil and no error", v, err)
			}
		})
	}
}

func TestErrors(t *testing.T) {
	cases := map[string]struct {
		body   string
		status int
		want   string
	}{
		"http error":  {`{"error":"denied"}`, http.StatusForbidden, "HTTP 403"},
		"api error":   {`{"status":"error","errorType":"bad_data","error":"parse error"}`, http.StatusOK, "bad_data"},
		"not json":    {`<html>`, http.StatusOK, "decoding"},
		"matrix type": {`{"status":"success","data":{"resultType":"matrix","result":[]}}`, http.StatusOK, "unexpected result type"},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			srv, _ := fakeAPI(t, tc.body, tc.status)
			_, err := New(srv.URL, srv.Client(), time.Second).Scalar(context.Background(), "x")
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Errorf("got %v, want an error with %q", err, tc.want)
			}
		})
	}
	// Errors are not cached.
	srv, calls := fakeAPI(t, `{}`, http.StatusInternalServerError)
	c := New(srv.URL, srv.Client(), time.Minute)
	_, _ = c.Scalar(context.Background(), "x")
	_, _ = c.Scalar(context.Background(), "x")
	if calls.Load() != 2 {
		t.Errorf("errors were cached: %d requests", calls.Load())
	}
}

func TestQueryURL(t *testing.T) {
	want := "https://monitoring.googleapis.com/v1/projects/my-project/location/global/prometheus/api/v1/query"
	if got := QueryURL("my-project"); got != want {
		t.Errorf("got %s", got)
	}
}
