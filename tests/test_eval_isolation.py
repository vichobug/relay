"""The answer key in eval/ must never be readable by product code (keeps Goals 2 and 3 honest)."""
from pathlib import Path

PRODUCT = Path(__file__).parent.parent / "relay"


def test_product_code_never_references_eval_folder():
    for f in PRODUCT.rglob("*.py"):
        text = f.read_text()
        for needle in ("eval/", "seeded_gaps", "gold_questions"):
            assert needle not in text, f"{f.name} references {needle}"
