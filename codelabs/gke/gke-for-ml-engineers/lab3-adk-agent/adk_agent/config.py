"""Configuration for the recommendation agent."""
import os
from dataclasses import dataclass


@dataclass
class AgentConfig:
    model_endpoint: str = os.environ.get(
        "MODEL_ENDPOINT", "http://gemma2-vllm.raydata-ns.svc.cluster.local:8000/v1"
    )
    model_name: str = os.environ.get("MODEL_NAME", "gemma2-2b-flipkart")
    project_id: str = os.environ.get("PROJECT_ID", "")
    bq_dataset: str = os.environ.get("BQ_DATASET", "flipkart_agent")
    bq_location: str = os.environ.get("BQ_LOCATION", "US")
    request_timeout_s: float = float(os.environ.get("REQUEST_TIMEOUT_S", "120"))
    # Gemma 2 2B repeats itself without a repetition penalty (see Codelab 2).
    repetition_penalty: float = float(os.environ.get("REPETITION_PENALTY", "1.15"))
    temperature: float = float(os.environ.get("TEMPERATURE", "0.7"))
    max_tokens: int = int(os.environ.get("MAX_TOKENS", "220"))
    # Tool routing uses greedy decoding so the same question gets the same plan.
    router_temperature: float = float(os.environ.get("ROUTER_TEMPERATURE", "0.0"))
    router_max_tokens: int = int(os.environ.get("ROUTER_MAX_TOKENS", "160"))

    def validate(self) -> None:
        if not self.project_id:
            raise SystemExit("PROJECT_ID is required for BigQuery-backed tools.")


config = AgentConfig()
