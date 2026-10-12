# Lab 3: Building an ADK Recommendation Agent on GKE

Code for the third codelab in the series. It builds a product recommendation
agent with the Agent Development Kit (ADK). The agent looks up customers and
products in BigQuery and uses the Gemma 2 model served in Lab 2.

## Files

| Path | Purpose |
| --- | --- |
| `adk_agent/config.py` | Settings, all overridable with environment variables |
| `adk_agent/bq_tools.py` | The three BigQuery tools: `get_customer_profile`, `get_purchase_history`, `search_product_catalog` |
| `adk_agent/vllm_llm.py` | `BaseLlm` adapter that gives Gemma 2 tool calling through constrained decoding |
| `adk_agent/agent.py` | The `LlmAgent` and its instruction |
| `adk_agent/server.py` | FastAPI server exposing `/health` and `/recommend` |
| `data/agent/*.json` | Ready-made customer, product, order and order-item data |
| `scripts/generate_customer_data.py` | Regenerates `data/agent/` from the Flipkart CSV and loads it into BigQuery (optional) |
| `scripts/run_agent.py` | Runs the agent once from the command line |
| `scripts/prepare_mixed_sft_dataset.py` | Blends the Lab 2 SFT data with Dolly 15k for the retraining step |
| `tests/test_data_quality.py` | Data quality checks against BigQuery |
| `tests/test_recommendations.py` | Evaluation harness (tool success, format, grounding) |
| `k8s/agent-deploy.yaml` | Agent `Deployment` and `Service` (source mounted from a ConfigMap) |
| `tpu/vllm-serve-base.yaml` | Serves the base `unsloth/gemma-2-2b-it` for comparison |
| `tpu/sft-job-mixed.yaml`, `tpu/export-hf-job-mixed.yaml` | Retrain and export with the mixed dataset |
| `requirements.txt` | Python dependencies |
| `setup.sh` | One-time setup: creates `.venv`, grants the BigQuery roles and loads `data/agent/` into BigQuery |

## Quick start

```bash
source ../env.sh
./setup.sh    # Python environment, BigQuery access and the customer dataset

# Run the agent locally against a port-forwarded vLLM endpoint
kubectl port-forward -n ${NAMESPACE} svc/gemma2-vllm 8000:8000 &
MODEL_ENDPOINT=http://localhost:8000/v1 PYTHONPATH=. \
  .venv/bin/python scripts/run_agent.py --user user_101 --verbose
```
