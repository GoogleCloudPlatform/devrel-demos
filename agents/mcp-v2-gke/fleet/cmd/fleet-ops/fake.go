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

//go:build fakebackend

// This file exists only in the local test build (go build -tags fakebackend),
// which tools/tests uses for the interop tests. The image never contains it:
// the Dockerfile builds without the tag, so --fake-backend is not a flag there.

package main

import (
	"net/http"
	"net/http/httptest"

	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/authz"
	"github.com/GoogleCloudPlatform/devrel-demos/agents/mcp-v2-gke/fleet/internal/fakes"
)

func init() {
	fakeBackend = func() (*backend, error) {
		promSrv := httptest.NewServer(fakes.PromHandler())
		return &backend{
			client:   fakes.NewClientset(),
			promURL:  promSrv.URL + "/api/v1/query",
			promHTTP: http.DefaultClient,
			reviewer: authz.StaticReviewer{fakes.TestToken: fakes.AgentUser},
			close:    promSrv.Close,
		}, nil
	}
}
