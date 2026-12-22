"""HTTP API for the recommendation agent."""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from google.adk.runners import InMemoryRunner
from google.genai import types
from pydantic import BaseModel

from adk_agent.agent import build_agent
from adk_agent.config import config

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("agent_server")

APP_NAME = "codelab3"
_runner: InMemoryRunner | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _runner
    config.validate()
    logger.info("building agent against %s", config.model_endpoint)
    _runner = InMemoryRunner(agent=build_agent(), app_name=APP_NAME)
    logger.info("agent ready")
    yield


app = FastAPI(title="Flipkart Recommendation Agent", lifespan=lifespan)


class RecommendRequest(BaseModel):
    user_id: str
    query: str = "What should I buy next?"


class RecommendResponse(BaseModel):
    user_id: str
    response: str
    tools_called: list[str]
    latency_s: float


@app.get("/health")
async def health():
    return {"status": "ok" if _runner else "starting"}


@app.post("/recommend", response_model=RecommendResponse)
async def recommend(req: RecommendRequest):
    started = time.perf_counter()
    session = await _runner.session_service.create_session(app_name=APP_NAME, user_id=req.user_id)
    # Include the customer id so the agent knows who it is talking to.
    message = types.Content(role="user", parts=[types.Part(text=f"Customer id: {req.user_id}\n{req.query}")])
    tools_called, final_text = [], ""
    async for event in _runner.run_async(user_id=req.user_id, session_id=session.id,
                                         new_message=message):
        if not event.content or not event.content.parts:
            continue
        for part in event.content.parts:
            if getattr(part, "function_call", None):
                tools_called.append(part.function_call.name)
            elif getattr(part, "text", None) and event.is_final_response():
                final_text = part.text
    return RecommendResponse(user_id=req.user_id, response=final_text, tools_called=tools_called,
                             latency_s=round(time.perf_counter() - started, 2))
