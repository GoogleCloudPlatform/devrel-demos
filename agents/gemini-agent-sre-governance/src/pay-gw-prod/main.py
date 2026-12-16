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

import asyncio
import os
import random

from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI(title="Payment Gateway Production Service")


def is_canary_failure_enabled() -> bool:
    return os.getenv("SIMULATE_FAILURE", "false").lower() == "true"


@app.get("/health")
async def health() -> JSONResponse:
    revision = os.getenv("K_REVISION", "pay-gw-prod-local")
    if is_canary_failure_enabled():
        delay_ms = random.randint(700, 950)
        await asyncio.sleep(delay_ms / 1000.0)
        return JSONResponse(
            status_code=503,
            content={
                "status": "UNHEALTHY",
                "revision": revision,
                "error": "gRPC connection pool exhaustion",
                "latency_ms": delay_ms,
            },
        )
    delay_ms = random.randint(35, 80)
    await asyncio.sleep(delay_ms / 1000.0)
    return JSONResponse(
        status_code=200,
        content={
            "status": "HEALTHY",
            "revision": revision,
            "latency_ms": delay_ms,
        },
    )


@app.get("/checkout")
async def checkout() -> JSONResponse:
    return await health()
