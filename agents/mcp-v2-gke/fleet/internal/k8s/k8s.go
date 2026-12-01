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

// Package k8s is fleet-ops' view of the cluster: shared informers for the
// Deployments, ReplicaSets and Pods of the fleet's services (the only state a
// fleet-ops process keeps), plus live reads and JSON patches for plans.
package k8s

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"sort"
	"strconv"
	"sync/atomic"
	"time"

	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/informers"
	"k8s.io/client-go/kubernetes"
	appslisters "k8s.io/client-go/listers/apps/v1"
	corelisters "k8s.io/client-go/listers/core/v1"
)

// Annotations the Deployment controller and kubectl use.
const (
	RevisionAnnotation    = "deployment.kubernetes.io/revision"
	ChangeCauseAnnotation = "kubernetes.io/change-cause"
)

// Service is one of the fleet's services: a Deployment with the same name.
type Service struct {
	Name      string
	Namespace string
}

// Services are the services fleet-ops knows, by name.
var Services = map[string]Service{
	"gemma-serve": {Name: "gemma-serve", Namespace: "inference"},
	"chat-api":    {Name: "chat-api", Namespace: "apps"},
	"loadgen":     {Name: "loadgen", Namespace: "apps"},
}

// ServiceNames lists the services in a fixed order (for schemas and messages).
func ServiceNames() []string {
	names := make([]string, 0, len(Services))
	for n := range Services {
		names = append(names, n)
	}
	sort.Strings(names)
	return names
}

// Namespaces lists the namespaces of the services.
func Namespaces() []string {
	var out []string
	for _, s := range Services {
		if !slices.Contains(out, s.Namespace) {
			out = append(out, s.Namespace)
		}
	}
	sort.Strings(out)
	return out
}

// ErrUnknownService is returned for a service fleet-ops doesn't manage.
var ErrUnknownService = errors.New("unknown service")

// Lookup returns the service called name.
func Lookup(name string) (Service, error) {
	s, ok := Services[name]
	if !ok {
		return Service{}, fmt.Errorf("%w %q (known: %v)", ErrUnknownService, name, ServiceNames())
	}
	return s, nil
}

type listers struct {
	deployments appslisters.DeploymentNamespaceLister
	replicaSets appslisters.ReplicaSetNamespaceLister
	pods        corelisters.PodNamespaceLister
}

// Cluster reads from informer caches and writes through the API.
type Cluster struct {
	client    kubernetes.Interface
	factories []informers.SharedInformerFactory
	byNS      map[string]listers
	synced    atomic.Bool
}

// New sets up namespaced informers (the RBAC Roles are per namespace) for
// Deployments, ReplicaSets and Pods. Call Start before reading.
func New(client kubernetes.Interface, namespaces []string) *Cluster {
	c := &Cluster{client: client, byNS: map[string]listers{}}
	for _, ns := range namespaces {
		f := informers.NewSharedInformerFactoryWithOptions(client, 10*time.Minute, informers.WithNamespace(ns))
		c.byNS[ns] = listers{
			deployments: f.Apps().V1().Deployments().Lister().Deployments(ns),
			replicaSets: f.Apps().V1().ReplicaSets().Lister().ReplicaSets(ns),
			pods:        f.Core().V1().Pods().Lister().Pods(ns),
		}
		c.factories = append(c.factories, f)
	}
	return c
}

// Start runs the informers until ctx ends and waits for the first full list.
func (c *Cluster) Start(ctx context.Context, timeout time.Duration) error {
	syncCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	for _, f := range c.factories {
		f.Start(ctx.Done())
	}
	for _, f := range c.factories {
		for typ, ok := range f.WaitForCacheSync(syncCtx.Done()) {
			if !ok {
				return fmt.Errorf("informer cache for %v did not sync within %s", typ, timeout)
			}
		}
	}
	c.synced.Store(true)
	return nil
}

// Synced reports whether the caches have synced.
func (c *Cluster) Synced() bool { return c.synced.Load() }

func (c *Cluster) listersFor(ns string) (listers, error) {
	l, ok := c.byNS[ns]
	if !ok {
		return listers{}, fmt.Errorf("namespace %q is not watched", ns)
	}
	return l, nil
}

// Deployment returns the cached Deployment of svc.
func (c *Cluster) Deployment(svc Service) (*appsv1.Deployment, error) {
	l, err := c.listersFor(svc.Namespace)
	if err != nil {
		return nil, err
	}
	return l.deployments.Get(svc.Name)
}

// ReplicaSets returns the cached ReplicaSets that d owns, newest revision first.
func (c *Cluster) ReplicaSets(d *appsv1.Deployment) ([]*appsv1.ReplicaSet, error) {
	l, err := c.listersFor(d.Namespace)
	if err != nil {
		return nil, err
	}
	sel, err := metav1.LabelSelectorAsSelector(d.Spec.Selector)
	if err != nil {
		return nil, err
	}
	all, err := l.replicaSets.List(sel)
	if err != nil {
		return nil, err
	}
	var owned []*appsv1.ReplicaSet
	for _, rs := range all {
		if ownedBy(rs.OwnerReferences, d.UID) {
			owned = append(owned, rs)
		}
	}
	sort.Slice(owned, func(i, j int) bool { return Revision(owned[i].Annotations) > Revision(owned[j].Annotations) })
	return owned, nil
}

// Pods returns the cached Pods of d's ReplicaSets, sorted by name, and the
// revision of the ReplicaSet each Pod belongs to.
func (c *Cluster) Pods(d *appsv1.Deployment) ([]*corev1.Pod, map[types.UID]int64, error) {
	l, err := c.listersFor(d.Namespace)
	if err != nil {
		return nil, nil, err
	}
	rss, err := c.ReplicaSets(d)
	if err != nil {
		return nil, nil, err
	}
	rsRevision := map[types.UID]int64{}
	for _, rs := range rss {
		rsRevision[rs.UID] = Revision(rs.Annotations)
	}
	sel, err := metav1.LabelSelectorAsSelector(d.Spec.Selector)
	if err != nil {
		return nil, nil, err
	}
	all, err := l.pods.List(sel)
	if err != nil {
		return nil, nil, err
	}
	var pods []*corev1.Pod
	podRevision := map[types.UID]int64{}
	for _, p := range all {
		for _, ref := range p.OwnerReferences {
			if rev, ok := rsRevision[ref.UID]; ok && ref.Controller != nil && *ref.Controller {
				pods = append(pods, p)
				podRevision[p.UID] = rev
				break
			}
		}
	}
	sort.Slice(pods, func(i, j int) bool { return pods[i].Name < pods[j].Name })
	return pods, podRevision, nil
}

// LiveDeployment reads svc's Deployment from the API server, not the cache.
// Plans are made and checked against this fresh copy.
func (c *Cluster) LiveDeployment(ctx context.Context, svc Service) (*appsv1.Deployment, error) {
	return c.client.AppsV1().Deployments(svc.Namespace).Get(ctx, svc.Name, metav1.GetOptions{})
}

// Patch applies an RFC 6902 JSON patch to svc's Deployment. With dryRun the
// API server validates and admits the change (dryRun=All) but stores nothing.
func (c *Cluster) Patch(ctx context.Context, svc Service, patch []byte, dryRun bool) (*appsv1.Deployment, error) {
	opts := metav1.PatchOptions{FieldManager: "fleet-ops"}
	if dryRun {
		opts.DryRun = []string{metav1.DryRunAll}
	}
	return c.client.AppsV1().Deployments(svc.Namespace).Patch(ctx, svc.Name, types.JSONPatchType, patch, opts)
}

// WaitObserved polls until the Deployment controller has seen generation, so
// the revision annotation is up to date, and returns the Deployment. When the
// wait runs out it returns the last copy it read and no error.
func (c *Cluster) WaitObserved(ctx context.Context, svc Service, generation int64, timeout time.Duration) (*appsv1.Deployment, error) {
	deadline := time.Now().Add(timeout)
	for {
		d, err := c.LiveDeployment(ctx, svc)
		if err != nil {
			return nil, err
		}
		if d.Status.ObservedGeneration >= generation || time.Now().After(deadline) {
			return d, nil
		}
		select {
		case <-ctx.Done():
			return d, nil
		case <-time.After(250 * time.Millisecond):
		}
	}
}

// Revision parses the revision annotation; 0 if missing.
func Revision(annotations map[string]string) int64 {
	n, err := strconv.ParseInt(annotations[RevisionAnnotation], 10, 64)
	if err != nil {
		return 0
	}
	return n
}

// SpecHash fingerprints a Deployment spec. A plan records it, and the apply
// refuses to run when the live spec no longer matches.
func SpecHash(d *appsv1.Deployment) string {
	b, err := json.Marshal(d.Spec)
	if err != nil {
		// A typed spec always marshals; make a broken one never match.
		return "unhashable"
	}
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

// MatchesSelector reports whether pod labels match d's selector.
func MatchesSelector(d *appsv1.Deployment, podLabels map[string]string) bool {
	sel, err := metav1.LabelSelectorAsSelector(d.Spec.Selector)
	if err != nil {
		return false
	}
	return sel.Matches(labels.Set(podLabels))
}

func ownedBy(refs []metav1.OwnerReference, uid types.UID) bool {
	for _, r := range refs {
		if r.UID == uid && r.Controller != nil && *r.Controller {
			return true
		}
	}
	return false
}
