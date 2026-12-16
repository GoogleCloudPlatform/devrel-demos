# Lab 1: Ingestion and Preprocessing (ETL) with Ray Data on GKE

Code for the first codelab in the series. It runs a Ray Data pipeline on a
KubeRay cluster that:

1. Cleans the Flipkart product catalog CSV (`src/etl_pipeline.py`)
2. Downloads product images in parallel with Ray actors and writes them to
   Cloud Storage (`src/parallel_image_downloader.py`)
3. Turns the catalog into an instruction-tuning dataset in JSONL format
   (`src/qa_formatter.py`)

`src/main.py` runs the three steps in order and prints a timing summary.

## Files

| File | Purpose |
| --- | --- |
| `ray-cluster-etl.yaml` | `RayCluster` with 1 head and 4 workers, using the `ray-gcs-sa` Workload Identity service account |
| `src/etl_pipeline.py` | Catalog cleaning with `ray.data.read_csv` and `map_batches` |
| `src/parallel_image_downloader.py` | `GCSImageDownloaderActor` and an `ActorPool` for concurrent downloads |
| `src/qa_formatter.py` | Converts products into `{instruction, input, output}` records |
| `src/main.py` | Pipeline entrypoint |

## Running the pipeline

With the Ray cluster running (see the codelab), copy the code to the head pod
and submit the job:

```bash
source ../env.sh
export RAY_HEAD=$(kubectl get pod -n ${NAMESPACE} -l ray.io/node-type=head \
  -o jsonpath='{.items[0].metadata.name}')

kubectl exec -n ${NAMESPACE} ${RAY_HEAD} -- sh -c "rm -rf /home/ray/app && mkdir -p /home/ray/app"
kubectl cp -n ${NAMESPACE} src ${RAY_HEAD}:/home/ray/app/src

kubectl exec -n ${NAMESPACE} ${RAY_HEAD} -- ray job submit \
  --address="http://localhost:8265" \
  --runtime-env-json='{"pip": ["aiohttp>=3.9.0", "google-cloud-storage>=2.14.0", "pyarrow>=14.0.0"]}' \
  --working-dir="/home/ray/app" \
  -- python src/main.py \
      --input="gs://${BUCKET_NAME}/raw/flipkart_products.csv" \
      --output="gs://${BUCKET_NAME}/processed/flipkart_qa_dataset.jsonl" \
      --bucket="${BUCKET_NAME}"
```

The job takes about 6 minutes on a 3 × `e2-standard-16` cluster.
