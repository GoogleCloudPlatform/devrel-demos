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
	"errors"
	"fmt"
	"io"
	"slices"
	"sort"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
)

// ToolboxSmoke checks MCP Toolbox through the Gateway: tools/list (every tool
// read-only, no session header) and one search_runbooks call that must return
// the runbook expect (any rows when expect is empty). Like Smoke, it prints no
// protocol version.
func ToolboxSmoke(ctx context.Context, c *mcpraw.Client, symptom, expect string, out io.Writer) error {
	if _, err := c.Negotiate(ctx); err != nil {
		return err
	}
	r, err := c.Call(ctx, "tools/list", map[string]any{}, mcpraw.Options{})
	if err != nil {
		return fmt.Errorf("tools/list: %w", err)
	}
	if !r.OK() {
		return fmt.Errorf("tools/list: %s", r.Describe())
	}
	var list struct {
		Tools []struct {
			Name        string `json:"name"`
			Annotations struct {
				ReadOnlyHint bool `json:"readOnlyHint"`
			} `json:"annotations"`
		} `json:"tools"`
		TTLMs      *int   `json:"ttlMs"`
		CacheScope string `json:"cacheScope"`
	}
	if err := json.Unmarshal(r.Result, &list); err != nil {
		return fmt.Errorf("tools/list: %w", err)
	}
	var names []string
	readOnly := 0
	for _, t := range list.Tools {
		names = append(names, t.Name)
		if t.Annotations.ReadOnlyHint {
			readOnly++
		}
	}
	sort.Strings(names)
	ttl := -1
	if list.TTLMs != nil {
		ttl = *list.TTLMs
	}
	emit(out, map[string]any{
		"check": "tools/list", "tools": names, "read_only_hint": readOnly, "ttl_ms": ttl,
		"cache_scope": list.CacheScope, "session_header": r.SessionID != "",
	})
	switch {
	case !slices.Contains(names, "search_runbooks"):
		return fmt.Errorf("tools/list: no search_runbooks tool in %v", names)
	case readOnly != len(names):
		return fmt.Errorf("tools/list: %d of %d tools carry readOnlyHint", readOnly, len(names))
	case r.SessionID != "":
		return fmt.Errorf("tools/list: the response carried Mcp-Session-Id %q", r.SessionID)
	}

	r, err = c.CallTool(ctx, "search_runbooks", map[string]any{"symptom": symptom}, nil, "", mcpraw.Options{})
	if err != nil {
		return fmt.Errorf("search_runbooks: %w", err)
	}
	ids, err := runbookIDs(r)
	if err != nil {
		return fmt.Errorf("search_runbooks: %w", err)
	}
	emit(out, map[string]any{"check": "search_runbooks", "symptom": symptom, "runbooks": ids,
		"latency_ms": r.Latency.Milliseconds(), "session_header": r.SessionID != ""})
	if (expect != "" && !slices.Contains(ids, expect)) || (expect == "" && len(ids) == 0) {
		return fmt.Errorf("search_runbooks(%q) returned %v, want %q among them", symptom, ids, expect)
	}
	return nil
}

// toolRows decodes a Toolbox SQL tool result. Toolbox returns one text block
// per row, each holding the row as a JSON object.
func toolRows(r *mcpraw.Response) ([]map[string]any, error) {
	res, err := mcpraw.DecodeTool(r)
	if err != nil {
		return nil, err
	}
	if res.IsError {
		return nil, fmt.Errorf("tool error: %s", res.Text())
	}
	var rows []map[string]any
	for _, c := range res.Content {
		if c.Type != "text" {
			continue
		}
		var row map[string]any
		if err := json.Unmarshal([]byte(c.Text), &row); err != nil {
			return nil, fmt.Errorf("a result row is not a JSON object: %w", err)
		}
		rows = append(rows, row)
	}
	return rows, nil
}

// runbookIDs returns the id column of a Toolbox result, in order.
func runbookIDs(r *mcpraw.Response) ([]string, error) {
	rows, err := toolRows(r)
	if err != nil {
		return nil, err
	}
	ids := []string{}
	for _, row := range rows {
		id, ok := row["id"].(string)
		if !ok {
			return nil, errors.New("a result row has no id")
		}
		ids = append(ids, id)
	}
	return ids, nil
}
