import argparse
import time

import ray

from src.etl_pipeline import run_catalog_etl
from src.parallel_image_downloader import download_images_distributed
from src.qa_formatter import generate_finetuning_jsonl


def _fmt(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}m{s:02d}s"


def main():
    parser = argparse.ArgumentParser(description="Flipkart ETL pipeline with Ray Data")
    parser.add_argument("--input", required=True, help="Input CSV path")
    parser.add_argument("--output", required=True, help="Output JSONL path")
    parser.add_argument("--bucket", required=True, help="Bucket for images and intermediate data")
    parser.add_argument("--num-downloader-actors", type=int, default=8)
    parser.add_argument("--max-images", type=int, default=0, help="Limit image downloads (0 = all)")
    parser.add_argument("--download-concurrency", type=int, default=16)
    parser.add_argument("--skip-images", action="store_true")
    args = parser.parse_args()

    ray.init(address="auto", ignore_reinit_error=True)
    intermediate = f"gs://{args.bucket}/intermediate/cleaned_catalog.parquet"
    timings = {}
    start_all = time.time()

    print("\n=== Phase 1: Distributed Catalog ETL ===")
    t = time.time()
    run_catalog_etl(args.input, intermediate)
    timings["Phase 1: Catalog ETL"] = time.time() - t

    if args.skip_images:
        print("\n=== Phase 2: SKIPPED (--skip-images) ===")
    else:
        print("\n=== Phase 2: Parallel Image Downloads ===")
        t = time.time()
        download_images_distributed(intermediate, args.bucket, args.num_downloader_actors,
                                    args.max_images, args.download_concurrency)
        timings["Phase 2: Image downloads"] = time.time() - t

    print("\n=== Phase 3: Q&A Instruction Dataset Generation ===")
    t = time.time()
    generate_finetuning_jsonl(intermediate, args.output)
    timings["Phase 3: Q&A generation"] = time.time() - t

    print("\n=== Timing Summary ===")
    for phase, secs in timings.items():
        print(f"  {phase:-<34} {_fmt(secs):>8}")
    print(f"  {'TOTAL':-<34} {_fmt(time.time() - start_all):>8}")
    print("\n=== All Pipeline Phases Completed Successfully! ===")


if __name__ == "__main__":
    main()
