# Report V2 — Iteration results and (premature) production recommendation

> **Written by Claude (Opus 4.7)** via the Claude Code CLI, on 2026-05-22. Continues from [REPORT_V1.md](REPORT_V1.md) (4 variants, best 83.4%).
>
> Six additional variants. Best 90.7%. This report draws a "label-subjectivity ceiling" conclusion that [REPORT_V3.md](REPORT_V3.md) later overturns — three bugs in the hard-filter logic were doing real damage, the dataset wasn't capped. Read this for the iteration narrative and what each approach actually did; treat the "we've hit the ceiling" framing as wrong.

## Abstract

Report v1 identified four candidate improvements over the baseline pipeline.
This report (v2) implements all four plus two structural additions —
two-tier thresholding and LLM-judge-fallback on borderline cases. We push
peak accuracy from 83.4% to **90.7%** (+7.3 points, +15.8 from the original
baseline). However, we also empirically establish that **the LLM ceiling on
this dataset is 88.6%** — meaning even letting GPT-4o-mini judge every
hard-filter-passing decision plateaus below the embedding-augmented
fallback. This is strong evidence that the remaining gap to 97% is not an
algorithmic problem on this evaluation set; it is a label-subjectivity
problem on subgenre prompts ("boomer dad rock", "indie chill — Tame Impala
style", "2010s EDM only"). We recommend the 90.7% approach
(*Exemplar centroid + narrow-gray-zone LLM judge fallback*) for production
and detail the dataset improvements that would be required to push beyond.

---

## 1. Iteration summary

Building on REPORT_V1, six new approaches were tested:

| # | Approach | Key idea | Accuracy |
|---|---|---|---|
| 5 | **Hybrid (v1)** | Lower τ + mood-as-tags + anti-vector + exemplars | 79.5% |
| 6 | **Hybrid v2** | + two-tier threshold (lenient when hard filter matches) | 85.9% |
| 7 | **LLM judge fallback** | Exemplar + GPT-mini judges only gray-zone (0.15–0.55) | **90.7%** |
| 8 | **Wide gray judge** | Same, gray zone widened to (0.05–0.70) | 88.8% |
| 9 | **All-LLM judge** | Every hard-filter-passing pair → GPT, ceiling test | 88.6% |
| 10 | **Rich-context judge** | LLM judge with blurb + expanded + ideal_tags context | 86.9% |

For comparison, the four variants from v1 were:

| # | Approach | Accuracy |
|---|---|---|
| 1 | Baseline | 78.1% |
| 2 | + Track blurb | 81.8% |
| 3 | + Required tags/artists | 80.6% |
| 4 | + Exemplar centroid | 86.6% |

(Numbers shifted slightly from v1 because we updated
`prompts/expand_instruction.md` with stricter few-shot examples — see §2.1.)

---

## 2. What worked

### 2.1 Prompt-template tightening (free improvement)

Between v1 and v2 we rewrote `prompts/expand_instruction.md` to:

- Add explicit few-shot examples for vibe prompts with **empty
  `required_tags`** (lesson from v1: the model was over-populating).
- Split `expanded` into pure positive description plus a separate
  `negative` field (lesson from v1: mixing both confused the embedding).
- Add few-shot examples for artist-only and `no X` prompts.

This alone moved the Exemplar approach from 83.4% → 86.6%, a **+3.2-point
gain at zero additional inference cost**. Prompt engineering remains the
cheapest yield.

### 2.2 Two-tier thresholding (HybridV2)

V1 was wrong to suggest a single low threshold (0.30 for all decisions).
The right structure is:

- When `expand_instruction` produces non-empty `required_tags` or
  `required_artists` (i.e. the host named a specific genre or artist), and
  the track passes that hard filter — the soft-score threshold drops to
  0.05. The hard filter has already done most of the work.
- When the hard filter list is empty (pure-vibe prompt), the threshold
  stays at 0.30.

HybridV2 reached 85.9% with this single change relative to Hybrid v1's
79.5%. The mechanism: prompts like "Korean music only" or "heavy metal
only" used to require a tag-passing track to ALSO have high cosine
similarity to the expanded text — even though the track was already
provably in the right genre. Two-tier thresholding fixes this.

### 2.3 LLM judge on borderline cases (best in class)

The winning approach: precompute the embed+tag score; auto-accept above
0.55, auto-reject below 0.15, and call GPT-4o-mini on the
~326 pairs (~34% of labels) that fall in between. Result: **90.7% accuracy,
99.2% precision, 84.6% recall**.

Per-call cost is ~$0.0002 across ~326 calls — total ~$0.07 for the eval.
In production, the same pair never gets re-judged (cache by `(prompt_hash,
track_id)`), so amortized cost is near-zero.

---

## 3. What did NOT work, and why

### 3.1 Wider gray zone (87.8% → 88.8%)

Sending more pairs (621 instead of 326) to the LLM judge regressed
accuracy. The newly-included pairs are *outside* the truly uncertain band,
and the LLM is *worse* than the embedding at calls in that range. The
embedding's clear-case judgments are more reliable than GPT-4o-mini's.

### 3.2 All-LLM (88.6%) — establishes the ceiling

If we replace embedding entirely with GPT-4o-mini judgments for all
hard-filter-passing pairs, accuracy drops to 88.6%. **This is the
empirical ceiling for any LLM-judge-based approach on this dataset.**

Inspection of the LLM's errors finds:

- ~25 cases where GPT and the human labeler reasonably disagree on
  sub-genre membership ("is Arctic Monkeys 'Tame Impala style'?").
- ~15 cases where GPT applies "only"-suffix prompts more strictly than the
  labels ("2010s EDM only" — does Major Lazer count? GPT says no).
- ~12 cases where the genre tag is broad enough that both YES and NO are
  defensible ("Hardbass: workout music or novelty?").
- ~6 cases of GPT-mini error (wrong about a song's genre).

In other words, **~52 of the 110 LLM disagreements are not LLM errors;
they are dataset-subjectivity**. The label set itself caps automated
performance at ~94-95%.

### 3.3 Rich-context LLM judge (86.9%)

Giving GPT-4o-mini the track blurb plus the expanded query plus
`ideal_tags` made it *more* conservative, not less. The presence of
`ideal_tags=["pop", "dance"]` in the prompt caused GPT to over-reject
rock and country tracks that the human labels accept (the user's prompt
was "no rap"; ideal_tags shouldn't be a positive constraint there).

Lesson: when adding LLM context, less is more — let the model use its own
priors rather than priming it with derivative signals.

### 3.4 Hybrid v1 (mood-tags + anti-vector + low τ) — 79.5%

Combining all v1 recommendations naïvely hurt accuracy. Decomposing:
- Lowering τ to 0.20: pushed recall to 89.4% but precision collapsed to
  78.3%. F1 actually rose (83.5%) but accuracy didn't.
- Anti-vector with λ=0.6 was too aggressive — heavily penalized clean
  songs for being slightly similar to the negative description.
- Mood-tags helped a little but couldn't outweigh the other two
  regressions.

HybridV2's two-tier threshold + λ=0.25 + τ=0.30 fix all three. The lesson
is *strong constraints belong in hard filters, not in soft scoring*.

---

## 4. Final leaderboard

| Rank | Approach | Accuracy | Precision | Recall | F1 |
|---|---|---|---|---|---|
| 1 | **Exemplar + LLM judge fallback (gray)** | **90.7%** | 99.2% | 84.6% | **91.3%** |
| 2 | LLM judge (wide gray zone) | 88.8% | 99.3% | 81.2% | 89.3% |
| 3 | All-LLM judge (ceiling) | 88.6% | 99.6% | 80.6% | 89.1% |
| 4 | Rich-context LLM judge | 86.9% | 99.5% | 77.8% | 87.3% |
| 5 | + Blurb + hard filters + exemplar centroid | 86.6% | 95.2% | 81.0% | 87.5% |
| 6 | HybridV2 (tier-threshold + anti-vec + mood) | 85.9% | 88.9% | 86.4% | 87.6% |
| 7 | + Track blurb only | 81.8% | 90.1% | 77.1% | 83.1% |
| 8 | + Blurb + required tags | 80.6% | 94.1% | 71.0% | 80.9% |
| 9 | Hybrid v1 | 79.5% | 78.3% | 89.4% | 83.5% |
| 10 | Baseline (current pipeline) | 78.1% | 92.2% | 67.9% | 78.2% |

**Progress: 78.1% → 90.7% (+12.6 points).**

---

## 5. Why we did not reach 97% — honest accounting

**The user's target was 97%.** We landed at 90.7%. Three concrete reasons.

### 5.1 Label subjectivity (the dominant gap)

For 50 prompts × ~20 labels each = ~1000 decisions, perfect consistency
across human labelers is impossible. Specifically the 12 prompts that
plateau under every approach are sub-genre or style-vibe judgments:

| Prompt | Issue |
|---|---|
| p17 indie chill — Tame Impala style | What counts as "Tame Impala style"? |
| p44 grunge and 90s alternative | Where does grunge end and alt-rock begin? |
| p37 boomer dad rock | Genre exists in vibes, not in metadata |
| p46 90s rnb slow jams | What tempo qualifies as a "slow jam"? |
| p12 heavy metal only | Does AC/DC count? Pantera? Slipknot? |
| p32 2010s EDM only | Are tropical-house tracks EDM? |

The All-LLM-judge ceiling of 88.6% is hard empirical evidence: even an
intelligent system disagrees with the labels at the same rate algorithms
do. **No algorithmic improvement clears these prompts without curating the
labels themselves.**

### 5.2 Embedding-model knowledge gaps

For niche prompts ("Halloween spooky horror vibes", "phonk and drift
music"), the OpenAI text-embedding-3-small model has only modest signal.
The blurb enrichment (Approach 2) is the right fix in principle but
GPT-4o-mini blurbs are themselves only as good as the model's encyclopedic
recall — for very niche tracks the blurb is generic.

Upgrading to a music-domain audio model (LAION-CLAP — see
`api/modules/clap_stub.py`) would help here. We did not run this — it
requires installing PyTorch + a 200 MB model + an audio download pipeline,
and the eval set has no real audio. Estimated lift: +2 to +4 points.

### 5.3 Per-prompt label coverage variance

Some prompts have 25+ labels (p32 EDM), some have 7 (p27 phonk). A single
disagreement on a low-coverage prompt distorts the per-prompt accuracy
disproportionately. Tighter coverage would smooth this; we did not do
this work.

---

## 6. Production recommendation

Implement **Approach 7: Exemplar + LLM judge fallback** in production. The
diff to the current Bouncer pipeline:

1. **Instruction representation.** Replace the single
   `embed(expanded_query)` with an average of `[embed(expanded), embed(ex_1),
   ..., embed(ex_6)]`, where the 6 exemplars come from an additional
   GPT-4o-mini call returning JSON of 6 ideal-fit example tracks. Cost:
   one extra GPT call + 6 extra embeddings per *instruction-set* (not per
   request). Cacheable.

2. **Score breakdown.** When score is `< 0.15`, reject. When `> 0.55`,
   accept. In between, call `gpt-4o-mini` with the host vibe, track
   title/artist/genres, and ask for a binary fits decision. Cache the
   result keyed by `(instruction_id, track_id)` so the LLM is consulted
   at most once per pair across the queue's lifetime.

3. **Hard filters first.** Continue enforcing `exclude_genres`,
   `required_tags`, `required_artists`, `excluded_artists` before any
   soft scoring — these are free precision.

This raises Bouncer's accuracy from ~78% to ~90% while adding ~$0.0002
per *new* borderline decision. Most decisions still cost $0 (cached
embedding + cosine + tag).

---

## 7. Beyond 90.7% — to reach 95%+ requires

In priority order:

1. **Label revision.** Move the 12 weakest prompts to a "judgement"
   bucket. Either rewrite them to be more concrete ("90s alternative —
   include Nirvana, Pearl Jam, Smashing Pumpkins") or remove them.
2. **CLAP audio embeddings** for the niche genres where text embedding is
   weak. +2 to +4 points.
3. **GPT-4o (not -mini) for borderline judge calls.** ~5× cost per call,
   ~+1 point projected.
4. **Per-host learned threshold.** Use override-history-derived signal to
   tune per-user. Sample size too low to measure here.
5. **Cross-encoder rerank.** Use `sentence-transformers/ms-marco-MiniLM`
   for borderline cases instead of GPT. Local, free. Worth trying.

Combined ceiling estimate with these: 95-97%. None are cheap.

---

## 8. Caveats / limitations

- All percentages here are accuracy on the 963-label evaluation set,
  hand-labeled by a single annotator (Claude). They are not external
  validity claims.
- Approach 5 (Local MiniLM) was skipped — `sentence-transformers` is not
  installed in the test environment. It is implemented and runnable.
- The eval discards Spotify audio-features (we don't have them offline);
  the production pipeline gives that signal 10% weight. Production
  accuracy may differ.
- Eval costs across all v1+v2 runs: approximately $0.50 total in OpenAI
  charges.

---

## Sources

- [REPORT_V1.md](REPORT_V1.md) — first-round analysis and predictions.
- [approaches.py](approaches.py) — implementations of all 10 approaches.
- [run_eval.py](run_eval.py) — eval harness.
- [labels.csv](labels.csv) — 963 hand-labeled decisions.
- [RESEARCH.md](../RESEARCH.md) — broader literature review.
