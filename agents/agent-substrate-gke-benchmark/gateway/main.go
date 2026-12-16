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
	"bufio"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	ateapi "go.ate.dev/substrate/api/ateapi/v1"
	"golang.org/x/oauth2"
	"golang.org/x/oauth2/google"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/status"
)

// fileTokenCreds re-reads the kubelet-projected ServiceAccount token on every
// gRPC RPC so automatic token rotation never breaks control-plane calls.
type fileTokenCreds struct {
	path string
}

func (f fileTokenCreds) GetRequestMetadata(_ context.Context, _ ...string) (map[string]string, error) {
	raw, err := os.ReadFile(f.path)
	if err != nil {
		return nil, fmt.Errorf("read service account token %s: %w", f.path, err)
	}
	return map[string]string{
		"authorization": "Bearer " + strings.TrimSpace(string(raw)),
	}, nil
}

func (f fileTokenCreds) RequireTransportSecurity() bool { return true }

// ActivityTracker records in-flight requests and last-active timestamps per
// Actor so a background loop can invoke Control.SuspendActor once idle.
type ActivityTracker struct {
	mu       sync.Mutex
	inFlight map[string]int
	lastSeen map[string]time.Time
	nowFunc  func() time.Time
}

func NewActivityTracker() *ActivityTracker {
	return &ActivityTracker{
		inFlight: make(map[string]int),
		lastSeen: make(map[string]time.Time),
		nowFunc:  time.Now,
	}
}

func (t *ActivityTracker) Begin(actorKey string) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.inFlight[actorKey]++
	t.lastSeen[actorKey] = t.nowFunc()
}

func (t *ActivityTracker) End(actorKey string) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.inFlight[actorKey] > 0 {
		t.inFlight[actorKey]--
	}
	t.lastSeen[actorKey] = t.nowFunc()
}

func (t *ActivityTracker) Touch(actorKey string) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.lastSeen[actorKey] = t.nowFunc()
}

// IdleActors returns keys with zero in-flight work idle for at least idleAfter.
func (t *ActivityTracker) IdleActors(idleAfter time.Duration) []string {
	t.mu.Lock()
	defer t.mu.Unlock()
	cutoff := t.nowFunc().Add(-idleAfter)
	var out []string
	for k, ts := range t.lastSeen {
		if t.inFlight[k] == 0 && !ts.After(cutoff) {
			out = append(out, k)
		}
	}
	return out
}

func (t *ActivityTracker) IsIdle(actorKey string, idleAfter time.Duration) bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	ts, ok := t.lastSeen[actorKey]
	if !ok {
		return false
	}
	return t.inFlight[actorKey] == 0 && !ts.After(t.nowFunc().Add(-idleAfter))
}

func (t *ActivityTracker) Forget(actorKey string) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.inFlight[actorKey] == 0 {
		delete(t.lastSeen, actorKey)
		delete(t.inFlight, actorKey)
	}
}

func (t *ActivityTracker) TrackedCount() int {
	t.mu.Lock()
	defer t.mu.Unlock()
	return len(t.lastSeen)
}

type BenchStats struct {
	ActorRequests  atomic.Int64
	GenAIRequests  atomic.Int64
	GenAI429s      atomic.Int64
	GenAI5xxs      atomic.Int64
	IdleSuspendsOK atomic.Int64
	IdleSuspendErr atomic.Int64
}

type GatewayConfig struct {
	ListenAddr           string
	AteAPIAddr           string
	RouterHTTPSAddr      string
	RouterConnectAddr    string
	ActorPort            string // "80" uses RouterHTTPSAddr; non-80 (e.g. "8080") uses RouterConnectAddr CONNECT
	Atespace             string
	TemplateName         string
	CredsDir             string
	IdleAfter            time.Duration
	IdleCheckEvery       time.Duration
	GatewayHost          string
	GenAIProject         string
	GenAILocation        string
	GenAIUpstreamBaseURL string // Optional test override; defaults to Gemini platform endpoint
}

type contextKey string

const actorHeaderKey contextKey = "actorHeader"

var validActorNameRe = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,62}$`)

type Gateway struct {
	cfg              GatewayConfig
	ctrl             ateapi.ControlClient
	tracker          *ActivityTracker
	routerTLS        *tls.Config
	egressRules      []*ateapi.EgressRule
	genaiTokens      oauth2.TokenSource
	genaiPathRe      *regexp.Regexp
	stats            BenchStats
	ensuredActors    sync.Map // actorName -> struct{}; avoids 2 write RPCs per request
	sweepingMu       sync.Mutex
	sweeping         map[string]bool
	backoffUntil     map[string]time.Time
	backoffStep      map[string]int
	transportsOnce   sync.Once
	transport80      *http.Transport
	transportConnect *http.Transport
	genaiTransport   *http.Transport
	drainSem         chan struct{}
}

func (g *Gateway) ensureTransports() {
	g.transportsOnce.Do(func() {
		base, ok := http.DefaultTransport.(*http.Transport)
		if ok {
			g.transport80 = base.Clone()
			g.genaiTransport = base.Clone()
		} else {
			g.transport80 = &http.Transport{}
			g.genaiTransport = &http.Transport{}
		}
		g.transport80.TLSClientConfig = g.routerTLS
		g.transport80.MaxIdleConns = 1000
		g.transport80.MaxIdleConnsPerHost = 100
		g.transport80.IdleConnTimeout = 90 * time.Second

		g.genaiTransport.MaxIdleConns = 256
		g.genaiTransport.MaxIdleConnsPerHost = 128

		g.transportConnect = &http.Transport{
			DisableKeepAlives: true,
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				targetHeader, _ := ctx.Value(actorHeaderKey).(string)
				return g.dialActorViaConnect(ctx, targetHeader, g.cfg.ActorPort)
			},
		}
		g.drainSem = make(chan struct{}, 32)
	})
}

func buildGenAIPathAllowlist(project, location string) *regexp.Regexp {
	if project == "" || location == "" {
		return nil
	}
	pattern := fmt.Sprintf(
		`^/v1(?:beta1)?/projects/%s/locations/%s/publishers/google/models/[a-zA-Z0-9._-]+:(?:generateContent|streamGenerateContent)$`,
		regexp.QuoteMeta(project),
		regexp.QuoteMeta(location),
	)
	return regexp.MustCompile(pattern)
}

func genaiUpstreamURL(cfg GatewayConfig) (*url.URL, error) {
	if cfg.GenAIUpstreamBaseURL != "" {
		return url.Parse(cfg.GenAIUpstreamBaseURL)
	}
	if cfg.GenAILocation == "" || cfg.GenAILocation == "global" {
		return url.Parse("https://aiplatform.googleapis.com")
	}
	return url.Parse(fmt.Sprintf("https://%s-aiplatform.googleapis.com", cfg.GenAILocation))
}

// buildDefaultEgressRules enforces strict Actor Boundary isolation:
// Actors have ZERO direct internet or metadata egress. They may only call
// agent-gateway:8080 (for /genai model inference and /internal/drain),
// with atenet-egress replacing Authorization with a Substrate-minted Actor JWT.
func buildDefaultEgressRules(cfg GatewayConfig) []*ateapi.EgressRule {
	if cfg.GatewayHost == "" {
		return nil
	}
	return []*ateapi.EgressRule{
		{
			Http: &ateapi.HttpRule{
				Hostnames: []string{cfg.GatewayHost},
				Ports:     &ateapi.Ports{Numbers: []int32{8080}},
				Effects: &ateapi.HttpRuleEffects{
					ReplaceHeaders: []*ateapi.CredentialHeader{
						{
							Header: "Authorization",
							Prefix: "Bearer ",
							ActorJwt: &ateapi.ActorJwtSource{
								Audiences:         []string{"https://" + cfg.GatewayHost},
								ExpirationSeconds: 900,
							},
						},
					},
				},
			},
		},
	}
}

// EnsureActor idempotently creates the Actor (in SUSPENDED state) and its
// singleton default EgressPolicy, caching ensured Actors in-memory so steady-state
// turns do not hammer ate-api-server with redundant write RPCs on every request.
func (g *Gateway) EnsureActor(ctx context.Context, actorName string) error {
	if _, ok := g.ensuredActors.Load(actorName); ok {
		return nil
	}
	_, err := g.ctrl.CreateActor(ctx, &ateapi.CreateActorRequest{
		Actor: &ateapi.Actor{
			Metadata: &ateapi.ResourceMetadata{
				Atespace: g.cfg.Atespace,
				Name:     actorName,
			},
			ActorTemplate: &ateapi.ObjectRef{
				Atespace: g.cfg.Atespace,
				Name:     g.cfg.TemplateName,
			},
		},
	})
	if err != nil && status.Code(err) != codes.AlreadyExists {
		return fmt.Errorf("create actor %s/%s: %w", g.cfg.Atespace, actorName, err)
	}

	_, err = g.ctrl.CreateActorEgressPolicy(ctx, &ateapi.CreateActorEgressPolicyRequest{
		Actor: &ateapi.ObjectRef{Atespace: g.cfg.Atespace, Name: actorName},
		EgressPolicy: &ateapi.EgressPolicy{
			Metadata: &ateapi.ResourceMetadata{
				Atespace: g.cfg.Atespace,
				Name:     "default",
			},
			Rules: g.egressRules,
		},
	})
	if err != nil && status.Code(err) != codes.AlreadyExists {
		return fmt.Errorf("create egress policy %s/%s: %w", g.cfg.Atespace, actorName, err)
	}
	g.ensuredActors.Store(actorName, struct{}{})
	return nil
}

func (g *Gateway) SuspendActor(ctx context.Context, actorName string, durableSync bool) error {
	mode := ateapi.DurabilityMode_DURABILITY_MODE_ASYNCHRONOUS
	if durableSync {
		mode = ateapi.DurabilityMode_DURABILITY_MODE_SYNCHRONOUS
	}
	_, err := g.ctrl.SuspendActor(ctx, &ateapi.SuspendActorRequest{
		Actor:   &ateapi.ObjectRef{Atespace: g.cfg.Atespace, Name: actorName},
		Options: &ateapi.SuspendOptions{Mode: mode},
	})
	return err
}

func (g *Gateway) RunIdleSweeper(ctx context.Context) {
	if g.cfg.IdleAfter <= 0 {
		return
	}
	checkEvery := g.cfg.IdleCheckEvery
	if checkEvery <= 0 {
		checkEvery = 250 * time.Millisecond
	}
	sem := make(chan struct{}, 32) // Bounded parallel suspends for high-density fleets
	ticker := time.NewTicker(checkEvery)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			now := time.Now()
			for _, actorName := range g.tracker.IdleActors(g.cfg.IdleAfter) {
				g.sweepingMu.Lock()
				if g.sweeping == nil {
					g.sweeping = make(map[string]bool)
				}
				if g.backoffUntil == nil {
					g.backoffUntil = make(map[string]time.Time)
					g.backoffStep = make(map[string]int)
				}
				if g.sweeping[actorName] || now.Before(g.backoffUntil[actorName]) {
					g.sweepingMu.Unlock()
					continue
				}
				g.sweeping[actorName] = true
				g.sweepingMu.Unlock()

				select {
				case sem <- struct{}{}:
				default:
					g.sweepingMu.Lock()
					delete(g.sweeping, actorName)
					g.sweepingMu.Unlock()
					continue
				}
				go func(name string) {
					defer func() {
						<-sem
						g.sweepingMu.Lock()
						delete(g.sweeping, name)
						g.sweepingMu.Unlock()
					}()
					if !g.tracker.IsIdle(name, g.cfg.IdleAfter) {
						return
					}
					sctx, cancel := context.WithTimeout(ctx, 20*time.Second)
					err := g.SuspendActor(sctx, name, false)
					cancel()
					if err != nil {
						code := status.Code(err)
						if code == codes.FailedPrecondition || code == codes.NotFound || code == codes.InvalidArgument {
							log.Printf("idle suspend %s/%s skipped (%v); forgetting actor", g.cfg.Atespace, name, code)
							if code == codes.NotFound {
								g.ensuredActors.Delete(name)
							}
							g.sweepingMu.Lock()
							delete(g.backoffUntil, name)
							delete(g.backoffStep, name)
							g.sweepingMu.Unlock()
							g.tracker.Forget(name)
							return
						}
						g.stats.IdleSuspendErr.Add(1)
						// Exponential backoff (2s, 4s, 8s, 16s, max 30s) prevents tight-loop
						// suspend storms from starving ate-api-server under peak load.
						g.sweepingMu.Lock()
						step := g.backoffStep[name]
						delay := min(time.Duration(2<<min(step, 4))*time.Second, 30*time.Second)
						g.backoffStep[name] = step + 1
						g.backoffUntil[name] = time.Now().Add(delay)
						g.sweepingMu.Unlock()
						log.Printf("idle suspend %s/%s failed (retry in %s): %v", g.cfg.Atespace, name, delay, err)
						return
					}
					g.stats.IdleSuspendsOK.Add(1)
					g.sweepingMu.Lock()
					delete(g.backoffUntil, name)
					delete(g.backoffStep, name)
					g.sweepingMu.Unlock()
					log.Printf("idle suspended %s/%s", g.cfg.Atespace, name)
					g.tracker.Forget(name)
				}(actorName)
			}
		}
	}
}

// connectDialer opens an mTLS HTTP CONNECT tunnel through atenet-router:8444
// to reach an Actor listening on an unprivileged non-80 port (e.g. 8080).
func (g *Gateway) dialActorViaConnect(ctx context.Context, targetActor, actorPort string) (net.Conn, error) {
	d := &tls.Dialer{Config: g.routerTLS}
	conn, err := d.DialContext(ctx, "tcp", g.cfg.RouterConnectAddr)
	if err != nil {
		return nil, fmt.Errorf("dial atenet-router CONNECT %s: %w", g.cfg.RouterConnectAddr, err)
	}
	if deadline, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(deadline)
	} else {
		_ = conn.SetDeadline(time.Now().Add(30 * time.Second))
	}
	authority := "actor-upstream:" + actorPort
	req := &http.Request{
		Method: http.MethodConnect,
		URL:    &url.URL{Opaque: authority},
		Host:   authority,
		Header: http.Header{
			"Ate-Target-Actor": []string{targetActor},
		},
	}
	if err := req.Write(conn); err != nil {
		_ = conn.Close()
		return nil, fmt.Errorf("write CONNECT request: %w", err)
	}
	br := bufio.NewReader(conn)
	resp, err := http.ReadResponse(br, req)
	if err != nil {
		_ = conn.Close()
		return nil, fmt.Errorf("read CONNECT response: %w", err)
	}
	if resp.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		_ = resp.Body.Close()
		_ = conn.Close()
		return nil, fmt.Errorf("CONNECT rejected (%d): %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	_ = conn.SetDeadline(time.Time{})
	return &bufferedConn{Conn: conn, r: br}, nil
}

type bufferedConn struct {
	net.Conn
	r *bufio.Reader
}

func (b *bufferedConn) Read(p []byte) (int, error) { return b.r.Read(p) }

type statusRecorder struct {
	http.ResponseWriter
	status     int
	bodyPrefix []byte
}

func (sr *statusRecorder) WriteHeader(code int) {
	sr.status = code
	sr.ResponseWriter.WriteHeader(code)
}

func (sr *statusRecorder) Write(p []byte) (int, error) {
	if sr.status >= 500 && len(sr.bodyPrefix) < 256 {
		rem := 256 - len(sr.bodyPrefix)
		if len(p) < rem {
			rem = len(p)
		}
		sr.bodyPrefix = append(sr.bodyPrefix, p[:rem]...)
	}
	return sr.ResponseWriter.Write(p)
}

// shouldForgetOnError returns true only when an HTTP 503 came from a capacity
// rejection ("no worker has room") where the Actor never started resuming.
// In Agent Substrate v1.0.1+ (#3361), slow resumes return
// "503 actor <ref> is still resuming, retry" while the resume continues in the
// background; those Actors MUST stay tracked so RunIdleSweeper suspends them.
func (sr *statusRecorder) shouldForgetOnError() bool {
	if sr.status != http.StatusServiceUnavailable {
		return false
	}
	body := strings.ToLower(string(sr.bodyPrefix))
	if strings.Contains(body, "still resuming") {
		return false
	}
	return strings.Contains(body, "no worker has room")
}

func (g *Gateway) proxyToActor(w http.ResponseWriter, r *http.Request, actorName, subPath string) {
	// Security: strip any externally supplied ate-target-actor header to prevent spoofing.
	r.Header.Del("Ate-Target-Actor")

	if err := g.EnsureActor(r.Context(), actorName); err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}

	targetHeader := g.cfg.Atespace + "/" + actorName
	g.tracker.Begin(actorName)
	sr := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
	defer func() {
		g.tracker.End(actorName)
		if sr.shouldForgetOnError() {
			g.tracker.Forget(actorName)
		}
	}()

	g.ensureTransports()
	var transport *http.Transport
	var targetURL *url.URL
	if g.cfg.ActorPort == "80" {
		targetURL = &url.URL{Scheme: "https", Host: g.cfg.RouterHTTPSAddr}
		transport = g.transport80
	} else {
		targetURL = &url.URL{Scheme: "http", Host: "actor-upstream:" + g.cfg.ActorPort}
		transport = g.transportConnect
		ctx := context.WithValue(r.Context(), actorHeaderKey, targetHeader)
		r = r.WithContext(ctx)
	}

	proxy := &httputil.ReverseProxy{
		Transport: transport,
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(targetURL)
			pr.Out.URL.Path = subPath
			pr.Out.URL.RawQuery = r.URL.RawQuery
			pr.Out.Header.Set("ate-target-actor", targetHeader)
		},
	}
	proxy.ServeHTTP(sr, r)
}

func (g *Gateway) proxyToGenAI(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "only POST generateContent is permitted", http.StatusMethodNotAllowed)
		return
	}
	genaiPath := strings.TrimPrefix(r.URL.Path, "/genai")
	if strings.Contains(genaiPath, "..") || g.genaiPathRe == nil || !g.genaiPathRe.MatchString(genaiPath) {
		log.Printf("blocked disallowed /genai path: %q", genaiPath)
		http.Error(w, "disallowed Gemini platform path", http.StatusForbidden)
		return
	}
	if g.genaiTokens == nil {
		http.Error(w, "Gemini platform ADC token source not initialized", http.StatusServiceUnavailable)
		return
	}
	tok, err := g.genaiTokens.Token()
	if err != nil {
		log.Printf("mint Gemini platform ADC token failed: %v", err)
		http.Error(w, "failed to acquire Gemini platform credentials", http.StatusBadGateway)
		return
	}
	upstream, err := genaiUpstreamURL(g.cfg)
	if err != nil {
		http.Error(w, "invalid Gemini platform upstream URL", http.StatusInternalServerError)
		return
	}

	g.ensureTransports()
	g.stats.GenAIRequests.Add(1)
	// Production deployments should also validate the incoming Actor JWT in
	// r.Header.Get("Authorization") against ate-idp-server JWKS for per-actor quotas.
	proxy := &httputil.ReverseProxy{
		Transport: g.genaiTransport,
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(upstream)
			pr.Out.Host = upstream.Host
			pr.Out.URL.Path = genaiPath
			pr.Out.URL.RawQuery = r.URL.RawQuery
			pr.Out.Header.Del("x-goog-api-key")
			pr.Out.Header.Set("Authorization", "Bearer "+tok.AccessToken)
		},
		ModifyResponse: func(resp *http.Response) error {
			if resp.StatusCode == http.StatusTooManyRequests {
				g.stats.GenAI429s.Add(1)
			} else if resp.StatusCode >= 500 {
				g.stats.GenAI5xxs.Add(1)
			}
			return nil
		},
	}
	proxy.ServeHTTP(w, r)
}

func (g *Gateway) Handler() http.Handler {
	g.ensureTransports()
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"status":"ok"}`))
	})

	// /metrics/bench exposes lightweight JSON counters for benchmark harvesting.
	mux.HandleFunc("/metrics/bench", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		tracked := 0
		if g.tracker != nil {
			tracked = g.tracker.TrackedCount()
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"actor_requests":   g.stats.ActorRequests.Load(),
			"genai_requests":   g.stats.GenAIRequests.Load(),
			"genai_429s":       g.stats.GenAI429s.Load(),
			"genai_5xxs":       g.stats.GenAI5xxs.Load(),
			"idle_suspends_ok": g.stats.IdleSuspendsOK.Load(),
			"idle_suspend_err": g.stats.IdleSuspendErr.Load(),
			"tracked_actors":   tracked,
		})
	})

	// /internal/drain is invoked by an Actor's non-exiting SIGTERM handler so
	// Worker drains checkpoint synchronously rather than crashing the Actor.
	mux.HandleFunc("/internal/drain", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var payload struct {
			Atespace string `json:"atespace"`
			Actor    string `json:"actor"`
		}
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil || payload.Actor == "" {
			http.Error(w, "invalid drain payload", http.StatusBadRequest)
			return
		}
		// Production deployments should also validate the Actor JWT in Authorization
		// against ate-idp-server JWKS and enforce payload.Actor == sub.
		//
		// CRITICAL: NEVER pass r.Context() to SuspendActor! Checkpointing the Actor
		// freezes/closes the Actor's own outbound TCP socket to /internal/drain,
		// aborting the RPC and leaving the Actor stuck in ACTOR_STATE_SUSPENDING,
		// which then transitions to ACTOR_STATE_CRASHED ("worker pod went away")
		// once the draining Worker Pod exits.
		// Respond 202 Accepted immediately and run SYNCHRONOUS suspend on a detached context.
		g.tracker.Forget(payload.Actor)
		actorName := payload.Actor
		select {
		case g.drainSem <- struct{}{}:
		default:
			http.Error(w, "drain concurrency limit reached", http.StatusServiceUnavailable)
			return
		}
		go func() {
			defer func() { <-g.drainSem }()
			sctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
			defer cancel()
			if err := g.SuspendActor(sctx, actorName, true); err != nil {
				log.Printf("drain sync suspend %s/%s failed: %v", g.cfg.Atespace, actorName, err)
				return
			}
			log.Printf("drain sync suspended %s/%s", g.cfg.Atespace, actorName)
		}()
		w.WriteHeader(http.StatusAccepted)
		_, _ = w.Write([]byte(`{"accepted":true,"mode":"synchronous"}`))
	})

	// /genai/ is the governed Model Proxy for keyless Actors:
	// enforces a strict Gemini platform generateContent path allowlist and attaches
	// short-lived GKE Workload Identity (ADC) OAuth2 tokens outside the sandbox.
	mux.HandleFunc("/genai/", g.proxyToGenAI)

	// /actors/<actorName>/<rest...> routes requests to a specific Actor.
	mux.HandleFunc("/actors/", func(w http.ResponseWriter, r *http.Request) {
		trimmed := strings.TrimPrefix(r.URL.Path, "/actors/")
		parts := strings.SplitN(trimmed, "/", 2)
		if len(parts) < 1 || parts[0] == "" {
			http.Error(w, "missing actor name in /actors/<name>/<path>", http.StatusBadRequest)
			return
		}
		actorName := parts[0]
		if !validActorNameRe.MatchString(actorName) {
			http.Error(w, "invalid actor name", http.StatusBadRequest)
			return
		}
		subPath := "/"
		if len(parts) == 2 {
			subPath = "/" + parts[1]
		}
		g.stats.ActorRequests.Add(1)
		g.proxyToActor(w, r, actorName, subPath)
	})
	return mux
}

// loadTLSConfigs returns separate TLS configs for ate-api-server and atenet-router.
//
// IMPORTANT: ate-api-server ignores any bearer token when a client presents a
// podCertificate, authenticating the caller as user:spiffe://... instead of
// user:system:serviceaccount:... Keeping apiTLS without GetClientCertificate
// ensures bearer-token auth matches system:serviceaccount bindings cleanly,
// while routerTLS presents the dynamically-reloaded podCertificate for mTLS.
func loadTLSConfigs(credsDir string) (apiTLS, routerTLS *tls.Config, err error) {
	caBytes, err := os.ReadFile(credsDir + "/trust-bundle.pem")
	if err != nil {
		return nil, nil, fmt.Errorf("read trust-bundle.pem: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caBytes) {
		return nil, nil, errors.New("trust-bundle.pem contained no valid certificates")
	}
	bundlePath := credsDir + "/credential-bundle.pem"
	apiTLS = &tls.Config{
		MinVersion: tls.VersionTLS12,
		RootCAs:    pool,
	}
	var certMu sync.Mutex
	var cachedCert *tls.Certificate
	var cachedAt time.Time
	routerTLS = &tls.Config{
		MinVersion: tls.VersionTLS12,
		RootCAs:    pool,
		// Reload projected podCertificate every 60s so kubelet cert rotations
		// take effect without restarting the Gateway Pod or hitting disk per dial.
		GetClientCertificate: func(*tls.CertificateRequestInfo) (*tls.Certificate, error) {
			certMu.Lock()
			defer certMu.Unlock()
			if cachedCert != nil && time.Since(cachedAt) < 60*time.Second {
				return cachedCert, nil
			}
			cert, err := tls.LoadX509KeyPair(bundlePath, bundlePath)
			if err != nil {
				return nil, fmt.Errorf("reload podCertificate %s: %w", bundlePath, err)
			}
			cachedCert = &cert
			cachedAt = time.Now()
			return cachedCert, nil
		},
	}
	return apiTLS, routerTLS, nil
}

func envOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func main() {
	idleAfter, err := time.ParseDuration(envOr("IDLE_AFTER", "15s"))
	if err != nil {
		log.Fatalf("invalid IDLE_AFTER: %v", err)
	}
	cfg := GatewayConfig{
		ListenAddr:           envOr("LISTEN_ADDR", ":8080"),
		AteAPIAddr:           envOr("ATE_API_ADDR", "api.ate-system.svc:443"),
		RouterHTTPSAddr:      envOr("ROUTER_HTTPS_ADDR", "atenet-router.ate-system.svc:443"),
		RouterConnectAddr:    envOr("ROUTER_CONNECT_ADDR", "atenet-router.ate-system.svc:8444"),
		ActorPort:            envOr("ACTOR_PORT", "8080"),
		Atespace:             envOr("ATESPACE", "coding-agents"),
		TemplateName:         envOr("ACTOR_TEMPLATE", "adk-coder-v1"),
		CredsDir:             envOr("ATE_CREDS_DIR", "/var/run/ate"),
		IdleAfter:            idleAfter,
		IdleCheckEvery:       250 * time.Millisecond,
		GatewayHost:          envOr("GATEWAY_HOST", "agent-gateway.adk-substrate.svc.cluster.local"),
		GenAIProject:         envOr("GENAI_PROJECT", ""),
		GenAILocation:        envOr("GENAI_LOCATION", "global"),
		GenAIUpstreamBaseURL: envOr("GENAI_UPSTREAM_BASE_URL", ""),
	}

	apiTLS, routerTLS, err := loadTLSConfigs(cfg.CredsDir)
	if err != nil {
		log.Fatalf("load TLS config: %v", err)
	}
	conn, err := grpc.NewClient(
		cfg.AteAPIAddr,
		grpc.WithTransportCredentials(credentials.NewTLS(apiTLS)),
		grpc.WithPerRPCCredentials(fileTokenCreds{path: cfg.CredsDir + "/ate-api-token"}),
	)
	if err != nil {
		log.Fatalf("dial ateapi %s: %v", cfg.AteAPIAddr, err)
	}
	defer func() {
		if err := conn.Close(); err != nil {
			log.Printf("close ateapi conn: %v", err)
		}
	}()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var genaiTokens oauth2.TokenSource
	if cfg.GenAIUpstreamBaseURL != "" {
		// Tier 1 deterministic benchmark mode: in-cluster bench-router mock upstream.
		genaiTokens = oauth2.StaticTokenSource(&oauth2.Token{AccessToken: "bench-mock-upstream-token"})
	} else if ts, tsErr := google.DefaultTokenSource(ctx, "https://www.googleapis.com/auth/cloud-platform"); tsErr != nil {
		log.Printf("WARNING: Gemini platform ADC token source unavailable (%v); /genai calls will return 503", tsErr)
	} else {
		genaiTokens = ts
	}

	gw := &Gateway{
		cfg:         cfg,
		ctrl:        ateapi.NewControlClient(conn),
		tracker:     NewActivityTracker(),
		routerTLS:   routerTLS,
		egressRules: buildDefaultEgressRules(cfg),
		genaiTokens: genaiTokens,
		genaiPathRe: buildGenAIPathAllowlist(cfg.GenAIProject, cfg.GenAILocation),
	}

	go gw.RunIdleSweeper(ctx)

	log.Printf("agent-gateway listening on %s (atespace=%s template=%s actorPort=%s idleAfter=%s genai=%s/%s)",
		cfg.ListenAddr, cfg.Atespace, cfg.TemplateName, cfg.ActorPort, cfg.IdleAfter, cfg.GenAIProject, cfg.GenAILocation)
	if err := http.ListenAndServe(cfg.ListenAddr, gw.Handler()); err != nil {
		log.Fatalf("http server exited: %v", err)
	}
}
