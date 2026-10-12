# Lab 2: Fine-Tuning and Serving Gemma 2 on GKE with MaxText and vLLM

Code for the second codelab in the series. It fine-tunes Gemma 2 2B on the
Lab 1 dataset using MaxText on a single-host Cloud TPU v6e (`ct6e-standard-8t`),
then serves the result with vLLM.

## Files

| File | Purpose |
| --- | --- |
| `scripts/prepare_sft_dataset.py` | Converts Lab 1 output into MaxText's conversational `{prompt, completion}` format; drops ₹0.00 prices and duplicate prompts |
| `tpu/convert-job.yaml` | Converts `unsloth/gemma-2-2b-it` from Hugging Face to a MaxText (Orbax) checkpoint |
| `tpu/sft-job.yaml` | Supervised fine-tuning with `sft_train_on_completion_only=true` |
| `tpu/export-hf-job.yaml` | Exports the fine-tuned checkpoint back to Hugging Face safetensors (set `SFT_STEP`) |
| `tpu/vllm-serve.yaml` | vLLM `Deployment` and `Service`; an init container copies the weights from `MODEL_PATH` in the bucket |

All manifests are templates: apply them with `envsubst`, for example:

```bash
source ../env.sh
envsubst '${BUCKET_NAME}' < tpu/convert-job.yaml | kubectl apply -n ${NAMESPACE} -f -

export SFT_STEP=108
envsubst '${BUCKET_NAME} ${SFT_STEP}' < tpu/export-hf-job.yaml | kubectl apply -n ${NAMESPACE} -f -
```

No Hugging Face token is needed: the jobs use `unsloth/gemma-2-2b-it`, an
ungated copy of `google/gemma-2-2b-it`.
