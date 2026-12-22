# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Provision (idempotently) or delete the Agent Runtime + Agent Identity."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import agentplatform
from google.genai import types

DESCRIPTION = (
    "Custom ADK support agent connected to Cymbal Shop's private Orders MCP "
    "server, secured with Agent Identity and Model Armor."
)


def _runtimes(project: str, region: str):
    return agentplatform.Client(
        project=project,
        location=region,
        http_options=types.HttpOptions(api_version="v1beta1"),
    ).runtimes


def _save_env(resource_path: str, engine_id: str, principal: str) -> None:
    env_file = Path.home() / "cymbal_env.sh"
    exports = [
        f'export REFUND_AGENT_RESOURCE_NAME="{resource_path}"',
        f'export REFUND_AGENT_ENGINE_ID="{engine_id}"',
        f'export REFUND_AGENT_PRINCIPAL="{principal}"',
    ]
    drop = tuple(e.split("=")[0] + "=" for e in exports) + ("export REFUND_AGENT_CARD_URL=",)
    existing = []
    if env_file.exists():
        existing = [line for line in env_file.read_text().splitlines() if not line.startswith(drop)]
    env_file.write_text("\n".join(existing + exports) + "\n")


def _try_reuse(runtimes, project: str, region: str, engine_id: str):
    if not engine_id:
        return None
    try:
        existing = runtimes.get(
            name=f"projects/{project}/locations/{region}/reasoningEngines/{engine_id}"
        )
    except Exception:
        return None
    spec = existing.api_resource.spec
    identity_type = str(getattr(spec, "identity_type", "") or "")
    framework = getattr(spec, "agent_framework", None) or ""
    if "AGENT_IDENTITY" in identity_type and framework in ("", "google-adk"):
        return existing
    return None


def ensure(args: argparse.Namespace) -> None:
    runtimes = _runtimes(args.project, args.region)
    remote = _try_reuse(runtimes, args.project, args.region, args.agent_engine_id)
    if remote:
        print(f"Reusing existing Agent Runtime ({args.agent_engine_id}) with AGENT_IDENTITY...")
    else:
        print(f"Creating lightweight Agent Runtime '{args.display_name}' with AGENT_IDENTITY...")
        remote = runtimes.create(
            config={
                "display_name": args.display_name,
                "description": DESCRIPTION,
                "identity_type": "AGENT_IDENTITY",
            }
        )

    engine_id = remote.api_resource.name.split("/")[-1]
    resource_path = f"projects/{args.project}/locations/{args.region}/reasoningEngines/{engine_id}"
    identity = remote.api_resource.spec.effective_identity or ""
    principal = identity if identity.startswith("principal://") else f"principal://{identity}"

    _save_env(resource_path, engine_id, principal)
    print(f"  Engine ID     : {engine_id}")
    print(f"  Resource Path : {resource_path}")
    print(f"  Agent Identity: {principal}")


def delete(args: argparse.Namespace) -> None:
    resource = f"projects/{args.project}/locations/{args.region}/reasoningEngines/{args.agent_engine_id}"
    print(f"Deleting Agent Runtime instance: {resource}...")
    _runtimes(args.project, args.region).delete(name=resource, force=True)
    print("Deleted successfully.")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Ensure or delete the Cymbal Refund Agent runtime.")
    p.add_argument("--project", default=os.getenv("PROJECT_ID") or os.getenv("GOOGLE_CLOUD_PROJECT"))
    p.add_argument("--region", default=os.getenv("REGION", "us-central1"))
    p.add_argument("--display-name", default="cymbal-refund-agent")
    p.add_argument("--agent-engine-id", default=os.getenv("REFUND_AGENT_ENGINE_ID", ""))
    p.add_argument("--delete", action="store_true")
    args = p.parse_args()
    if not args.project:
        p.error("--project (or PROJECT_ID) is required.")
    if args.delete and not args.agent_engine_id:
        p.error("--agent-engine-id (or REFUND_AGENT_ENGINE_ID) is required with --delete.")
    return args


if __name__ == "__main__":
    cli_args = parse_args()
    delete(cli_args) if cli_args.delete else ensure(cli_args)
