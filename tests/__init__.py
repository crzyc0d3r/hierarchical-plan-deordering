"""Shared grounded plan fixtures for the test suite."""

import json
from pathlib import Path


def fixture(name="document"):
    file = Path(__file__).resolve().parents[1] / "fixtures" / (name + ".json")
    return json.loads(file.read_text(encoding="utf-8"))


def flat(actions, *, initial=(), goal=(), before=()):
    return {
        "initial": list(initial), "goal": list(goal), "actions": actions, "root": "root",
        "methods": [{"id": "root", "children": [a["id"] for a in actions],
                     "before": list(before)}],
    }
