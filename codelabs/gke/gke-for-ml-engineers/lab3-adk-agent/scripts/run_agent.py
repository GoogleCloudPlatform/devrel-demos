#!/usr/bin/env python3
"""Run the recommendation agent for a single query.

Usage:
    PYTHONPATH=. python3 scripts/run_agent.py --user user_101 --query "What should I buy next?"
"""
import argparse
import asyncio
import logging
import time

from google.adk.runners import InMemoryRunner
from google.genai import types

from adk_agent.agent import build_agent


async def run_once(query: str, user_id: str, verbose: bool = False) -> dict:
    runner = InMemoryRunner(agent=build_agent(), app_name="codelab3")
    session = await runner.session_service.create_session(app_name="codelab3", user_id=user_id)
    message = types.Content(role="user", parts=[types.Part(text=f"Customer id: {user_id}\n{query}")])
    trace, final_text = [], ""
    started = time.perf_counter()
    async for event in runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if not event.content or not event.content.parts:
            continue
        for part in event.content.parts:
            if getattr(part, "function_call", None):
                fc = part.function_call
                trace.append({"type": "call", "name": fc.name, "args": dict(fc.args or {})})
                if verbose:
                    print(f"  -> call {fc.name}({dict(fc.args or {})})")
            elif getattr(part, "function_response", None):
                fr = part.function_response
                trace.append({"type": "result", "name": fr.name, "response": fr.response})
                if verbose:
                    print(f"  <- {fr.name} returned {list((fr.response or {}).keys())}")
            elif getattr(part, "text", None) and event.is_final_response():
                final_text = part.text
    return {
        "response": final_text,
        "trace": trace,
        "latency_s": round(time.perf_counter() - started, 2),
        "tools_called": [t["name"] for t in trace if t["type"] == "call"],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="user_101")
    ap.add_argument("--query", default="What should I buy next?")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(name)s: %(message)s")

    result = asyncio.run(run_once(args.query, args.user, verbose=args.verbose))
    print("=" * 78)
    print(f"USER  : {args.user}")
    print(f"QUERY : {args.query}")
    print("=" * 78)
    print(result["response"] or "(no text returned)")
    print("-" * 78)
    print(f"tools : {' -> '.join(result['tools_called']) or 'none'}")
    print(f"time  : {result['latency_s']}s")


if __name__ == "__main__":
    main()
