"""An ADK BaseLlm adapter for a vLLM-served Gemma 2 endpoint.

Gemma 2 has no system role, no tool role and no native tool calling. This
adapter:
  1. Folds the system instruction into the first user turn.
  2. Chooses tools with a separate "router" call that uses constrained
     decoding (response_format: json_schema), so the reply is always valid.
  3. Restricts categories to an enum read from the catalog.
  4. Turns tool results into short plain-text summaries for the final answer.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, AsyncGenerator

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from adk_agent.config import config

logger = logging.getLogger("vllm_gemma")

# Router value meaning "no more tools; answer now".
NO_TOOL = "respond_directly"


class VllmGemmaLlm(BaseLlm):
    """Adapts a vLLM OpenAI-compatible Gemma 2 endpoint to ADK."""

    model: str = config.model_name
    endpoint: str = config.model_endpoint
    # Valid catalog categories, set by the agent at construction time.
    categories: list[str] = []

    @staticmethod
    def supported_models() -> list[str]:
        return [r"gemma2.*", r"gemma-2.*"]

    async def _post(self, payload: dict) -> dict:
        async with httpx.AsyncClient(timeout=config.request_timeout_s) as client:
            resp = await client.post(f"{self.endpoint}/chat/completions", json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"vLLM returned {resp.status_code}: {resp.text[:400]}")
            return resp.json()

    @staticmethod
    def _render_tool_result(name: str, response: Any) -> str:
        """Summarise a tool result so it fits in the 2,048-token context."""
        if not isinstance(response, dict):
            return f"[{name}] {response}"
        if response.get("status") == "error":
            return f"[{name}] ERROR: {response.get('message')}"
        if name == "get_customer_profile":
            p = response.get("profile", {})
            return (
                f"[customer profile]\n"
                f"  id: {p.get('user_id')}  name: {p.get('name')}\n"
                f"  tier: {p.get('membership_tier')}  "
                f"price_sensitivity: {p.get('price_sensitivity')}\n"
                f"  prefers: {', '.join(p.get('preferred_categories') or []) or 'n/a'}\n"
                f"  favourite brands: {', '.join(p.get('favorite_brands') or []) or 'n/a'}"
            )
        if name == "get_purchase_history":
            rows = response.get("recent_purchases") or []
            if not rows:
                return "[purchase history]\n  (no previous purchases)"
            lines = [
                f"  - {r.get('product_name', '')[:60]} ({r.get('primary_category')}) "
                f"paid {r.get('price_paid')} rated {r.get('customer_rating')}/5"
                for r in rows[:6]
            ]
            return "[purchase history]\n" + "\n".join(lines)
        if name == "search_product_catalog":
            rows = response.get("products") or []
            if not rows:
                return "[available inventory]\n  (nothing matched)"
            head = "[available inventory]"
            if response.get("relaxed_to_category_only"):
                head += " (keyword matched nothing; showing the category)"
            # key=value pairs look different from the answer format we want,
            # which stops the model copying these lines into its answer.
            lines = [
                f"  ({i}) name=\"{r.get('name', '')[:60]}\""
                f" price={r.get('discounted_price')}"
                f" brand=\"{r.get('brand')}\""
                f" rating={r.get('rating')}"
                for i, r in enumerate(rows[:6], start=1)
            ]
            return head + "\n" + "\n".join(lines)
        return f"[{name}] {json.dumps(response, ensure_ascii=False, default=str)[:600]}"

    @classmethod
    def _flatten_parts(cls, content: types.Content) -> str:
        """Render one ADK Content as plain text.

        Tool results are kept as text summaries. Tool calls are dropped,
        because the model copies them into its answer if it sees them.
        """
        chunks = []
        for part in content.parts or []:
            if getattr(part, "text", None):
                chunks.append(part.text)
            elif getattr(part, "function_response", None):
                fr = part.function_response
                chunks.append(cls._render_tool_result(fr.name, fr.response))
        return "\n".join(c for c in chunks if c).strip()

    def _build_messages(self, llm_request: LlmRequest) -> list[dict]:
        """Build a strictly alternating user/assistant message list."""
        system_text = ""
        si = getattr(llm_request.config, "system_instruction", None)
        if si:
            system_text = si if isinstance(si, str) else self._flatten_parts(si)

        merged: list[dict] = []
        for content in llm_request.contents or []:
            text = self._flatten_parts(content)
            if not text:
                continue
            role = "assistant" if content.role == "model" else "user"
            if merged and merged[-1]["role"] == role:
                merged[-1]["content"] += "\n\n" + text
            else:
                merged.append({"role": role, "content": text})

        if not merged:
            merged = [{"role": "user", "content": system_text or "Hello"}]
        elif system_text:
            for m in merged:
                if m["role"] == "user":
                    m["content"] = f"{system_text}\n\n---\n\n{m['content']}"
                    break
        if merged[0]["role"] != "user":
            merged.insert(0, {"role": "user", "content": system_text or "Continue."})
        return merged

    def _router_schema(self, tool_names: list[str]) -> dict:
        props: dict[str, Any] = {
            "tool": {"type": "string", "enum": tool_names + [NO_TOOL]},
            "user_id": {"type": "string"},
            "keyword": {"type": "string"},
        }
        # An empty enum is invalid JSON Schema, so only add it if we have categories.
        if self.categories:
            props["category"] = {"type": "string", "enum": self.categories}
        else:
            props["category"] = {"type": "string"}
        return {
            "type": "object",
            "properties": props,
            "required": ["tool"],  # only `tool`, so the model can always close the object
            "additionalProperties": False,
        }

    async def _route(self, messages: list[dict], tool_names: list[str],
                     already_called: set[str]) -> dict:
        remaining = [t for t in tool_names if t not in already_called]
        if not remaining:
            return {"tool": NO_TOOL}
        conversation = "\n".join(f"{m['role']}: {m['content']}" for m in messages)[-4000:]
        prompt = (
            "You are routing a customer-service request to a data tool.\n\n"
            f"Available tools: {', '.join(remaining)}\n"
            f"Already retrieved: {', '.join(sorted(already_called)) or 'nothing yet'}\n\n"
            f"Conversation:\n{conversation}\n\n"
            "Preferred order: look up the customer profile first, then their "
            "purchase history, then search the catalog -- searching last means "
            "the category can be taken from the customer's known preferences "
            "rather than guessed.\n\n"
            f"Choose ONE tool to call next, or '{NO_TOOL}' if you have enough "
            "information to answer. Extract the customer id (like user_101) if "
            "one is mentioned, the most relevant product category, and a short "
            "search keyword."
        )
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": config.router_max_tokens,
            "temperature": config.router_temperature,
            # Without this the model can pad the JSON with whitespace forever.
            "repetition_penalty": config.repetition_penalty,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "tool_plan", "schema": self._router_schema(remaining)},
            },
        }
        raw = (await self._post(payload))["choices"][0]["message"]["content"]
        try:
            plan = json.loads(raw)
        except json.JSONDecodeError:
            # Only possible if the reply hit max_tokens part-way through.
            logger.warning("router returned unparseable JSON: %r", raw[:200])
            return {"tool": NO_TOOL}
        logger.info("router plan: %s", plan)
        return plan

    @staticmethod
    def _args_for(tool_name: str, plan: dict, messages: list[dict]) -> dict:
        """Pick out the arguments a specific tool takes from the router's reply."""
        if tool_name in ("get_customer_profile", "get_purchase_history"):
            user_id = (plan.get("user_id") or "").strip()
            if not user_id:
                # The router sometimes leaves user_id empty. The id is in the
                # conversation, so take it from there instead.
                found = re.findall(r"user_\d+", " ".join(m["content"] for m in messages))
                user_id = found[-1] if found else ""
            return {"user_id": user_id}
        if tool_name == "search_product_catalog":
            args = {}
            if plan.get("category"):
                args["category"] = plan["category"]
            if plan.get("keyword"):
                args["keyword"] = plan["keyword"]
            return args
        return {}

    @staticmethod
    def _trim_answer(text: str) -> str:
        """Keep the recommendation list; drop duplicates and anything after it."""
        kept, seen = [], set()
        for line in (text or "").strip().splitlines():
            stripped = line.strip()
            if not stripped:
                if kept:
                    break
                continue
            if stripped.startswith("*"):
                break
            key = stripped.lstrip("0123456789. ").lower()
            if key in seen:
                continue
            seen.add(key)
            kept.append(stripped)
        return "\n".join(kept).strip()

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        messages = self._build_messages(llm_request)
        tool_names = sorted((llm_request.tools_dict or {}).keys())

        # Tools that have already returned data in this conversation.
        already: set[str] = set()
        for content in llm_request.contents or []:
            for part in content.parts or []:
                fr = getattr(part, "function_response", None)
                if fr and fr.name:
                    already.add(fr.name)

        if tool_names:
            plan = await self._route(messages, tool_names, already)
            chosen = plan.get("tool", NO_TOOL)
            if chosen in tool_names and chosen not in already:
                yield LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[types.Part.from_function_call(
                            name=chosen, args=self._args_for(chosen, plan, messages))],
                    )
                )
                return

        # Final answer.
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": config.max_tokens,
            "temperature": config.temperature,
            "repetition_penalty": config.repetition_penalty,
            "stop": ["\n\n"],
        }
        data = await self._post(payload)
        text = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage") or {}
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=self._trim_answer(text))]),
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=usage.get("prompt_tokens"),
                candidates_token_count=usage.get("completion_tokens"),
                total_token_count=usage.get("total_tokens"),
            ),
        )
