import asyncio
from typing import Any, Dict, List

import aiohttp
import ray
from google.cloud import storage

# Some CDNs reject requests that don't send a User-Agent.
USER_AGENT = "ray-etl-codelab/1.0 (+GKE Ray Data ingestion pipeline)"


@ray.remote(num_cpus=1)
class GCSImageDownloaderActor:
    def __init__(self, bucket_name: str, max_concurrency: int = 16):
        self.bucket_name = bucket_name
        self.bucket = storage.Client().bucket(bucket_name)
        # Limit in-flight requests per actor, to be polite to the image host.
        self.max_concurrency = max_concurrency

    async def download_one(self, session, url, blob_name, semaphore) -> Dict[str, Any]:
        try:
            async with semaphore:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                    if resp.status != 200:
                        return {"ok": False, "error": f"HTTP {resp.status}"}
                    data = await resp.read()
            self.bucket.blob(blob_name).upload_from_string(data, content_type="image/jpeg")
            return {"ok": True, "error": None}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def process_batch(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        semaphore = asyncio.Semaphore(self.max_concurrency)
        async with aiohttp.ClientSession(headers={"User-Agent": USER_AGENT}) as session:
            tasks = []
            for item in items:
                urls = item.get("image_urls") or []
                if urls:
                    blob = f"images/{item['uniq_id']}.jpg"
                    tasks.append(self.download_one(session, urls[0], blob, semaphore))
                else:
                    tasks.append(asyncio.sleep(0, result={"ok": False, "error": "no image url"}))
            outcomes = await asyncio.gather(*tasks)
        return [{"uniq_id": item["uniq_id"], **outcome} for item, outcome in zip(items, outcomes)]


def download_images_distributed(parquet_path: str, bucket_name: str, num_actors: int = 8,
                                max_images: int = 0, max_concurrency: int = 16):
    ds = ray.data.read_parquet(parquet_path)
    if max_images > 0:
        ds = ds.limit(max_images)

    actors = [GCSImageDownloaderActor.remote(bucket_name, max_concurrency) for _ in range(num_actors)]
    pool = ray.util.ActorPool(actors)
    print(f"Distributing image downloads across {num_actors} Ray actors "
          f"({num_actors * max_concurrency} requests in flight) to gs://{bucket_name}...")

    for batch in ds.iter_batches(batch_size=50, batch_format="pyarrow"):
        pool.submit(lambda actor, items: actor.process_batch.remote(items), batch.to_pylist())

    results = []
    while pool.has_next():
        results.extend(pool.get_next())

    succeeded = sum(1 for r in results if r["ok"])
    failed = len(results) - succeeded
    print(f"Image download summary: {succeeded} succeeded, {failed} failed, {len(results)} attempted.")
    if failed:
        reasons = {}
        for r in results:
            if not r["ok"]:
                reasons[r["error"]] = reasons.get(r["error"], 0) + 1
        print("  Top failure reasons:")
        for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1])[:5]:
            print(f"    - {count} x {reason}")
    if results and succeeded == 0:
        raise RuntimeError("All image downloads failed. Check URL reachability and bucket permissions.")
    return results
