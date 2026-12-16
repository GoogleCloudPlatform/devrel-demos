// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     https://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestGenerateContentToolLoop(t *testing.T) {
	srv := &MockServer{cfg: Config{LatencyMedianMS: 0, WorkspaceBytesKB: 4}}
	h := srv.Handler()
	url := "/v1beta1/projects/test-proj/locations/global/publishers/google/models/gemini-3.5-flash-lite:generateContent"

	// 1. User prompt with tool declaration -> returns Gemini functionCall.
	body1 := `{"contents":[{"role":"user","parts":[{"text":"Save note"}]}],"tools":[{"functionDeclarations":[{"name":"write_workspace_file"}]}]}`
	req1 := httptest.NewRequest(http.MethodPost, url, bytes.NewBufferString(body1))
	rec1 := httptest.NewRecorder()
	h.ServeHTTP(rec1, req1)
	if rec1.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec1.Code, rec1.Body.String())
	}
	var out1 map[string]any
	if err := json.Unmarshal(rec1.Body.Bytes(), &out1); err != nil {
		t.Fatalf("unmarshal 1: %v", err)
	}
	cands1 := out1["candidates"].([]any)
	parts1 := cands1[0].(map[string]any)["content"].(map[string]any)["parts"].([]any)
	fc, ok := parts1[0].(map[string]any)["functionCall"].(map[string]any)
	if !ok || fc["name"] != "write_workspace_file" {
		t.Fatalf("expected write_workspace_file functionCall, got %#v", parts1)
	}

	// 2. Follow-up with functionResponse -> returns final text answer.
	body2 := `{"contents":[{"role":"user","parts":[{"text":"Save note"}]},{"role":"user","parts":[{"functionResponse":{"name":"write_workspace_file","response":{"status":"ok"}}}]}],"tools":[{"functionDeclarations":[{"name":"write_workspace_file"}]}]}`
	req2 := httptest.NewRequest(http.MethodPost, url, bytes.NewBufferString(body2))
	rec2 := httptest.NewRecorder()
	h.ServeHTTP(rec2, req2)
	if rec2.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", rec2.Code, rec2.Body.String())
	}
	var out2 map[string]any
	if err := json.Unmarshal(rec2.Body.Bytes(), &out2); err != nil {
		t.Fatalf("unmarshal 2: %v", err)
	}
	cands2 := out2["candidates"].([]any)
	parts2 := cands2[0].(map[string]any)["content"].(map[string]any)["parts"].([]any)
	if _, ok := parts2[0].(map[string]any)["text"].(string); !ok {
		t.Fatalf("expected text candidate after functionResponse, got %#v", parts2)
	}
	if srv.stats.ToolCalls.Load() != 1 || srv.stats.TextResponses.Load() != 1 {
		t.Fatalf("unexpected stats: tool=%d text=%d", srv.stats.ToolCalls.Load(), srv.stats.TextResponses.Load())
	}
}
