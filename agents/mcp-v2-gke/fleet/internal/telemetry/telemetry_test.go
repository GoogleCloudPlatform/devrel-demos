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

package telemetry

import (
	"context"
	"net/http"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

const (
	traceID      = "4bf92f3577b34da6a3ce929d0e0e4736"
	parentSpanID = "00f067aa0ba902b7"
	traceparent  = "00-" + traceID + "-" + parentSpanID + "-01"
)

func recorder(t *testing.T) *tracetest.SpanRecorder {
	t.Helper()
	rec := tracetest.NewSpanRecorder()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(rec))
	prevTP, prevProp := otel.GetTracerProvider(), otel.GetTextMapPropagator()
	otel.SetTracerProvider(tp)
	otel.SetTextMapPropagator(propagation.TraceContext{})
	t.Cleanup(func() {
		otel.SetTracerProvider(prevTP)
		otel.SetTextMapPropagator(prevProp)
	})
	return rec
}

func attrs(s sdktrace.ReadOnlySpan) map[attribute.Key]attribute.Value {
	m := map[attribute.Key]attribute.Value{}
	for _, kv := range s.Attributes() {
		m[kv.Key] = kv.Value
	}
	return m
}

func TestToolSpanParentedFromMeta(t *testing.T) {
	rec := recorder(t)
	next := func(ctx context.Context, method string, req mcp.Request) (mcp.Result, error) {
		return &mcp.CallToolResult{InputRequests: mcp.InputRequestMap{"approve": &mcp.ElicitParams{Message: "ok?"}}}, nil
	}
	h := ToolSpans("fleet-ops-write-a")(next)
	req := &mcp.CallToolRequest{Params: &mcp.CallToolParamsRaw{
		Name: "apply_change_plan",
		Meta: mcp.Meta{"traceparent": traceparent},
	}}
	if _, err := h(context.Background(), "tools/call", req); err != nil {
		t.Fatal(err)
	}
	spans := rec.Ended()
	if len(spans) != 1 {
		t.Fatalf("want 1 span, got %d", len(spans))
	}
	s := spans[0]
	if s.Name() != "tools/call apply_change_plan" {
		t.Errorf("name %q", s.Name())
	}
	if s.SpanContext().TraceID().String() != traceID || s.Parent().SpanID().String() != parentSpanID || !s.Parent().IsRemote() {
		t.Errorf("span is not a child of the _meta traceparent: trace %s parent %s", s.SpanContext().TraceID(), s.Parent().SpanID())
	}
	a := attrs(s)
	if a[AttrToolName].AsString() != "apply_change_plan" || a[AttrRound].AsInt64() != 1 ||
		a[AttrPodName].AsString() != "fleet-ops-write-a" || a[AttrResult].AsString() != "input_required" {
		t.Errorf("attributes %v", a)
	}
}

func TestToolSpanRoundTwoAndHeaderFallback(t *testing.T) {
	rec := recorder(t)
	next := func(ctx context.Context, method string, req mcp.Request) (mcp.Result, error) {
		return &mcp.CallToolResult{IsError: true}, nil
	}
	h := ToolSpans("fleet-ops-write-b")(next)
	req := &mcp.CallToolRequest{
		Params: &mcp.CallToolParamsRaw{Name: "apply_change_plan", RequestState: "state"},
		Extra:  &mcp.RequestExtra{Header: http.Header{"Traceparent": {traceparent}}},
	}
	if _, err := h(context.Background(), "tools/call", req); err != nil {
		t.Fatal(err)
	}
	s := rec.Ended()[0]
	if s.Parent().SpanID().String() != parentSpanID {
		t.Errorf("no parent from the HTTP traceparent header: %s", s.Parent().SpanID())
	}
	if attrs(s)[AttrRound].AsInt64() != 2 || s.Status().Code.String() != "Error" {
		t.Errorf("round %v status %v", attrs(s)[AttrRound], s.Status())
	}

	// Other methods get no tool span.
	if _, err := h(context.Background(), "tools/list", &mcp.ListToolsRequest{}); err != nil {
		t.Fatal(err)
	}
	if len(rec.Ended()) != 1 {
		t.Errorf("tools/list opened a tool span")
	}
}

func TestSetupIsANoOpWithoutAnEndpoint(t *testing.T) {
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
	if Enabled() {
		t.Fatal("Enabled without an endpoint")
	}
	shutdown, err := Setup(context.Background(), "fleet-ops", "test", "pod")
	if err != nil {
		t.Fatal(err)
	}
	if err := shutdown(context.Background()); err != nil {
		t.Fatal(err)
	}
}
