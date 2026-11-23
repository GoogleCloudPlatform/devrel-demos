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

// Command mcpload runs checks against fleet-ops and MCP Toolbox through the
// Gateway and writes JSON lines to stdout. It runs as a Kubernetes Job from the
// fleet image.
//
//	mcpload smoke --url URL           fleet-ops: tools/list and one read call
//	mcpload s1 --url URL ...          approval asked by one replica, applied by another
//	mcpload s2 --url URL ...          latency and errors while load ramps and the HPA scales
//	mcpload toolbox-smoke --url URL   Toolbox: tools/list and one search_runbooks call
//	mcpload s1b --url URL ...         Toolbox keeps answering while one replica is deleted
//
// s1 reads the projected token for fleet-ops from --token-file, and deletes the
// replica that asked for the approval through the Kubernetes API (in-cluster
// credentials). s2 reads the read backend's HPA and pods the same way, and s1b
// lists and deletes Toolbox pods the same way.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/mcpraw"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/proofs"
)

const usage = `usage: mcpload smoke|s1|s2|toolbox-smoke|s1b --url URL [flags]
run "mcpload <command> -h" for the flags of a command`

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, usage)
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	var err error
	switch os.Args[1] {
	case "smoke":
		err = smoke(ctx, os.Args[2:])
	case "s1":
		err = s1(ctx, os.Args[2:])
	case "s2":
		err = s2(ctx, os.Args[2:])
	case "toolbox-smoke":
		err = toolboxSmoke(ctx, os.Args[2:])
	case "s1b":
		err = s1b(ctx, os.Args[2:])
	default:
		fmt.Fprintln(os.Stderr, usage)
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "mcpload:", err)
		os.Exit(1)
	}
}

func client(url, tokenFile string) *mcpraw.Client {
	// Keep a connection per worker: S2 runs up to 64 workers, and closing
	// connections after each call would pile up sockets in TIME_WAIT.
	tr := http.DefaultTransport.(*http.Transport).Clone()
	tr.MaxIdleConns, tr.MaxIdleConnsPerHost = 512, 512
	return &mcpraw.Client{URL: url, TokenFile: tokenFile, Name: "mcpload", HTTP: &http.Client{Timeout: 30 * time.Second, Transport: tr}}
}

func smoke(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("smoke", flag.ExitOnError)
	url := fs.String("url", "", "MCP endpoint, for example http://GATEWAY_ADDRESS/mcp")
	service := fs.String("service", "chat-api", "service for the read call")
	_ = fs.Parse(args)
	if *url == "" {
		return errors.New("--url is required")
	}
	if err := proofs.Smoke(ctx, client(*url, ""), *service, os.Stdout); err != nil {
		return err
	}
	fmt.Println(`{"check":"smoke","pass":true}`)
	return nil
}

func s1(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("s1", flag.ExitOnError)
	url := fs.String("url", "", "MCP endpoint through the Gateway")
	tokenFile := fs.String("token-file", "/var/run/secrets/fleet-ops/token", "projected service account token with audience fleet-ops-write")
	otherTokenFile := fs.String("other-audience-token-file", "/var/run/secrets/other-audience/token",
		"a valid token issued for another audience, which fleet-ops must refuse (empty to skip)")
	namespace := fs.String("namespace", "fleet-ops", "namespace of the fleet-ops pods")
	writeLabel := fs.String("write-label", "app=fleet-ops-write", "label of the write backend's pods; only those are deleted")
	service := fs.String("service", "chat-api", "service for the no-op plan")
	replicas := fs.Int("replicas", 0, "current replicas of --service (0: ask get_service_health)")
	expiry := fs.Int("expiry-seconds", 2, "approval_ttl_seconds for the expired-state check")
	waitGone := fs.Duration("wait-gone", 2*time.Minute, "how long to wait for the deleted pod to disappear")
	retryFor := fs.Duration("retry-for", time.Minute, "how long round two may retry transport errors and 5xx")
	_ = fs.Parse(args)
	if *url == "" {
		return errors.New("--url is required")
	}
	kc, err := inCluster()
	if err != nil {
		return err
	}
	key, value, _ := strings.Cut(*writeLabel, "=")
	other := ""
	if *otherTokenFile != "" {
		b, err := os.ReadFile(*otherTokenFile)
		if err != nil {
			return fmt.Errorf("reading the other-audience token: %w", err)
		}
		other = strings.TrimSpace(string(b))
	}
	_, err = proofs.S1(ctx, proofs.S1Config{
		Client:             client(*url, *tokenFile),
		Pods:               pods{client: kc, namespace: *namespace, labelKey: key, labelValue: value},
		Service:            *service,
		Replicas:           *replicas,
		OtherAudienceToken: other,
		ExpirySeconds:      *expiry,
		WaitGone:           *waitGone,
		RetryFor:           *retryFor,
		Out:                os.Stdout,
	})
	return err
}

func s2(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("s2", flag.ExitOnError)
	url := fs.String("url", "", "MCP endpoint through the Gateway")
	service := fs.String("service", "chat-api", "argument of get_pod_status")
	duration := fs.Duration("duration", 10*time.Minute, "length of the ramp")
	start := fs.Int("start-workers", 4, "workers at the start")
	maxWorkers := fs.Int("max-workers", 64, "workers at the end")
	window := fs.Duration("window", 30*time.Second, "reporting window")
	think := fs.Duration("think", 100*time.Millisecond, "pause between one worker's calls")
	namespace := fs.String("namespace", "fleet-ops", "namespace of the read backend")
	hpa := fs.String("hpa", "fleet-ops-read", "HPA of the read backend (empty to skip)")
	readLabel := fs.String("read-label", "app=fleet-ops-read", "label of the read backend's pods")
	_ = fs.Parse(args)
	if *url == "" {
		return errors.New("--url is required")
	}
	if *start < 1 || *maxWorkers < *start || *window <= 0 || *duration <= 0 {
		return errors.New("need 1 <= --start-workers <= --max-workers and positive --window and --duration")
	}
	cfg := proofs.S2Config{
		Client: client(*url, ""), Service: *service, Duration: *duration,
		StartWorkers: *start, MaxWorkers: *maxWorkers, Window: *window, Think: *think, Out: os.Stdout,
	}
	if *hpa != "" {
		kc, err := inCluster()
		if err != nil {
			return err
		}
		cfg.Replicas = replicaWatcher{client: kc, namespace: *namespace, hpa: *hpa, selector: *readLabel}
	}
	_, err := proofs.S2(ctx, cfg)
	return err
}

func toolboxSmoke(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("toolbox-smoke", flag.ExitOnError)
	url := fs.String("url", "", "Toolbox MCP endpoint through the Gateway, for example http://GATEWAY_ADDRESS/toolbox/mcp")
	symptom := fs.String("symptom", "latency", "argument of search_runbooks")
	expect := fs.String("expect", "RB-104", "runbook id the search must return (empty: any)")
	_ = fs.Parse(args)
	if *url == "" {
		return errors.New("--url is required")
	}
	if err := proofs.ToolboxSmoke(ctx, client(*url, ""), *symptom, *expect, os.Stdout); err != nil {
		return err
	}
	fmt.Println(`{"check":"toolbox-smoke","pass":true}`)
	return nil
}

func s1b(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("s1b", flag.ExitOnError)
	url := fs.String("url", "", "Toolbox MCP endpoint through the Gateway")
	namespace := fs.String("namespace", "toolbox", "namespace of the Toolbox pods")
	label := fs.String("label", "app=toolbox", "label of the Toolbox pods; only those are deleted")
	symptom := fs.String("symptom", "latency", "argument of search_runbooks")
	expect := fs.String("expect", "RB-104", "runbook id every answer must contain (empty: any rows)")
	duration := fs.Duration("duration", 2*time.Minute, "how long to call; one pod is deleted halfway")
	interval := fs.Duration("interval", time.Second, "one call per interval")
	afterReady := fs.Duration("after-ready", 30*time.Second, "keep calling until the replacement pod has been ready this long")
	maxDuration := fs.Duration("max-duration", 5*time.Minute, "stop even if no replacement pod became ready")
	_ = fs.Parse(args)
	if *url == "" {
		return errors.New("--url is required")
	}
	if *duration <= 0 || *interval <= 0 {
		return errors.New("need positive --duration and --interval")
	}
	key, value, ok := strings.Cut(*label, "=")
	if !ok || key == "" || value == "" {
		return errors.New("--label must be KEY=VALUE")
	}
	kc, err := inCluster()
	if err != nil {
		return err
	}
	c := client(*url, "")
	c.Version = mcpraw.ProtocolVersion // pinned on purpose: no session, any replica can answer
	// A new connection for every call, so nothing below HTTP (a proxy picking a
	// backend per connection, or kube-proxy) ties the calls to one replica.
	tr := http.DefaultTransport.(*http.Transport).Clone()
	tr.DisableKeepAlives = true
	c.HTTP = &http.Client{Timeout: 30 * time.Second, Transport: tr}
	_, err = proofs.S1b(ctx, proofs.S1bConfig{
		Client:      c,
		Pods:        pods{client: kc, namespace: *namespace, labelKey: key, labelValue: value},
		Ready:       replicaWatcher{client: kc, namespace: *namespace, selector: *label},
		Tool:        "search_runbooks",
		Args:        map[string]any{"symptom": *symptom},
		Expect:      *expect,
		Duration:    *duration,
		Interval:    *interval,
		AfterReady:  *afterReady,
		MaxDuration: *maxDuration,
		RetryPause:  250 * time.Millisecond,
		CallTimeout: 10 * time.Second,
		Out:         os.Stdout,
	})
	return err
}

func inCluster() (kubernetes.Interface, error) {
	rc, err := rest.InClusterConfig()
	if err != nil {
		return nil, fmt.Errorf("kubernetes config (run in a pod): %w", err)
	}
	return kubernetes.NewForConfig(rc)
}

// pods deletes and watches pods in one namespace. It deletes only pods that
// carry the expected label (the write backend's for S1, Toolbox's for S1b).
type pods struct {
	client               kubernetes.Interface
	namespace            string
	labelKey, labelValue string
}

func (p pods) Delete(ctx context.Context, name string) error {
	pod, err := p.client.CoreV1().Pods(p.namespace).Get(ctx, name, metav1.GetOptions{})
	if err != nil {
		return err
	}
	if pod.Labels[p.labelKey] != p.labelValue {
		return fmt.Errorf("refusing to delete %s: it has no %s=%s label", name, p.labelKey, p.labelValue)
	}
	return p.client.CoreV1().Pods(p.namespace).Delete(ctx, name, metav1.DeleteOptions{})
}

func (p pods) Gone(ctx context.Context, name string) (bool, error) {
	_, err := p.client.CoreV1().Pods(p.namespace).Get(ctx, name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		return true, nil
	}
	return false, err
}

// replicaWatcher reads an HPA and the ready pods that match a selector (the
// read backend's for S2, Toolbox's for S1b).
type replicaWatcher struct {
	client         kubernetes.Interface
	namespace, hpa string
	selector       string
}

func (r replicaWatcher) HPA(ctx context.Context) (int32, int32, error) {
	h, err := r.client.AutoscalingV2().HorizontalPodAutoscalers(r.namespace).Get(ctx, r.hpa, metav1.GetOptions{})
	if err != nil {
		return 0, 0, err
	}
	return h.Status.CurrentReplicas, h.Status.DesiredReplicas, nil
}

func (r replicaWatcher) ReadyPods(ctx context.Context) (map[string]time.Time, error) {
	list, err := r.client.CoreV1().Pods(r.namespace).List(ctx, metav1.ListOptions{LabelSelector: r.selector})
	if err != nil {
		return nil, err
	}
	out := map[string]time.Time{}
	for _, p := range list.Items {
		if p.DeletionTimestamp != nil {
			continue
		}
		for _, c := range p.Status.Conditions {
			if c.Type == corev1.PodReady && c.Status == corev1.ConditionTrue {
				out[p.Name] = c.LastTransitionTime.Time
			}
		}
	}
	return out, nil
}
