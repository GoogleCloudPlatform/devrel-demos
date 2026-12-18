#!/usr/bin/env bash

# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# ANTI-PATTERN (vibe/): Fast "works by 5pm" Cloud Run deploy.
# DO NOT use this in production:
#   1. --allow-unauthenticated exposes every API and /mcp tool publicly
#   2. Plaintext API key passed inline in --set-env-vars
#   3. Uses the default over-privileged Compute Engine service account

gcloud run deploy vibeconf-concierge \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --set-env-vars "GEMINI_API_KEY=AIza_FAKE_DEMO_KEY_NOT_REAL"
