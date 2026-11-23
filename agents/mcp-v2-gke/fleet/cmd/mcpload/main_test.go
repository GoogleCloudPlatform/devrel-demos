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

package main

import (
	"context"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes/fake"
)

func testPod(name string, labels map[string]string, ready bool, deleting bool) *corev1.Pod {
	p := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: "toolbox", Labels: labels}}
	status := corev1.ConditionFalse
	if ready {
		status = corev1.ConditionTrue
	}
	p.Status.Conditions = []corev1.PodCondition{{Type: corev1.PodReady, Status: status,
		LastTransitionTime: metav1.NewTime(time.Date(2026, 11, 18, 1, 0, 0, 0, time.UTC))}}
	if deleting {
		now := metav1.Now()
		p.DeletionTimestamp = &now
		p.Finalizers = []string{"example.com/hold"}
	}
	return p
}

func TestPodsDeleteRefusesPodsWithoutTheLabel(t *testing.T) {
	ctx := context.Background()
	kc := fake.NewClientset(
		testPod("toolbox-a", map[string]string{"app": "toolbox"}, true, false),
		testPod("postgres-0", map[string]string{"app": "postgres"}, true, false),
		testPod("unlabeled", nil, true, false),
	)
	p := pods{client: kc, namespace: "toolbox", labelKey: "app", labelValue: "toolbox"}
	for _, name := range []string{"postgres-0", "unlabeled"} {
		err := p.Delete(ctx, name)
		if err == nil || !strings.Contains(err.Error(), "refusing to delete") {
			t.Errorf("Delete(%s) = %v, want a refusal", name, err)
		}
		if gone, _ := p.Gone(ctx, name); gone {
			t.Errorf("%s was deleted", name)
		}
	}
	if err := p.Delete(ctx, "toolbox-a"); err != nil {
		t.Fatalf("Delete(toolbox-a): %v", err)
	}
	if gone, err := p.Gone(ctx, "toolbox-a"); err != nil || !gone {
		t.Errorf("toolbox-a not gone after Delete: %v %v", gone, err)
	}
	if err := p.Delete(ctx, "missing"); err == nil {
		t.Error("Delete of a missing pod succeeded")
	}
}

func TestReadyPodsSkipsPodsThatAreNotReadyOrBeingDeleted(t *testing.T) {
	kc := fake.NewClientset(
		testPod("toolbox-a", map[string]string{"app": "toolbox"}, true, false),
		testPod("toolbox-b", map[string]string{"app": "toolbox"}, true, true),
		testPod("toolbox-c", map[string]string{"app": "toolbox"}, false, false),
		testPod("other", map[string]string{"app": "other"}, true, false),
	)
	r := replicaWatcher{client: kc, namespace: "toolbox", selector: "app=toolbox"}
	ready, err := r.ReadyPods(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if len(ready) != 1 || ready["toolbox-a"].IsZero() {
		t.Errorf("ReadyPods = %v, want only toolbox-a with its ready time", ready)
	}
}
