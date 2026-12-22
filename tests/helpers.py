import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SUITES_DIR = os.path.join(ROOT, "suites")


def tiny_suite_data(**over):
    data = {
        "name": "Tiny",
        "prompts": {"A": "Write a line about {product}.",
                    "B": "Write ONE line about {product}, max 20 characters. Return only the line."},
        "cases": [{"id": "c1", "vars": {"product": "tea", "keyword": "tea"}},
                  {"id": "c2", "vars": {"product": "coffee beans", "keyword": "coffee"}}],
        "checks": [{"type": "max_chars", "value": 20}],
        "samples": 2,
    }
    data.update(over)
    return data
