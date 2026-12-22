"""The recommendation agent, built with ADK."""
from __future__ import annotations

import logging

from google.adk.agents import LlmAgent

from adk_agent import bq_tools
from adk_agent.config import config
from adk_agent.vllm_llm import VllmGemmaLlm

logger = logging.getLogger("recommendation_agent")

INSTRUCTION = """You are a product recommendation assistant for an e-commerce store.
You will be given the customer's profile, their purchase history, and a list of \
products currently in stock. Recommend products from that in-stock list only.

Answer in EXACTLY this format and nothing else:
1. <product name> - <price> - <one short reason referencing their history>
2. <product name> - <price> - <one short reason>
3. <product name> - <price> - <one short reason>

Rules:
- Recommend at most 3 products, all from the in-stock list.
- Never invent a product, price, or specification.
- Do NOT write product descriptions, feature lists, or specifications.
- Do NOT repeat the data you were given.
- Prefer cheaper options for customers whose price sensitivity is High.
- Do not recommend something they have already bought.
"""


def build_agent() -> LlmAgent:
    """Build the agent, wired to the vLLM endpoint and the BigQuery tools."""
    config.validate()
    categories = list(bq_tools.list_categories())
    logger.info("catalog categories: %d", len(categories))
    model = VllmGemmaLlm(
        model=config.model_name,
        endpoint=config.model_endpoint,
        categories=categories,
    )
    return LlmAgent(
        name="recommendation_agent",
        model=model,
        instruction=INSTRUCTION,
        description="Personalised e-commerce recommendations from customer history.",
        tools=bq_tools.TOOLS,
    )
