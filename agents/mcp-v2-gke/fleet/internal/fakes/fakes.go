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

// Package fakes holds the fake fleet behind fleet-ops' tests and its local
// test build (go build -tags fakebackend): Kubernetes objects that look like
// fault state B, a fake clientset that honors dry runs and acts a little like
// the Deployment controller, and canned PromQL answers. Nothing here talks to
// a cluster or to Google Cloud.
package fakes

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"time"

	jsonpatch "gopkg.in/evanphx/json-patch.v4"
	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/equality"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
)

// TestToken is the bearer token the local test build accepts as the agent.
const TestToken = "local-test-token"

// AgentUser is the identity TestToken stands for.
const AgentUser = "system:serviceaccount:agent:sre-agent"

const revisionAnnotation = "deployment.kubernetes.io/revision"

var (
	deploymentsGVR = schema.GroupVersionResource{Group: "apps", Version: "v1", Resource: "deployments"}
	replicaSetsGVR = schema.GroupVersionResource{Group: "apps", Version: "v1", Resource: "replicasets"}
	replicaSetsGVK = schema.GroupVersionKind{Group: "apps", Version: "v1", Kind: "ReplicaSet"}
	baseTime       = time.Date(2026, 11, 17, 19, 0, 0, 0, time.UTC)
)

// Objects returns the fake fleet: gemma-serve in state B (revision 2 set
// MAX_NUM_SEQS=2 with a misleading change-cause; revision 1 had 16), chat-api
// with two pods (one restarted after an OOM kill) and loadgen.
func Objects() []runtime.Object {
	var objs []runtime.Object

	gemma := func(maxSeqs string) corev1.PodTemplateSpec {
		return template("gemma-serve", "inference-server",
			"us-docker.pkg.dev/vertex-ai/vertex-vision-model-garden-dockers/pytorch-vllm-serve:gemma4",
			[]string{"--model=$(MODEL_ID)", "--port=8000", "--max-num-seqs=$(MAX_NUM_SEQS)", "--max-model-len=8192"},
			[]corev1.EnvVar{{Name: "MODEL_ID", Value: "google/gemma-4-E2B-it"}, {Name: "MAX_NUM_SEQS", Value: maxSeqs}, {Name: "HF_HOME", Value: "/model-cache"}})
	}
	gd := deployment("inference", "gemma-serve", 1, gemma("2"), 2, "tune batching")
	gd.Spec.Strategy = appsv1.DeploymentStrategy{Type: appsv1.RecreateDeploymentStrategyType}
	g1 := replicaSet(gd, gemma("16"), 1, "initial deploy", 0, baseTime)
	g2 := replicaSet(gd, gemma("2"), 2, "tune batching", 1, baseTime.Add(100*time.Minute))
	objs = append(objs, gd, g1, g2,
		pod(g2, "x2k4q", "gke-mcp-v2-l4-node", 0, nil, true))

	chat := template("chat-api", "chat-api", "fleet:dev", nil, []corev1.EnvVar{
		{Name: "VLLM_URL", Value: "http://gemma-serve.inference.svc.cluster.local:8000"},
		{Name: "MODEL_NAME", Value: "google/gemma-4-E2B-it"},
		{Name: "CACHE_MAX_ITEMS", Value: "64"},
		{Name: "CACHE_ITEM_KB", Value: "256"},
	})
	cd := deployment("apps", "chat-api", 2, chat, 1, "initial deploy")
	c1 := replicaSet(cd, chat, 1, "initial deploy", 2, baseTime.Add(5*time.Minute))
	oom := &corev1.ContainerStateTerminated{Reason: "OOMKilled", ExitCode: 137, FinishedAt: metav1.NewTime(baseTime.Add(2 * time.Hour))}
	objs = append(objs, cd, c1,
		pod(c1, "aaaaa", "gke-mcp-v2-default-node-1", 0, nil, true),
		pod(c1, "bbbbb", "gke-mcp-v2-default-node-2", 1, oom, true))

	lg := template("loadgen", "loadgen", "fleet:dev", nil, []corev1.EnvVar{
		{Name: "TARGET_URL", Value: "http://chat-api.apps.svc.cluster.local/v1/chat"},
		{Name: "CONCURRENCY", Value: "12"},
		{Name: "MAX_TOKENS", Value: "96"},
	})
	ld := deployment("apps", "loadgen", 1, lg, 1, "")
	ld.Spec.Strategy = appsv1.DeploymentStrategy{Type: appsv1.RecreateDeploymentStrategyType}
	l1 := replicaSet(ld, lg, 1, "", 1, baseTime.Add(6*time.Minute))
	objs = append(objs, ld, l1, pod(l1, "ccccc", "gke-mcp-v2-default-node-1", 0, nil, true))
	return objs
}

func template(app, container, image string, args []string, env []corev1.EnvVar) corev1.PodTemplateSpec {
	return corev1.PodTemplateSpec{
		ObjectMeta: metav1.ObjectMeta{Labels: map[string]string{"app": app}},
		Spec: corev1.PodSpec{Containers: []corev1.Container{{
			Name:  container,
			Image: image,
			Args:  args,
			Env:   env,
		}}},
	}
}

func deployment(ns, name string, replicas int32, tmpl corev1.PodTemplateSpec, revision int64, cause string) *appsv1.Deployment {
	ann := map[string]string{revisionAnnotation: strconv.FormatInt(revision, 10)}
	if cause != "" {
		ann["kubernetes.io/change-cause"] = cause
	}
	return &appsv1.Deployment{
		ObjectMeta: metav1.ObjectMeta{
			Name: name, Namespace: ns, UID: types.UID("uid-" + name),
			Generation: revision, Labels: map[string]string{"app": name}, Annotations: ann,
			CreationTimestamp: metav1.NewTime(baseTime),
		},
		Spec: appsv1.DeploymentSpec{
			Replicas: &replicas,
			Selector: &metav1.LabelSelector{MatchLabels: map[string]string{"app": name}},
			Template: tmpl,
		},
		Status: appsv1.DeploymentStatus{
			ObservedGeneration: revision, Replicas: replicas, ReadyReplicas: replicas,
			AvailableReplicas: replicas, UpdatedReplicas: replicas,
		},
	}
}

// templateHash stands in for the pod-template-hash label.
func templateHash(tmpl corev1.PodTemplateSpec) string {
	t := tmpl.DeepCopy()
	delete(t.Labels, appsv1.DefaultDeploymentUniqueLabelKey)
	b, _ := json.Marshal(t)
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])[:10]
}

func replicaSet(d *appsv1.Deployment, tmpl corev1.PodTemplateSpec, revision int64, cause string, replicas int32, created time.Time) *appsv1.ReplicaSet {
	hash := templateHash(tmpl)
	t := tmpl.DeepCopy()
	t.Labels[appsv1.DefaultDeploymentUniqueLabelKey] = hash
	labels := map[string]string{}
	for k, v := range t.Labels {
		labels[k] = v
	}
	ann := map[string]string{revisionAnnotation: strconv.FormatInt(revision, 10)}
	if cause != "" {
		ann["kubernetes.io/change-cause"] = cause
	}
	isController := true
	return &appsv1.ReplicaSet{
		ObjectMeta: metav1.ObjectMeta{
			Name: d.Name + "-" + hash, Namespace: d.Namespace, UID: types.UID("uid-" + d.Name + "-" + hash),
			Labels: labels, Annotations: ann, CreationTimestamp: metav1.NewTime(created),
			OwnerReferences: []metav1.OwnerReference{{APIVersion: "apps/v1", Kind: "Deployment", Name: d.Name, UID: d.UID, Controller: &isController}},
		},
		Spec: appsv1.ReplicaSetSpec{
			Replicas: &replicas,
			Selector: &metav1.LabelSelector{MatchLabels: labels},
			Template: *t,
		},
		Status: appsv1.ReplicaSetStatus{Replicas: replicas, ReadyReplicas: replicas, AvailableReplicas: replicas},
	}
}

func pod(rs *appsv1.ReplicaSet, suffix, node string, restarts int32, last *corev1.ContainerStateTerminated, ready bool) *corev1.Pod {
	isController := true
	readyStatus := corev1.ConditionFalse
	if ready {
		readyStatus = corev1.ConditionTrue
	}
	cs := corev1.ContainerStatus{
		Name: rs.Spec.Template.Spec.Containers[0].Name, Ready: ready, RestartCount: restarts,
		State: corev1.ContainerState{Running: &corev1.ContainerStateRunning{StartedAt: rs.CreationTimestamp}},
	}
	if last != nil {
		cs.LastTerminationState = corev1.ContainerState{Terminated: last}
	}
	return &corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{
			Name: rs.Name + "-" + suffix, Namespace: rs.Namespace, UID: types.UID("uid-" + rs.Name + "-" + suffix),
			Labels:          rs.Spec.Template.Labels,
			OwnerReferences: []metav1.OwnerReference{{APIVersion: "apps/v1", Kind: "ReplicaSet", Name: rs.Name, UID: rs.UID, Controller: &isController}},
		},
		Spec: corev1.PodSpec{NodeName: node, Containers: rs.Spec.Template.Spec.Containers},
		Status: corev1.PodStatus{
			Phase:             corev1.PodRunning,
			Conditions:        []corev1.PodCondition{{Type: corev1.PodReady, Status: readyStatus}},
			ContainerStatuses: []corev1.ContainerStatus{cs},
		},
	}
}

// NewClientset returns a fake clientset holding objs (Objects() when none are
// given). JSON patches to Deployments behave like the API server for this
// sample: dryRun=All returns the patched object without storing it, and a
// stored change bumps metadata.generation and, for a new pod template, the
// revision, the way the Deployment controller would.
func NewClientset(objs ...runtime.Object) *fake.Clientset {
	if len(objs) == 0 {
		objs = Objects()
	}
	cs := fake.NewClientset(objs...)
	cs.PrependReactor("patch", "deployments", func(action k8stesting.Action) (bool, runtime.Object, error) {
		pa, ok := action.(k8stesting.PatchActionImpl)
		if !ok || pa.GetPatchType() != types.JSONPatchType {
			return false, nil, nil
		}
		return patchDeployment(cs, pa)
	})
	return cs
}

func patchDeployment(cs *fake.Clientset, pa k8stesting.PatchActionImpl) (bool, runtime.Object, error) {
	ns, name := pa.GetNamespace(), pa.GetName()
	obj, err := cs.Tracker().Get(deploymentsGVR, ns, name)
	if err != nil {
		return true, nil, err
	}
	cur := obj.(*appsv1.Deployment)
	curJSON, err := json.Marshal(cur)
	if err != nil {
		return true, nil, err
	}
	patch, err := jsonpatch.DecodePatch(pa.GetPatch())
	if err != nil {
		return true, nil, apierrors.NewBadRequest(err.Error())
	}
	modified, err := patch.Apply(curJSON)
	if err != nil {
		// A failed "test" operation lands here, as it does on the API server.
		return true, nil, apierrors.NewInvalid(schema.GroupKind{Group: "apps", Kind: "Deployment"}, name, nil)
	}
	next := &appsv1.Deployment{}
	if err := json.Unmarshal(modified, next); err != nil {
		return true, nil, apierrors.NewBadRequest(err.Error())
	}
	if next.Spec.Replicas != nil && *next.Spec.Replicas < 0 {
		return true, nil, apierrors.NewBadRequest("spec.replicas must be 0 or more")
	}
	if slices.Contains(pa.GetPatchOptions().DryRun, metav1.DryRunAll) {
		return true, next, nil
	}
	if !equality.Semantic.DeepEqual(cur.Spec, next.Spec) {
		next.Generation = cur.Generation + 1
		next.Status.ObservedGeneration = next.Generation
		if r := next.Spec.Replicas; r != nil {
			next.Status.Replicas, next.Status.ReadyReplicas, next.Status.AvailableReplicas = *r, *r, *r
		}
		if !equality.Semantic.DeepEqual(cur.Spec.Template, next.Spec.Template) {
			rev, err := newRevision(cs, next)
			if err != nil {
				return true, nil, err
			}
			if next.Annotations == nil {
				next.Annotations = map[string]string{}
			}
			next.Annotations[revisionAnnotation] = strconv.FormatInt(rev, 10)
		}
	}
	if err := cs.Tracker().Update(deploymentsGVR, next, ns); err != nil {
		return true, nil, err
	}
	return true, next, nil
}

// newRevision gives d's new template the next revision: an existing
// ReplicaSet with the same template is relabeled (a rollback), otherwise a new
// one is created.
func newRevision(cs *fake.Clientset, d *appsv1.Deployment) (int64, error) {
	list, err := cs.Tracker().List(replicaSetsGVR, replicaSetsGVK, d.Namespace)
	if err != nil {
		return 0, err
	}
	var max int64
	var match *appsv1.ReplicaSet
	want := templateHash(d.Spec.Template)
	for i := range list.(*appsv1.ReplicaSetList).Items {
		rs := &list.(*appsv1.ReplicaSetList).Items[i]
		if !ownedByUID(rs, d.UID) {
			continue
		}
		rev, _ := strconv.ParseInt(rs.Annotations[revisionAnnotation], 10, 64)
		max = max64(max, rev)
		if templateHash(rs.Spec.Template) == want {
			match = rs.DeepCopy()
		}
	}
	rev := max + 1
	cause := d.Annotations["kubernetes.io/change-cause"]
	if match != nil {
		match.Annotations[revisionAnnotation] = strconv.FormatInt(rev, 10)
		if cause != "" {
			match.Annotations["kubernetes.io/change-cause"] = cause
		}
		return rev, cs.Tracker().Update(replicaSetsGVR, match, d.Namespace)
	}
	rs := replicaSet(d, d.Spec.Template, rev, cause, *d.Spec.Replicas, time.Now().UTC())
	return rev, cs.Tracker().Create(replicaSetsGVR, rs, d.Namespace)
}

func ownedByUID(rs *appsv1.ReplicaSet, uid types.UID) bool {
	for _, r := range rs.OwnerReferences {
		if r.UID == uid {
			return true
		}
	}
	return false
}

func max64(a, b int64) int64 {
	if a > b {
		return a
	}
	return b
}

// PromAnswers maps a fragment of a PromQL expression to the value the fake
// returns. The first matching fragment wins; unmatched queries return no data.
// The numbers look like fault state B: gemma-serve slow with a queue.
var PromAnswers = []struct{ Match, Value string }{
	{`histogram_quantile(0.50, sum by (le)(rate(vllm:e2e_request_latency_seconds_bucket`, "6.1"},
	{`histogram_quantile(0.95, sum by (le)(rate(vllm:e2e_request_latency_seconds_bucket`, "9.9"},
	{`vllm:e2e_request_latency_seconds_count`, "1.1"},
	{`vllm:num_requests_waiting`, "10"},
	{`vllm:kv_cache_usage_perc`, "0.31"},
	{`chat_requests_total{code=~"502|504"}`, "0"},
	{`histogram_quantile(0.50, sum by (le)(rate(chat_request_seconds_bucket`, "6.3"},
	{`histogram_quantile(0.95, sum by (le)(rate(chat_request_seconds_bucket`, "10.2"},
	{`chat_requests_total{code=~"5.."}`, "0"},
	{`rate(chat_requests_total`, "1.1"},
	{`histogram_quantile(0.50, sum by (le)(rate(loadgen_request_seconds_bucket`, "6.4"},
	{`histogram_quantile(0.95, sum by (le)(rate(loadgen_request_seconds_bucket`, "10.4"},
	{`loadgen_requests_total{code!="200"}`, "NaN"},
	{`rate(loadgen_requests_total`, "1.1"},
}

// PromHandler answers instant queries (GET or POST /api/v1/query) from PromAnswers.
// Like the real API, it answers HTTP 400 bad_data for an expression that can't
// parse; CheckPromQL is the (rough) parser.
func PromHandler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if err := r.ParseForm(); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		q := r.Form.Get("query")
		if err := CheckPromQL(q); err != nil {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusBadRequest)
			_ = json.NewEncoder(w).Encode(map[string]any{
				"status":    "error",
				"errorType": "bad_data",
				"error":     fmt.Sprintf("invalid parameter \"query\": %v", err),
			})
			return
		}
		result := []any{}
		for _, a := range PromAnswers {
			if strings.Contains(q, a.Match) {
				result = append(result, map[string]any{
					"metric": map[string]string{},
					"value":  []any{float64(time.Now().Unix()), a.Value},
				})
				break
			}
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"status": "success",
			"data":   map[string]any{"resultType": "vector", "result": result},
		})
	})
}

// CheckPromQL rejects the mistakes a template can make: fmt's error markers
// (such as "%!(EXTRA string=5m)"), an unfilled {w} window, and unbalanced
// brackets outside string literals. It is not a full PromQL parser.
func CheckPromQL(q string) error {
	if q == "" {
		return errors.New("empty query")
	}
	if strings.Contains(q, "%!") {
		return fmt.Errorf("parse error: fmt error marker in %q", q)
	}
	if strings.Contains(q, "{w}") {
		return fmt.Errorf("parse error: unfilled {w} in %q", q)
	}
	pairs := map[rune]rune{')': '(', ']': '[', '}': '{'}
	var stack []rune
	inString := false
	for i, c := range q {
		switch {
		case inString:
			if c == '"' && (i == 0 || q[i-1] != '\\') {
				inString = false
			}
		case c == '"':
			inString = true
		case c == '(' || c == '[' || c == '{':
			stack = append(stack, c)
		case pairs[c] != 0:
			if len(stack) == 0 || stack[len(stack)-1] != pairs[c] {
				return fmt.Errorf("parse error at char %d: unexpected %q in %q", i+1, c, q)
			}
			stack = stack[:len(stack)-1]
		}
	}
	if inString || len(stack) > 0 {
		return fmt.Errorf("parse error: unclosed string or bracket in %q", q)
	}
	return nil
}

// Describe is a one-line summary of the fake fleet, for logs.
func Describe() string {
	return fmt.Sprintf("fake fleet: %d objects (gemma-serve in state B, chat-api, loadgen)", len(Objects()))
}
