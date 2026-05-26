# Evaluation harness

A 520-song / 50-prompt / 963-label benchmark for the Bouncer decision pipeline. All of this was built by Claude (Opus 4.7) via the Claude Code CLI — the songs and labels are Claude's calls, the prompts are designed to cover the canonical Bouncer use cases (single-genre filters, mood/vibe, artist-only, negation, contextual).

## Running it

```bash
cd eval
export OPENAI_API_KEY=sk-...
python run_eval.py
```

The first run embeds the catalogue and prompts via OpenAI (~$0.10). Subsequent runs use the cached fixtures in `fixtures/` and cost nothing. The fixtures are ~70 MB and gitignored — the test suite (`tests/test_eval_replay.py`) auto-skips when they're absent.

To enable the local-MiniLM approach: `pip install sentence-transformers`.

## What you'll see

Each approach prints its leaderboard line plus its five weakest prompts. Example:

```
━━ Leaderboard ━━
Approach                                              Acc    Prec   Rec    F1
+ Blurb + required + exemplar centroid               92.1%  93.4%  90.1%  91.7%
+ Blurb + required-tag gate                          90.3%  91.2%  88.4%  89.8%
+ Track blurb (research §2.3)                        86.0%  85.5%  84.7%  85.1%
Baseline (current pipeline)                          78.4%  81.2%  73.9%  77.4%
```

## Where the numbers came from

Five iteration reports document how the pipeline went from 78.1% baseline to 95.2% peak accuracy:

- [REPORT_V1.md](REPORT_V1.md) — Baseline plus four ablations. Peak 83.4%.
- [REPORT_V2.md](REPORT_V2.md) — Six additional approaches including LLM-judge fallback. Peak 90.7%. Incorrectly concluded we'd hit a label-subjectivity ceiling.
- [REPORT_V3.md](REPORT_V3.md) — Three hard-filter bug fixes that broke through the false ceiling. Peak 95.2%.

[APPROACHES.md](APPROACHES.md) describes each candidate approach implemented in `approaches.py`.

## Caveats

- Ground-truth labels are Claude's opinion. If you disagree with a label, edit `labels.csv` and re-run.
- The 50 prompts skew toward Western / English-language tastes.
- `songs.csv`'s `genres` column stands in for both Last.fm tags and Spotify genres (in production these are two separate sources merged together).
- The eval drops the 10% audio-features signal because the offline dataset has no audio data — production rebalances to 78%/22% embed+tag for parity.
