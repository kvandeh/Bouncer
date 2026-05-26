# Eval approaches

> Written by Claude (Opus 4.7). Each approach is implemented in [approaches.py](approaches.py) and runs against `songs.csv` / `prompts.csv` / `labels.csv` via `python run_eval.py`. First run embeds the catalogue (~$0.10), reruns are free.

Five approach families were tested across three iteration reports ([REPORT_V1](REPORT_V1.md), [REPORT_V2](REPORT_V2.md), [REPORT_V3](REPORT_V3.md)). The numbers below are final, from V3.

| # | Approach | First-run cost | Per-decision cost | Final accuracy |
|---|---|---|---|---|
| 1 | Baseline (current pipeline) | $0.01 | $0 | 78.1% |
| 2 | + Track blurb (research §2.3) | +$0.05 | $0 | 81.8% |
| 3 | + Required-tags hard filter | $0 (reuses #2) | $0 | 86.6% |
| 4 | + Exemplar centroid | +$0.02 | $0 | 90.9% |
| 5 | Local MiniLM (no OpenAI embeds) | $0 local | $0 | not run |
| — | Winner: #4 + LLM-judge fallback + 3 hard-filter fixes | +$0.07 | ~$0.0002 (cached) | **95.2%** |

---

## 1. Baseline

Embed `"Title by Artist. Genres: ..."`. Compare to the embedded `expanded_query` from `expand_instruction`. Score = 78% embedding + 22% tag overlap (the production pipeline also has a 10% audio term, dropped here because the eval dataset has no audio data). Threshold 0.45.

Weak spot: songs with sparse metadata. When the track doc is just `"Title by Artist"`, cosine similarity against `"hip hop banger"` is approximately random.

## 2. + Track blurb (research §2.3 — Doh et al., 2024)

Before embedding a track, ask GPT-4o-mini to write a one-liner: `"Brooklyn drill / hip-hop, 2020, energetic, popular on TikTok"`. Embed `title + artist + blurb + genres + tags` instead of just metadata.

The embedding model doesn't have encyclopedic per-track knowledge — GPT does. A single $0.0001 call per new track injects that knowledge, then it's cached forever. Doh et al. measured large retrieval improvements from exactly this technique.

The risk is that GPT hallucinates a blurb for an unknown song and confidently mis-genres it. The blurb prompt explicitly tells the model to return `"unknown song, no information"` when it doesn't know, which mitigates but doesn't eliminate this.

## 3. + Blurb + required-tags hard filter

Same embeddings as #2 but `decide()` also enforces `required_tags` from the instruction. If the host says "hip hop only," the expansion produces `required_tags: ["hip hop", "rap"]` and any track without one of those tags is rejected before scoring.

Wins on prompts like "Lush Life vs hardbass" — the hardbass track fails the required-tags gate regardless of cosine. Loses on vibe prompts where `expand_instruction` over-populates `required_tags` and rejects legitimate matches (see V2 §3.4).

## 4. + Blurb + required + exemplar centroid

When expanding the instruction, also ask GPT to name 6 ideal example tracks. Embed each. The instruction's match vector is the *average* of (expanded-text embedding + 6 exemplar embeddings).

The intuition is that a vibe is fuzzy. A single embedding point is a fragile representation of "what the host means." Averaging in real-track exemplars defines a *region* in embedding space that's a better target — borrows from prompt-tuning and example-based reasoning literature.

Adds ~6 extra embeddings per prompt (~$0.0001) and one ~50-token GPT call per prompt (~$0.0002). Risk: GPT names exemplars that aren't well-known or that drift from the prompt's intent.

## 5. Local MiniLM

Replace OpenAI's `text-embedding-3-small` with `sentence-transformers/all-MiniLM-L6-v2` running locally. Zero per-embedding cost. Still uses GPT for `expand_instruction` (could also be replaced by a local LLM).

Not run in the final eval — `sentence-transformers` was not installed in the test environment. Implementation is in `approaches.py`. Industry precedent: Moodika (the Medium project closest to Bouncer) used this exact model.

Expect a 5–15% accuracy hit relative to OpenAI embeddings — MiniLM is trained on shorter texts and has less cultural breadth. The question is whether the gap is worth the savings at scale.

Install with `pip install sentence-transformers` then rerun.

---

## Common failure patterns

When reading the `Weakest prompts` output:

- **Era-specific prompts** ("90s hip hop") rely on the model knowing release years — the GPT blurb helps significantly.
- **Artist-specific prompts** ("Drake only") are easy for required-artist filters and hard for pure embedding.
- **Genre-negation prompts** ("no rap") are the hardest — embedding alone can't reliably exclude. This is where `exclude_genres` from the expansion matters most, and where the V3 bug fixes had the biggest impact.

---

## Stretch ideas not yet implemented

- **CLAP audio embeddings** — replace the deprecated Spotify audio-features signal (stub at `src/api/modules/clap_stub.py`).
- **Learn-to-rank on host overrides** — fit a tiny logistic regression on `[embed_sim, tag_sim, audio_sim]` per host using their override history.
- **Cross-encoder rerank** — for marginal cases, run a sentence-transformer cross-encoder for a second pass.
- **Per-host threshold learning** — observe override rate, adjust threshold.
- **`required_era` schema field** — accounts for ~10 of the 46 remaining eval errors (see V3 §7).
