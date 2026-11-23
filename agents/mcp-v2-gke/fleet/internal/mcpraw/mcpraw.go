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

// Package mcpraw is a small MCP client that speaks plain JSON-RPC over HTTP in
// the sessionless style of protocol revision 2026-07-28: every request carries
// the protocol version, client info and capabilities in _meta, plus the
// standard Mcp-Method and Mcp-Name headers. There is no handshake and no
// session, so each request can land on a different replica. The stateless
// proofs use it because it shows every request and response as they are on
// the wire, including the X-Served-By header.
package mcpraw

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"os"
	"slices"
	"strings"
	"sync/atomic"
	"time"
)

// ProtocolVersion is the revision this client speaks.
const ProtocolVersion = "2026-07-28"

// Client sends MCP requests to one endpoint.
type Client struct {
	URL  string
	HTTP *http.Client
	// TokenFile, if set, holds a bearer token that is read again for every
	// request that asks for it (projected tokens are rotated on disk).
	TokenFile string
	// Version is the protocol revision to send; ProtocolVersion when empty.
	Version string
	Name    string // client name in _meta
	nextID  atomic.Int64
}

// RPCError is a JSON-RPC error object.
type RPCError struct {
	Code    int             `json:"code"`
	Message string          `json:"message"`
	Data    json.RawMessage `json:"data,omitempty"`
}

func (e *RPCError) Error() string { return fmt.Sprintf("JSON-RPC error %d: %s", e.Code, e.Message) }

// Response is one HTTP exchange.
type Response struct {
	Status    int
	ServedBy  string
	SessionID string // Mcp-Session-Id; a stateless server never sets it
	Result    json.RawMessage
	Error     *RPCError
	Body      []byte
	Latency   time.Duration
}

// OK reports whether the server answered with a JSON-RPC result.
func (r *Response) OK() bool { return r.Status == http.StatusOK && r.Error == nil && r.Result != nil }

// Describe summarizes a failed response in one line.
func (r *Response) Describe() string {
	switch {
	case r.Error != nil:
		return fmt.Sprintf("HTTP %d, %v", r.Status, r.Error)
	case r.Status != http.StatusOK:
		return fmt.Sprintf("HTTP %d: %s", r.Status, strings.TrimSpace(truncate(string(r.Body), 200)))
	default:
		return "ok"
	}
}

// Options change one request.
type Options struct {
	Auth   bool              // send the bearer token from TokenFile
	Header map[string]string // extra or overriding headers, for negative tests
}

// Call sends method with params (a JSON object; _meta is added). For
// tools/call, the Mcp-Name header is the tool name.
func (c *Client) Call(ctx context.Context, method string, params map[string]any, opts Options) (*Response, error) {
	version := c.Version
	if version == "" {
		version = ProtocolVersion
	}
	p := map[string]any{}
	for k, v := range params {
		p[k] = v
	}
	meta, _ := p["_meta"].(map[string]any)
	if meta == nil {
		meta = map[string]any{}
	}
	meta["io.modelcontextprotocol/protocolVersion"] = version
	meta["io.modelcontextprotocol/clientCapabilities"] = map[string]any{"elicitation": map[string]any{"form": map[string]any{}}}
	meta["io.modelcontextprotocol/clientInfo"] = map[string]any{"name": c.clientName(), "version": "1.0.0"}
	p["_meta"] = meta
	body, err := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": c.nextID.Add(1), "method": method, "params": p})
	if err != nil {
		return nil, err
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.URL, bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	req.Header.Set("Mcp-Protocol-Version", version)
	req.Header.Set("Mcp-Method", method)
	if name, ok := params["name"].(string); ok && method == "tools/call" {
		req.Header.Set("Mcp-Name", name)
	}
	if opts.Auth {
		tok, err := c.token()
		if err != nil {
			return nil, err
		}
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	for k, v := range opts.Header {
		if v == "" {
			req.Header.Del(k)
		} else {
			req.Header.Set(k, v)
		}
	}

	hc := c.HTTP
	if hc == nil {
		hc = http.DefaultClient
	}
	start := time.Now()
	resp, err := hc.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	out := &Response{
		Status:    resp.StatusCode,
		ServedBy:  resp.Header.Get("X-Served-By"),
		SessionID: resp.Header.Get("Mcp-Session-Id"),
		Body:      raw,
		Latency:   time.Since(start),
	}
	if err != nil {
		return out, err
	}
	msg := raw
	if mt, _, _ := mime.ParseMediaType(resp.Header.Get("Content-Type")); mt == "text/event-stream" {
		msg = lastSSEData(raw)
	}
	var env struct {
		Result json.RawMessage `json:"result"`
		Error  *RPCError       `json:"error"`
	}
	if len(bytes.TrimSpace(msg)) > 0 && json.Unmarshal(msg, &env) == nil {
		out.Result, out.Error = env.Result, env.Error
	}
	return out, nil
}

// CallTool calls a tool. A retry of a multi round-trip request passes the
// approver's answers and the server's requestState.
func (c *Client) CallTool(ctx context.Context, name string, args map[string]any, inputResponses map[string]any, requestState string, opts Options) (*Response, error) {
	p := map[string]any{"name": name, "arguments": args}
	if inputResponses != nil {
		p["inputResponses"] = inputResponses
	}
	if requestState != "" {
		p["requestState"] = requestState
	}
	return c.Call(ctx, "tools/call", p, opts)
}

// ToolResult is the part of a tools/call result the proofs look at.
type ToolResult struct {
	ResultType        string                        `json:"resultType"`
	IsError           bool                          `json:"isError"`
	Content           []struct{ Type, Text string } `json:"content"`
	StructuredContent json.RawMessage               `json:"structuredContent"`
	InputRequests     map[string]json.RawMessage    `json:"inputRequests"`
	RequestState      string                        `json:"requestState"`
}

// Text joins the text content blocks.
func (t *ToolResult) Text() string {
	var parts []string
	for _, c := range t.Content {
		if c.Type == "text" {
			parts = append(parts, c.Text)
		}
	}
	return strings.Join(parts, "\n")
}

// DecodeTool decodes a tools/call result. It fails when the server answered
// with an HTTP or JSON-RPC error instead.
func DecodeTool(r *Response) (*ToolResult, error) {
	if !r.OK() {
		return nil, errors.New(r.Describe())
	}
	var t ToolResult
	if err := json.Unmarshal(r.Result, &t); err != nil {
		return nil, fmt.Errorf("decoding tool result: %w", err)
	}
	return &t, nil
}

// Negotiate asks the server which revisions it supports (server/discover) and
// picks this client's revision when the server lists it.
func (c *Client) Negotiate(ctx context.Context) (string, error) {
	r, err := c.Call(ctx, "server/discover", map[string]any{}, Options{})
	if err != nil {
		return "", err
	}
	if !r.OK() {
		return "", fmt.Errorf("server/discover: %s", r.Describe())
	}
	var d struct {
		SupportedVersions []string `json:"supportedVersions"`
	}
	if err := json.Unmarshal(r.Result, &d); err != nil {
		return "", err
	}
	want := c.Version
	if want == "" {
		want = ProtocolVersion
	}
	if !slices.Contains(d.SupportedVersions, want) {
		return "", fmt.Errorf("the server doesn't offer the sessionless protocol this client speaks")
	}
	return want, nil
}

func (c *Client) clientName() string {
	if c.Name != "" {
		return c.Name
	}
	return "mcpraw"
}

func (c *Client) token() (string, error) {
	if c.TokenFile == "" {
		return "", errors.New("no token file configured")
	}
	b, err := os.ReadFile(c.TokenFile)
	if err != nil {
		return "", fmt.Errorf("reading token: %w", err)
	}
	return strings.TrimSpace(string(b)), nil
}

// lastSSEData returns the data of the last event in an SSE body.
func lastSSEData(raw []byte) []byte {
	var last, cur []byte
	sc := bufio.NewScanner(bytes.NewReader(raw))
	sc.Buffer(make([]byte, 0, 64<<10), 8<<20)
	for sc.Scan() {
		line := sc.Bytes()
		switch {
		case bytes.HasPrefix(line, []byte("data:")):
			cur = append(cur, bytes.TrimSpace(line[5:])...)
		case len(line) == 0 && len(cur) > 0:
			last, cur = cur, nil
		}
	}
	if len(cur) > 0 {
		last = cur
	}
	return last
}

func truncate(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n] + "..."
}
