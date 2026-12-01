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

// Package telemetry sets up tracing for fleet-ops: spans go to an OTLP/HTTP
// collector when OTEL_EXPORTER_OTLP_ENDPOINT (or the traces-only variant) is
// set, and nowhere otherwise. It also provides MCP middleware that opens one
// span per tool call, parented from the W3C trace context the client put in
// the request's _meta.
package telemetry

import (
	"context"
	"os"

	"github.com/modelcontextprotocol/go-sdk/mcp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
)

// Span attribute keys.
const (
	AttrToolName = "mcp.tool.name"
	AttrRound    = "mcp.round"
	AttrPodName  = "k8s.pod.name"
	AttrResult   = "mcp.result_type"
)

// Enabled reports whether an OTLP endpoint is configured.
func Enabled() bool {
	return os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT") != "" || os.Getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") != ""
}

// Setup installs the W3C trace context propagator and, when Enabled, a tracer
// provider that exports over OTLP/HTTP. The returned function flushes and stops
// the exporter.
func Setup(ctx context.Context, service, version, pod string) (func(context.Context) error, error) {
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
	if !Enabled() {
		return func(context.Context) error { return nil }, nil
	}
	exp, err := otlptracehttp.New(ctx)
	if err != nil {
		return nil, err
	}
	res, err := resource.New(ctx,
		resource.WithFromEnv(),
		resource.WithTelemetrySDK(),
		resource.WithAttributes(
			attribute.String("service.name", service),
			attribute.String("service.version", version),
			attribute.String(AttrPodName, pod),
		),
	)
	if err != nil {
		return nil, err
	}
	tp := sdktrace.NewTracerProvider(sdktrace.WithBatcher(exp), sdktrace.WithResource(res))
	otel.SetTracerProvider(tp)
	return tp.Shutdown, nil
}

// ToolSpans is MCP receiving middleware that wraps each tools/call in a span
// named "tools/call <tool>". The parent comes from _meta.traceparent (and
// tracestate) when the client sent one, else from the HTTP traceparent header.
// mcp.round is 2 for the retry of a multi round-trip request (it carries
// requestState), 1 otherwise.
func ToolSpans(pod string) mcp.Middleware {
	tracer := otel.Tracer("fleet-ops/mcp")
	return func(next mcp.MethodHandler) mcp.MethodHandler {
		return func(ctx context.Context, method string, req mcp.Request) (mcp.Result, error) {
			call, ok := req.(*mcp.CallToolRequest)
			if method != "tools/call" || !ok || call.Params == nil {
				return next(ctx, method, req)
			}
			p := call.Params
			round := 1
			if p.RequestState != "" || len(p.InputResponses) > 0 {
				round = 2
			}
			ctx, span := tracer.Start(Parent(ctx, p.Meta, call.Extra), "tools/call "+p.Name,
				trace.WithSpanKind(trace.SpanKindServer),
				trace.WithAttributes(
					attribute.String(AttrToolName, p.Name),
					attribute.Int(AttrRound, round),
					attribute.String(AttrPodName, pod),
				))
			defer span.End()
			res, err := next(ctx, method, req)
			if err != nil {
				span.RecordError(err)
				span.SetStatus(codes.Error, err.Error())
				return res, err
			}
			if r, ok := res.(*mcp.CallToolResult); ok && r != nil {
				switch {
				case r.NeedsInput() || r.InputRequests != nil:
					span.SetAttributes(attribute.String(AttrResult, "input_required"))
				case r.IsError:
					span.SetStatus(codes.Error, "tool returned an error")
				}
			}
			return res, err
		}
	}
}

// Parent returns ctx carrying the remote span context from meta (the request's
// _meta, keys "traceparent" and "tracestate"), or from the HTTP headers of the
// request when meta has none.
func Parent(ctx context.Context, meta mcp.Meta, extra *mcp.RequestExtra) context.Context {
	prop := otel.GetTextMapPropagator()
	carrier := propagation.MapCarrier{}
	for _, k := range []string{"traceparent", "tracestate"} {
		if v, ok := meta[k].(string); ok && v != "" {
			carrier[k] = v
		}
	}
	if carrier["traceparent"] != "" {
		return prop.Extract(ctx, carrier)
	}
	if extra != nil && extra.Header != nil {
		return prop.Extract(ctx, propagation.HeaderCarrier(extra.Header))
	}
	return ctx
}
