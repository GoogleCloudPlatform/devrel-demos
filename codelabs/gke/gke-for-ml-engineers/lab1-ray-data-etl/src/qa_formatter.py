from typing import Any, Dict, List

import ray

TEMPLATES = [
    "What are the specifications, category, and pricing for {product_name}?",
    "Can you describe {product_name} and its primary category?",
    "Provide detailed product features for {product_name} in {category}.",
]


def _to_python_batch(batch: Any) -> Dict[str, List[Any]]:
    if hasattr(batch, "to_pydict"):
        return batch.to_pydict()
    return batch


def format_qa_pair(batch: Any) -> Dict[str, List[str]]:
    batch = _to_python_batch(batch)
    out = {"instruction": [], "input": [], "output": []}
    for i in range(len(batch["product_name"])):
        name = batch["product_name"][i]
        cat = batch["primary_category"][i]
        sub = batch["sub_category"][i]
        price = float(batch["discounted_price"][i] or 0.0)
        desc = batch["description"][i]

        out["instruction"].append(TEMPLATES[i % len(TEMPLATES)].format(product_name=name, category=cat))
        out["input"].append(f"Product: {name}\nCategory: {cat} > {sub}\nPrice: ₹{price:.2f}")
        out["output"].append(
            f"{name} is listed under {cat} ({sub}) with a price of ₹{price:.2f}. "
            f"Features and description: {desc}"
        )
    return out


def generate_finetuning_jsonl(parquet_input: str, jsonl_output: str):
    ds = ray.data.read_parquet(parquet_input)
    qa = ds.map_batches(format_qa_pair, batch_format="pyarrow", batch_size=500)
    print(f"Generated {qa.count()} instruction pairs.")
    print(f"Writing fine-tuning dataset to {jsonl_output}...")
    qa.write_json(jsonl_output)
    print("Instruction dataset preparation complete!")
