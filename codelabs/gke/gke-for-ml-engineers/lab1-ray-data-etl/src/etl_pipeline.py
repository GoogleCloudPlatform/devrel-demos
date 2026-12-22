import ast
from typing import Any, Dict, List

import pyarrow as pa
import pyarrow.csv as pacsv
import ray

# Columns the pipeline uses. The CSV has 15; reading only these keeps
# large unused columns out of memory.
REQUIRED_COLUMNS = [
    "uniq_id",
    "product_name",
    "product_category_tree",
    "retail_price",
    "discounted_price",
    "description",
    "image",
]


def _to_python_batch(batch: Any) -> Dict[str, List[Any]]:
    """Convert a Ray Data batch into a dict of plain Python lists."""
    if hasattr(batch, "to_pydict"):
        return batch.to_pydict()
    if isinstance(batch, dict):
        return {
            key: (value.to_pylist() if hasattr(value, "to_pylist") else list(value))
            for key, value in batch.items()
        }
    return batch


def _parse_category(raw: Any):
    """Return (primary, sub) from a value like '["A >> B >> C"]'."""
    try:
        cat_list = ast.literal_eval(raw) if raw else []
        if cat_list and isinstance(cat_list, list):
            parts = [p.strip() for p in cat_list[0].split(">>")]
            primary = parts[0] if len(parts) > 0 else "General"
            sub = parts[1] if len(parts) > 1 else "All"
            return primary, sub
    except Exception:
        pass
    return "General", "All"


def _safe_float(value: Any) -> float:
    try:
        return float(value) if value is not None else 0.0
    except (ValueError, TypeError):
        return 0.0


def clean_catalog_batch(batch: Any) -> Dict[str, List[Any]]:
    batch = _to_python_batch(batch)
    out = {
        "uniq_id": [],
        "product_name": [],
        "primary_category": [],
        "sub_category": [],
        "retail_price": [],
        "discounted_price": [],
        "description": [],
        "image_urls": [],
    }
    for i in range(len(batch["uniq_id"])):
        name = batch["product_name"][i]
        desc = batch["description"][i]
        if not isinstance(name, str) or len(name.strip()) < 3:
            continue
        if not isinstance(desc, str) or len(desc.strip()) < 10:
            continue
        try:
            image_urls = ast.literal_eval(batch["image"][i]) if batch["image"][i] else []
        except Exception:
            image_urls = []
        primary, sub = _parse_category(batch["product_category_tree"][i])

        out["uniq_id"].append(str(batch["uniq_id"][i]))
        out["product_name"].append(name.strip())
        out["primary_category"].append(primary)
        out["sub_category"].append(sub)
        out["retail_price"].append(_safe_float(batch["retail_price"][i]))
        out["discounted_price"].append(_safe_float(batch["discounted_price"][i]))
        out["description"].append(desc.strip())
        out["image_urls"].append(image_urls)
    return out


def run_catalog_etl(input_csv: str, output_parquet: str):
    print(f"Loading raw dataset from {input_csv}...")
    ds = ray.data.read_csv(
        input_csv,
        # Some descriptions contain line breaks inside quoted fields.
        parse_options=pacsv.ParseOptions(newlines_in_values=True),
        # Read everything as text and convert prices ourselves, so one bad
        # value can't fail a whole block.
        convert_options=pacsv.ConvertOptions(
            include_columns=REQUIRED_COLUMNS,
            column_types={c: pa.string() for c in REQUIRED_COLUMNS},
        ),
    )
    print(f"Loaded {ds.count()} raw rows.")

    cleaned = ds.map_batches(clean_catalog_batch, batch_format="pyarrow", batch_size=1000)
    cleaned_count = cleaned.count()
    print(f"Retained {cleaned_count} rows after cleaning.")
    if cleaned_count == 0:
        raise RuntimeError("Catalog cleaning produced 0 rows; refusing to write an empty dataset.")

    print(f"Writing cleaned parquet dataset to {output_parquet}...")
    cleaned.write_parquet(output_parquet)
    print("Catalog ETL complete!")
