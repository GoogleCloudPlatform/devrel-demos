# GKE for ML Engineers: An End-to-End Generative AI Pipeline

This directory contains the code for a three-part codelab series that takes a
product catalog from raw data to a deployed AI agent, all on Google Kubernetes
Engine (GKE).

| Lab | Folder | What you build |
| --- | --- | --- |
| 1 | [`lab1-ray-data-etl`](./lab1-ray-data-etl) | A Ray Data pipeline on KubeRay that cleans the Flipkart catalog, downloads product images in parallel, and writes an instruction-tuning dataset |
| 2 | [`lab2-maxtext-vllm`](./lab2-maxtext-vllm) | A Gemma 2 2B fine-tune with MaxText on a Cloud TPU v6e, served with vLLM |
| 3 | [`lab3-adk-agent`](./lab3-adk-agent) | An Agent Development Kit (ADK) recommendation agent that uses BigQuery and the Lab 2 model, plus an evaluation harness |

## Codelabs

To follow the step-by-step guides, see the codelabs:

- Lab 1: Ingestion and Preprocessing (ETL) with Ray Data on GKE *(link TBD)*
- Lab 2: Fine-Tuning and Serving Gemma 2 on GKE with MaxText and vLLM *(link TBD)*
- Lab 3: Building an ADK Recommendation Agent on GKE *(link TBD)*

## Getting started

Clone the repository and move into this directory:

```bash
git clone --filter=blob:none --sparse https://github.com/GoogleCloudPlatform/devrel-demos.git
cd devrel-demos
git sparse-checkout set codelabs/gke/gke-for-ml-engineers
cd codelabs/gke/gke-for-ml-engineers
```

All three labs share one environment file. Create it once, from this
directory:

```bash
export PROJECT_ID="your-project-id"
export REGION="us-east1"
export ZONE="us-east1-d"    # must match your TPU v6e reservation's zone
./create_env.sh
source ./env.sh
```

Then follow the codelab for each lab from inside its folder.

## What you need

- A Google Cloud project with billing enabled
- A Cloud TPU v6e reservation (8 chips) for Labs 2 and 3
- `gcloud` (with `kubectl` and `gke-gcloud-auth-plugin`), `python3` (3.11+),
  `curl`, `unzip` and `envsubst`
