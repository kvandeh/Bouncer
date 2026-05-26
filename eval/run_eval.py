"""Bouncer eval harness — async/parallel."""

from __future__ import annotations

import asyncio
import csv
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))


def _load_env():
    if os.environ.get("OPENAI_API_KEY"):
        return
    for c in [HERE.parent / "src" / ".env", HERE.parent / ".env"]:
        if c.exists():
            for line in c.read_text().splitlines():
                if "=" in line and not line.strip().startswith("#"):
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    if not os.environ.get("OPENAI_API_KEY"):
        print("ERROR: OPENAI_API_KEY not set.", file=sys.stderr)
        sys.exit(1)


_load_env()
from approaches import APPROACHES, get_openai


def load_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


async def main():
    songs = load_csv(HERE / "songs.csv")
    prompts = load_csv(HERE / "prompts.csv")
    labels = load_csv(HERE / "labels.csv")
    songs_by_id = {s["id"]: s for s in songs}
    prompts_by_id = {p["id"]: p for p in prompts}

    print(
        f"Loaded {len(songs)} songs, {len(prompts)} prompts, {len(labels)} labels.\n",
        flush=True,
    )
    client = get_openai()

    results = []
    for approach in APPROACHES:
        print(f"== Running {approach.name} ==", flush=True)
        t0 = time.time()
        try:
            fx = await approach.prepare(songs, prompts, client)
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"  failed: {e}\n", flush=True)
            continue
        print(f"  prepared in {time.time()-t0:.1f}s", flush=True)

        if fx is None:
            results.append((approach, None, None, None, None))
            continue

        confusion = {"tp": 0, "tn": 0, "fp": 0, "fn": 0}
        per_prompt = defaultdict(lambda: [0, 0])
        for row in labels:
            prompt_row = prompts_by_id[row["prompt_id"]]
            song = songs_by_id[row["song_id"]]
            true_label = row["label"] == "1"
            pred = approach.decide(song, prompt_row, fx)
            correct = pred == true_label
            per_prompt[row["prompt_id"]][0] += int(correct)
            per_prompt[row["prompt_id"]][1] += 1
            if true_label and pred:
                confusion["tp"] += 1
            elif true_label and not pred:
                confusion["fn"] += 1
            elif not true_label and pred:
                confusion["fp"] += 1
            else:
                confusion["tn"] += 1

        total = sum(confusion.values())
        acc = (confusion["tp"] + confusion["tn"]) / total if total else 0
        prec = (
            confusion["tp"] / (confusion["tp"] + confusion["fp"])
            if (confusion["tp"] + confusion["fp"])
            else 0
        )
        rec = (
            confusion["tp"] / (confusion["tp"] + confusion["fn"])
            if (confusion["tp"] + confusion["fn"])
            else 0
        )
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0
        print(
            f"  Accuracy: {acc:.1%}   Precision: {prec:.1%}   Recall: {rec:.1%}   F1: {f1:.1%}",
            flush=True,
        )
        worst = sorted(per_prompt.items(), key=lambda kv: kv[1][0] / kv[1][1])[:5]
        print("  Weakest prompts:", flush=True)
        for pid, (c, t) in worst:
            print(
                f"    {pid} {prompts_by_id[pid]['prompt'][:60]:60s} {c}/{t} = {c/t:.0%}",
                flush=True,
            )
        print(flush=True)
        results.append((approach, acc, prec, rec, f1))

    print("== Leaderboard ==", flush=True)
    print(f"{'Approach':<48} {'Acc':>7} {'Prec':>7} {'Rec':>7} {'F1':>7}", flush=True)
    for r in sorted(
        [x for x in results if x[1] is not None], key=lambda x: x[1], reverse=True
    ):
        approach, acc, prec, rec, f1 = r
        print(
            f"{approach.name:<48} {acc:>6.1%} {prec:>6.1%} {rec:>6.1%} {f1:>6.1%}",
            flush=True,
        )


if __name__ == "__main__":
    asyncio.run(main())
