"""A small, repeatable baseline; it is not a measure of production accuracy."""
import json
from pathlib import Path

import pytest

from app.support_chat_graph import _detect, initial_state

CASES = json.loads((Path(__file__).parent / "data/dialogue_evaluation.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[case["text"] for case in CASES])
def test_dialogue_routing_baseline(case, monkeypatch):
    monkeypatch.setattr("app.support_ops.published_flows", lambda: [])
    route, detail = _detect({"text":case["text"], "obj":{}, "state":initial_state(),
                             "semantic":case.get("semantic", {})})
    assert route == case["route"]
    if "kind" in case:
        assert detail["kind"] == case["kind"]
