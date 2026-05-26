import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval"
FIXTURES = EVAL / "fixtures"
sys.path.insert(0, str(EVAL))


THRESHOLDS = [
    ("baseline", "Baseline", 0.72),
    ("blurb", "WithBlurb", 0.78),
    ("blurb_required", "BlurbPlusRequired", 0.78),
    ("exemplar", "ExemplarCentroid", 0.85),
    ("llm_judge", "LLMJudgeFallback", 0.93),
]


def _load_csv(name):
    with open(EVAL / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _accuracy(approach, fx, labels, songs_by_id, prompts_by_id):
    correct = 0
    for row in labels:
        song = songs_by_id[row["song_id"]]
        prompt = prompts_by_id[row["prompt_id"]]
        if approach.decide(song, prompt, fx) == (row["label"] == "1"):
            correct += 1
    return correct / len(labels)


_FIXTURE_SOURCE = {
    "baseline": "baseline",
    "blurb": "blurb",
    "blurb_required": "blurb",
    "exemplar": "exemplar",
    "llm_judge": "exemplar",
}


def _load_fixture(key):
    source = _FIXTURE_SOURCE.get(key, key)
    path = FIXTURES / f"{source}.json"
    if not path.exists():
        return None
    fx = json.loads(path.read_text())
    judge_cache_path = FIXTURES / "llm_judge_cache.json"
    if key == "llm_judge" and judge_cache_path.exists():
        fx["_judge_cache"] = json.loads(judge_cache_path.read_text())
    return fx


@pytest.fixture(scope="module")
def dataset():
    return {
        "labels": _load_csv("labels.csv"),
        "songs": {s["id"]: s for s in _load_csv("songs.csv")},
        "prompts": {p["id"]: p for p in _load_csv("prompts.csv")},
    }


@pytest.mark.parametrize("key,class_name,min_acc", THRESHOLDS)
def test_approach_meets_threshold(key, class_name, min_acc, dataset):
    fx = _load_fixture(key)
    if fx is None:
        pytest.skip(
            f"fixture {key}.json missing — run `python eval/run_eval.py` to populate"
        )
    from approaches import APPROACHES

    approach = next(a for a in APPROACHES if a.key == key)
    acc = _accuracy(
        approach, fx, dataset["labels"], dataset["songs"], dataset["prompts"]
    )
    assert (
        acc >= min_acc
    ), f"{class_name} accuracy {acc:.1%} fell below floor {min_acc:.0%}"


def test_winner_above_95(dataset):
    fx = _load_fixture("llm_judge")
    if fx is None:
        pytest.skip("llm_judge fixtures missing")
    from approaches import LLMJudgeFallback

    acc = _accuracy(
        LLMJudgeFallback(), fx, dataset["labels"], dataset["songs"], dataset["prompts"]
    )
    assert acc >= 0.95, f"Winning approach dropped to {acc:.1%} (was 95.2%)"


def test_no_prompt_drops_below_40_percent(dataset):
    fx = _load_fixture("llm_judge")
    if fx is None:
        pytest.skip("llm_judge fixtures missing")
    from approaches import LLMJudgeFallback

    approach = LLMJudgeFallback()
    per_prompt = defaultdict(lambda: [0, 0])
    for row in dataset["labels"]:
        song = dataset["songs"][row["song_id"]]
        prompt = dataset["prompts"][row["prompt_id"]]
        correct = approach.decide(song, prompt, fx) == (row["label"] == "1")
        per_prompt[row["prompt_id"]][0] += int(correct)
        per_prompt[row["prompt_id"]][1] += 1
    collapsed = [(pid, c, t) for pid, (c, t) in per_prompt.items() if c / t < 0.40]
    assert not collapsed, f"Prompts collapsed: {collapsed}"
