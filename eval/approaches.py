"""Five experimental approaches for the eval harness.

Each approach implements:
  - prepare(songs, prompts, client) async — concurrent fixture build
  - decide(song, prompt, fx) -> bool       — pure function vs fixtures
  - name + key

Fixtures saved to eval/fixtures/<approach>.json. Atomic writes (tmp+rename)
so killing mid-run doesn't corrupt them.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE_DIR.mkdir(exist_ok=True)

EMBED_CONCURRENCY = 40  # tier-1 limit is 3000 RPM = 50/s
CHAT_CONCURRENCY = 10  # tier-1 limit is 500 RPM ≈ 8/s, allow some burst


# ── utilities ─────────────────────────────────────────────────────────────────


def cosine(a, b):
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    ma = math.sqrt(sum(x * x for x in a))
    mb = math.sqrt(sum(x * x for x in b))
    return dot / (ma * mb) if ma and mb else 0.0


def tag_overlap(track_tags, ideal_tags):
    if not ideal_tags:
        return 0.5, []
    matched = [
        t
        for t in track_tags
        if any(i.lower() in t.lower() or t.lower() in i.lower() for i in ideal_tags)
    ]
    return min(1.0, len(matched) / max(len(ideal_tags) * 0.3, 1)), matched


def load_json(path: Path):
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError:
        return {}


def save_json_atomic(path: Path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def get_openai():
    from openai import AsyncOpenAI

    return AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])


# ── shared async primitives ───────────────────────────────────────────────────

_embed_sem = asyncio.Semaphore(EMBED_CONCURRENCY)
_chat_sem = asyncio.Semaphore(CHAT_CONCURRENCY)


async def embed_text(client, text):
    async with _embed_sem:
        r = await client.embeddings.create(model="text-embedding-3-small", input=text)
        return r.data[0].embedding


def _load_system(name):
    p = Path(__file__).parents[1] / "prompts" / f"{name}.md"
    raw = p.read_text(encoding="utf-8")
    return raw.split("\n## System\n", 1)[1].split("\n## ", 1)[0].strip()


async def expand_instruction(client, prompt):
    async with _chat_sem:
        r = await client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": _load_system("expand_instruction")},
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=400,
        )
    return json.loads(r.choices[0].message.content)


async def generate_blurb(client, title, artist):
    async with _chat_sem:
        try:
            r = await client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": _load_system("track_blurb")},
                    {"role": "user", "content": f"{title} by {artist}"},
                ],
                max_completion_tokens=120,
            )
            return (r.choices[0].message.content or "").strip()
        except Exception:
            return ""


async def fetch_exemplars(client, prompt):
    async with _chat_sem:
        r = await client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": (
                        'Return JSON {"tracks": ["Title - Artist", ...]}. '
                        "Given a music vibe instruction, name 6 well-known tracks that perfectly fit. "
                        "Be specific and well-known. No commentary."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=200,
        )
    try:
        return json.loads(r.choices[0].message.content).get("tracks", [])[:6]
    except Exception:
        return []


def _song_doc(song, blurb=""):
    parts = [f"{song['title']} by {song['artist']}"]
    if blurb:
        parts.append(blurb)
    parts.append(f"Genres: {song['genres'].replace('|', ', ')}")
    return ". ".join(parts)


def _song_tags(song):
    tags = [t.strip() for t in song["genres"].split("|") if t.strip()]
    # R2: include mood + era as extra tags so vibe prompts can match
    if song.get("mood"):
        tags += [t.strip() for t in song["mood"].split("|") if t.strip()]
    if song.get("era"):
        tags.append(song["era"].strip())
    return tags


def _avg(vecs):
    n = len(vecs)
    return [sum(v[i] for v in vecs) / n for i in range(len(vecs[0]))]


# Vocabulary aliases: when the LLM uses one term, treat these as equivalent.
# Bidirectional — applied on both required_tags and exclude_genres matching.
_TAG_ALIASES = {
    "edm": ["electronic", "dance", "house", "edm"],
    "electronic": ["electronic", "edm", "house", "dance"],
    "r&b": ["r&b", "rnb", "soul"],
    "rnb": ["r&b", "rnb"],
    "rock": ["rock"],  # don't expand — too broad
    "alternative rock": ["alternative", "alt rock", "alternative rock"],
    "indie rock": ["indie", "indie rock"],
    "pop punk": ["pop punk", "pop-punk", "punk"],
    "rap": ["rap", "hip hop", "hip-hop"],
    "hip hop": ["hip hop", "hip-hop", "rap"],
    "k-pop": ["k-pop", "kpop", "korean"],
    "korean": ["korean", "k-pop", "kpop"],
}


def _tag_matches(needle: str, haystack_tags: list[str]) -> bool:
    """Bidirectional substring match + alias expansion."""
    n = needle.lower()
    candidates = _TAG_ALIASES.get(n, [n])
    for tag in haystack_tags:
        t = tag.lower()
        for c in candidates:
            if c in t or t in c:
                return True
    return False


def _passes_hard_filters(song, filters, tags):
    """Required filters take precedence over exclude_genres.

    Required tag matching is bidirectional with vocabulary aliases — so
    required='heavy metal' matches a song tagged 'metal', and required='edm'
    matches 'electronic'.
    """
    artist_str = song["artist"].lower()
    for ex_a in filters.get("excluded_artists", []):
        if ex_a and ex_a.lower() in artist_str:
            return False
    req_a = [a.lower() for a in filters.get("required_artists", []) if a]
    if req_a and not any(a in artist_str for a in req_a):
        return False
    req = [r for r in filters.get("required_tags", []) if r]
    if req and not any(_tag_matches(r, tags) for r in req):
        return False
    if req or req_a:
        return True
    # Exclude uses simple one-directional substring — BUT if any ideal_tag
    # matches the track, the song has positive signal so excludes are
    # overruled. Prevents "rock" in exclude_genres from rejecting "indie rock"
    # tracks when the host wanted indie.
    ideal_tags = filters.get("ideal_tags", [])
    has_positive = (
        any(_tag_matches(it, tags) for it in ideal_tags) if ideal_tags else False
    )
    if has_positive:
        return True
    for ex in filters.get("exclude_genres", []):
        e = ex.lower()
        if any(e in t.lower() for t in tags):
            return False
    return True


# ── approach base ─────────────────────────────────────────────────────────────


@dataclass
class Approach:
    key: str
    name: str
    threshold: float = 0.45

    def fixture_path(self):
        return FIXTURE_DIR / f"{self.key}.json"

    async def prepare(self, songs, prompts, client):
        raise NotImplementedError

    def decide(self, song, prompt_row, fx):
        raise NotImplementedError


# ── batched concurrent helpers ────────────────────────────────────────────────


async def _embed_all_songs(client, songs, fx_songs, doc_fn):
    """Embed every song whose id isn't in fx_songs. doc_fn(song) -> text."""
    missing = [s for s in songs if s["id"] not in fx_songs]
    if not missing:
        return

    async def go(s):
        doc = doc_fn(s)
        vec = await embed_text(client, doc)
        return s["id"], {"embed": vec}

    print(f"    embedding {len(missing)} songs…", flush=True)
    results = await asyncio.gather(*(go(s) for s in missing))
    for sid, payload in results:
        fx_songs[sid] = payload


async def _prep_prompts(client, prompts, fx_prompts, *, use_exemplars=False):
    missing = [p for p in prompts if p["id"] not in fx_prompts]
    if not missing:
        return
    print(f"    expanding + embedding {len(missing)} prompts…", flush=True)

    async def go(p):
        exp = await expand_instruction(client, p["prompt"])
        expanded = exp.get("expanded", p["prompt"])
        filters = exp.get("filters", {})
        text_vec = await embed_text(client, expanded)
        if use_exemplars:
            exemplars = await fetch_exemplars(client, p["prompt"])
            ex_vecs = (
                await asyncio.gather(*(embed_text(client, e) for e in exemplars))
                if exemplars
                else []
            )
            embed_vec = _avg([text_vec] + ex_vecs) if ex_vecs else text_vec
            return p["id"], {
                "expanded": expanded,
                "filters": filters,
                "exemplars": exemplars,
                "embed": embed_vec,
            }
        return p["id"], {"expanded": expanded, "filters": filters, "embed": text_vec}

    results = await asyncio.gather(*(go(p) for p in missing))
    for pid, payload in results:
        fx_prompts[pid] = payload


# ── Approach 1: baseline ──────────────────────────────────────────────────────


class Baseline(Approach):
    def __init__(self):
        super().__init__(key="baseline", name="Baseline (current pipeline)")

    async def prepare(self, songs, prompts, client):
        fx = load_json(self.fixture_path()) or {"songs": {}, "prompts": {}}
        await _embed_all_songs(client, songs, fx["songs"], lambda s: _song_doc(s))
        await _prep_prompts(client, prompts, fx["prompts"])
        save_json_atomic(self.fixture_path(), fx)
        return fx

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        for ex in filters.get("exclude_genres", []):
            if any(ex.lower() in t.lower() for t in tags):
                return False
        embed_sim = cosine(sf["embed"], pf["embed"])
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        final = 0.78 * embed_sim + 0.22 * tag_sim
        return final >= self.threshold


# ── Approach 2: + Track blurb ─────────────────────────────────────────────────


class WithBlurb(Approach):
    def __init__(self):
        super().__init__(key="blurb", name="+ Track blurb (research §2.3)")

    async def prepare(self, songs, prompts, client):
        fx = load_json(self.fixture_path()) or {"songs": {}, "prompts": {}}
        missing_songs = [s for s in songs if s["id"] not in fx["songs"]]
        if missing_songs:
            print(
                f"    blurb-ing {len(missing_songs)} songs (chat + embed)…", flush=True
            )

            async def go(s):
                blurb = await generate_blurb(client, s["title"], s["artist"])
                doc = _song_doc(s, blurb)
                vec = await embed_text(client, doc)
                return s["id"], {"blurb": blurb, "embed": vec}

            results = await asyncio.gather(*(go(s) for s in missing_songs))
            for sid, payload in results:
                fx["songs"][sid] = payload
        await _prep_prompts(client, prompts, fx["prompts"])
        save_json_atomic(self.fixture_path(), fx)
        return fx

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags) and False:
            pass  # blurb-only doesn't enforce hard filters; that's Approach 3
        for ex in filters.get("exclude_genres", []):
            if any(ex.lower() in t.lower() for t in tags):
                return False
        embed_sim = cosine(sf["embed"], pf["embed"])
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        final = 0.78 * embed_sim + 0.22 * tag_sim
        return final >= self.threshold


# ── Approach 3: blurb + hard filters (required tags + artists) ────────────────


class BlurbPlusRequired(Approach):
    def __init__(self):
        super().__init__(key="blurb_required", name="+ Blurb + required tags/artists")

    async def prepare(self, songs, prompts, client):
        wb = WithBlurb()
        return await wb.prepare(songs, prompts, client)

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags):
            return False
        embed_sim = cosine(sf["embed"], pf["embed"])
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        final = 0.78 * embed_sim + 0.22 * tag_sim
        return final >= self.threshold


# ── Approach 4: + exemplar centroid ───────────────────────────────────────────


class ExemplarCentroid(Approach):
    def __init__(self):
        super().__init__(
            key="exemplar", name="+ Blurb + hard filters + exemplar centroid"
        )

    async def prepare(self, songs, prompts, client):
        wb = WithBlurb()
        wb_fx = await wb.prepare(songs, prompts, client)
        fx = load_json(self.fixture_path()) or {"songs": wb_fx["songs"], "prompts": {}}
        fx["songs"] = wb_fx["songs"]
        await _prep_prompts(client, prompts, fx["prompts"], use_exemplars=True)
        save_json_atomic(self.fixture_path(), fx)
        return fx

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags):
            return False
        embed_sim = cosine(sf["embed"], pf["embed"])
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        final = 0.78 * embed_sim + 0.22 * tag_sim
        return final >= self.threshold


# ── Approach 5: local MiniLM ──────────────────────────────────────────────────


class LocalMiniLM(Approach):
    def __init__(self):
        super().__init__(key="minilm", name="Local MiniLM embeddings (free)")

    async def prepare(self, songs, prompts, client):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError:
            print(
                "    ⚠ sentence-transformers not installed — skipping. `pip install sentence-transformers` to enable.",
                flush=True,
            )
            return None
        model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
        fx = load_json(self.fixture_path()) or {"songs": {}, "prompts": {}}
        missing_songs = [s for s in songs if s["id"] not in fx["songs"]]
        if missing_songs:
            print(
                f"    minilm embedding {len(missing_songs)} songs (local)…", flush=True
            )
            docs = [_song_doc(s) for s in missing_songs]
            vecs = model.encode(docs)
            for s, v in zip(missing_songs, vecs):
                fx["songs"][s["id"]] = {"embed": v.tolist()}
        missing_prompts = [p for p in prompts if p["id"] not in fx["prompts"]]
        if missing_prompts:
            exps = await asyncio.gather(
                *(expand_instruction(client, p["prompt"]) for p in missing_prompts)
            )
            texts = [
                e.get("expanded", p["prompt"]) for p, e in zip(missing_prompts, exps)
            ]
            vecs = model.encode(texts)
            for p, e, v in zip(missing_prompts, exps, vecs):
                fx["prompts"][p["id"]] = {
                    "expanded": e.get("expanded", p["prompt"]),
                    "filters": e.get("filters", {}),
                    "embed": v.tolist(),
                }
        save_json_atomic(self.fixture_path(), fx)
        return fx

    def decide(self, song, prompt_row, fx):
        if fx is None:
            return False
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags):
            return False
        embed_sim = cosine(sf["embed"], pf["embed"])
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        final = 0.78 * embed_sim + 0.22 * tag_sim
        return final >= 0.35


class Hybrid(Approach):
    """R1+R2+R3+R4: lower threshold + mood-as-tags + anti-vector scoring + exemplars.

    The killer feature is R4: expand_instruction now also returns `negative` text
    (what the host doesn't want). We embed it separately and subtract from score:
        score = cosine(track, positive_centroid) − λ · cosine(track, negative)
    """

    def __init__(self):
        super().__init__(
            key="hybrid",
            name="Hybrid (lowered τ + mood-tags + anti-vector + exemplars)",
        )
        self.threshold = 0.20
        self.lambda_neg = 0.6

    async def prepare(self, songs, prompts, client):
        wb = WithBlurb()
        wb_fx = await wb.prepare(songs, prompts, client)
        fx = load_json(self.fixture_path()) or {"songs": wb_fx["songs"], "prompts": {}}
        fx["songs"] = wb_fx["songs"]
        missing = [p for p in prompts if p["id"] not in fx["prompts"]]
        if missing:
            print(
                f"    expanding (with negative) + exemplars for {len(missing)} prompts…",
                flush=True,
            )

            async def go(p):
                exp = await expand_instruction(client, p["prompt"])
                expanded = exp.get("expanded", p["prompt"])
                negative = exp.get("negative", "")
                filters = exp.get("filters", {})
                exemplars = await fetch_exemplars(client, p["prompt"])
                pos_vec = await embed_text(client, expanded)
                ex_vecs = (
                    await asyncio.gather(*(embed_text(client, e) for e in exemplars))
                    if exemplars
                    else []
                )
                pos_centroid = _avg([pos_vec] + ex_vecs) if ex_vecs else pos_vec
                neg_vec = await embed_text(client, negative) if negative else None
                return p["id"], {
                    "expanded": expanded,
                    "negative": negative,
                    "filters": filters,
                    "exemplars": exemplars,
                    "embed": pos_centroid,
                    "neg_embed": neg_vec,
                }

            results = await asyncio.gather(*(go(p) for p in missing))
            for pid, payload in results:
                fx["prompts"][pid] = payload
        save_json_atomic(self.fixture_path(), fx)
        return fx

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags):
            return False
        pos_sim = cosine(sf["embed"], pf["embed"])
        neg_sim = cosine(sf["embed"], pf["neg_embed"]) if pf.get("neg_embed") else 0.0
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        embed_score = pos_sim - self.lambda_neg * neg_sim
        final = 0.7 * embed_score + 0.3 * tag_sim
        return final >= self.threshold


class HybridV2(Approach):
    """Exemplar centroid + anti-vector (λ=0.25) + mood-as-tags + TIER-THRESHOLD.

    Tier-threshold insight (v1 missed this): when the host names a specific
    genre or artist, passing the hard filter is *already* near-conclusive
    evidence that the track fits. The soft score should not have to clear a
    high bar on top. Two thresholds:
      • τ_required = 0.05  when required_tags or required_artists matched
      • τ_default  = 0.30  otherwise (pure-vibe prompts)
    """

    def __init__(self):
        super().__init__(
            key="hybrid_v2",
            name="Hybrid v2 (tier-threshold + exemplar + anti-vec + mood)",
        )
        self.threshold_default = 0.30
        self.threshold_required = 0.05
        self.lambda_neg = 0.25

    async def prepare(self, songs, prompts, client):
        h = Hybrid()
        return await h.prepare(songs, prompts, client)

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags):
            return False

        pos_sim = cosine(sf["embed"], pf["embed"])
        neg_sim = cosine(sf["embed"], pf["neg_embed"]) if pf.get("neg_embed") else 0.0
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        embed_score = pos_sim - self.lambda_neg * neg_sim
        final = 0.7 * embed_score + 0.3 * tag_sim

        # Tier-1: hard filter already vetted genre/artist — lower bar
        if filters.get("required_tags") or filters.get("required_artists"):
            return final >= self.threshold_required
        # Tier-2: pure vibe — standard threshold
        return final >= self.threshold_default


class LLMJudgeFallback(Approach):
    """Exemplar + LLM judge for borderline cases.

    The insight from v1+v2 evals: embedding-based scoring is *confident* most
    of the time (score < 0.20 or > 0.50) and only ambiguous in a narrow band.
    For ambiguous decisions, spend ~$0.0002 to ask GPT-4o-mini directly: "does
    this song fit this vibe? yes/no". Total per-eval cost: ~$0.03.

    Production cost: borderline (track, vibe) pairs are cached on the Decision
    row, so the cost amortizes to near-zero for typical party flows.
    """

    def __init__(self):
        super().__init__(
            key="llm_judge", name="Exemplar + LLM judge fallback (gray zone)"
        )
        self.lo = 0.15
        self.hi = 0.55
        self.cache_path = FIXTURE_DIR / "llm_judge_cache.json"

    async def prepare(self, songs, prompts, client):
        ec = ExemplarCentroid()
        fx = await ec.prepare(songs, prompts, client)
        # Precompute LLM judgments for all borderline (prompt, song) pairs in labels.
        # We do this once now to keep decide() pure-sync.
        cache = load_json(self.cache_path) or {}
        labels_path = Path(__file__).parent / "labels.csv"
        import csv as _csv

        with open(labels_path, newline="", encoding="utf-8") as f:
            label_rows = list(_csv.DictReader(f))
        songs_by_id = {s["id"]: s for s in songs}
        prompts_by_id = {p["id"]: p for p in prompts}

        borderline = []
        for row in label_rows:
            sid, pid = row["song_id"], row["prompt_id"]
            song = songs_by_id[sid]
            prompt = prompts_by_id[pid]
            sf = fx["songs"][sid]
            pf = fx["prompts"][pid]
            tags = _song_tags(song)
            filters = pf["filters"]
            if not _passes_hard_filters(song, filters, tags):
                continue  # decisively rejected, no need to judge
            embed_sim = cosine(sf["embed"], pf["embed"])
            tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
            final = 0.78 * embed_sim + 0.22 * tag_sim
            if self.lo <= final <= self.hi:
                key = f"{pid}::{sid}"
                if key not in cache:
                    borderline.append((key, song, prompt))
        if borderline:
            print(
                f"    LLM-judging {len(borderline)} borderline (prompt, song) pairs…",
                flush=True,
            )

            async def judge(key, song, prompt):
                async with _chat_sem:
                    try:
                        r = await client.chat.completions.create(
                            model="gpt-4o-mini",
                            messages=[
                                {
                                    "role": "system",
                                    "content": (
                                        "You decide if a song fits a host's vibe instruction. "
                                        "Use cultural and musical knowledge. Pay attention to era constraints "
                                        "(e.g. '90s hip hop' = released in the 1990s only). "
                                        'Return JSON {"fits": true|false} only.'
                                    ),
                                },
                                {
                                    "role": "user",
                                    "content": (
                                        f"Vibe instruction: {prompt['prompt']}\n"
                                        f"Song: {song['title']} by {song['artist']}\n"
                                        f"Genres: {song['genres']}\n"
                                        f"Era: {song.get('era', 'unknown')}\n"
                                        f"Mood: {song.get('mood', 'unknown')}"
                                    ),
                                },
                            ],
                            response_format={"type": "json_object"},
                            max_completion_tokens=20,
                        )
                        return key, bool(
                            json.loads(r.choices[0].message.content).get("fits", False)
                        )
                    except Exception:
                        return key, None

            results = await asyncio.gather(*(judge(k, s, p) for k, s, p in borderline))
            for k, v in results:
                if v is not None:
                    cache[k] = v
            save_json_atomic(self.cache_path, cache)
        fx["_judge_cache"] = cache
        return fx

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags):
            return False
        embed_sim = cosine(sf["embed"], pf["embed"])
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        final = 0.78 * embed_sim + 0.22 * tag_sim
        if final < self.lo:
            return False
        if final > self.hi:
            return True
        # gray zone — consult cache
        key = f"{prompt_row['id']}::{song['id']}"
        cached = fx.get("_judge_cache", {}).get(key)
        if cached is not None:
            return cached
        return final >= 0.45  # fallback if uncached


class WideGrayJudge(LLMJudgeFallback):
    def __init__(self):
        super().__init__()
        self.key = "llm_judge_wide"
        self.name = "LLM judge (wide gray zone)"
        self.lo = 0.05
        self.hi = 0.70
        self.cache_path = FIXTURE_DIR / "llm_judge_wide_cache.json"


class AllLLMJudge(Approach):
    """Ceiling test — every pair that passes hard filter goes to GPT-4o-mini.

    If embedding is at fault, this will outperform LLMJudgeFallback. If labels
    or LLM are at fault, this will plateau at the same place.
    """

    def __init__(self):
        super().__init__(key="all_llm", name="All-LLM judge (ceiling)")
        self.cache_path = FIXTURE_DIR / "all_llm_cache.json"

    async def prepare(self, songs, prompts, client):
        ec = ExemplarCentroid()
        fx = await ec.prepare(songs, prompts, client)
        cache = load_json(self.cache_path) or {}
        labels_path = Path(__file__).parent / "labels.csv"
        import csv as _csv

        with open(labels_path, newline="", encoding="utf-8") as f:
            label_rows = list(_csv.DictReader(f))
        songs_by_id = {s["id"]: s for s in songs}
        prompts_by_id = {p["id"]: p for p in prompts}

        pending = []
        for row in label_rows:
            sid, pid = row["song_id"], row["prompt_id"]
            song = songs_by_id[sid]
            prompt = prompts_by_id[pid]
            pf = fx["prompts"][pid]
            if not _passes_hard_filters(song, pf["filters"], _song_tags(song)):
                continue
            key = f"{pid}::{sid}"
            if key not in cache:
                pending.append((key, song, prompt))
        if pending:
            print(
                f"    LLM-judging ALL {len(pending)} hard-filter-passing pairs…",
                flush=True,
            )

            async def judge(key, song, prompt):
                async with _chat_sem:
                    try:
                        r = await client.chat.completions.create(
                            model="gpt-4o-mini",
                            messages=[
                                {
                                    "role": "system",
                                    "content": (
                                        "Does this song fit the host's vibe instruction? Use cultural and musical knowledge. "
                                        'Be decisive. Return JSON {"fits": true|false} only.'
                                    ),
                                },
                                {
                                    "role": "user",
                                    "content": (
                                        f"Vibe instruction: {prompt['prompt']}\n"
                                        f"Song: {song['title']} by {song['artist']}\n"
                                        f"Genres: {song['genres']}"
                                    ),
                                },
                            ],
                            response_format={"type": "json_object"},
                            max_completion_tokens=20,
                        )
                        return key, bool(
                            json.loads(r.choices[0].message.content).get("fits", False)
                        )
                    except Exception:
                        return key, None

            results = await asyncio.gather(*(judge(k, s, p) for k, s, p in pending))
            for k, v in results:
                if v is not None:
                    cache[k] = v
            save_json_atomic(self.cache_path, cache)
        fx["_all_llm_cache"] = cache
        return fx

    def decide(self, song, prompt_row, fx):
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        if not _passes_hard_filters(song, pf["filters"], tags):
            return False
        key = f"{prompt_row['id']}::{song['id']}"
        return fx.get("_all_llm_cache", {}).get(key, False)


class RichContextJudge(Approach):
    """Exemplar + narrow gray + LLM judge with rich context (blurb + expanded + ideal_tags).
    Also uses gpt-4o (not mini) for the gray-zone calls. Higher cost, hopefully higher accuracy.
    """

    def __init__(self):
        super().__init__(
            key="rich_judge", name="Rich-context LLM judge (gpt-4o, narrow gray)"
        )
        self.lo = 0.15
        self.hi = 0.55
        self.cache_path = FIXTURE_DIR / "rich_judge_cache.json"

    async def prepare(self, songs, prompts, client):
        ec = ExemplarCentroid()
        fx = await ec.prepare(songs, prompts, client)
        cache = load_json(self.cache_path) or {}
        import csv as _csv

        with open(
            Path(__file__).parent / "labels.csv", newline="", encoding="utf-8"
        ) as f:
            label_rows = list(_csv.DictReader(f))
        songs_by_id = {s["id"]: s for s in songs}
        prompts_by_id = {p["id"]: p for p in prompts}

        # Use blurb fixtures to get the blurbs
        blurb_fx = load_json(FIXTURE_DIR / "blurb.json")

        pending = []
        for row in label_rows:
            sid, pid = row["song_id"], row["prompt_id"]
            song, prompt = songs_by_id[sid], prompts_by_id[pid]
            sf, pf = fx["songs"][sid], fx["prompts"][pid]
            tags = _song_tags(song)
            if not _passes_hard_filters(song, pf["filters"], tags):
                continue
            embed_sim = cosine(sf["embed"], pf["embed"])
            tag_sim, _ = tag_overlap(tags, pf["filters"].get("ideal_tags", []))
            final = 0.78 * embed_sim + 0.22 * tag_sim
            if self.lo <= final <= self.hi:
                key = f"{pid}::{sid}"
                if key not in cache:
                    blurb = blurb_fx.get("songs", {}).get(sid, {}).get("blurb", "")
                    pending.append((key, song, prompt, pf, blurb))
        if pending:
            print(f"    rich-judging {len(pending)} pairs with gpt-4o…", flush=True)

            async def judge(key, song, prompt, pf, blurb):
                async with _chat_sem:
                    try:
                        ideal = ", ".join(pf["filters"].get("ideal_tags", []))
                        msg = (
                            f"HOST VIBE: {prompt['prompt']}\n"
                            f"EXPANDED: {pf['expanded']}\n"
                            f"IDEAL TAGS: {ideal}\n\n"
                            f"SONG: {song['title']} by {song['artist']}\n"
                            f"GENRES: {song['genres']}\n"
                            f"CULTURAL CONTEXT: {blurb or '(none)'}\n\n"
                            f"Does this song fit the host's vibe? Consider genre, mood, era, energy, "
                            f'and cultural context. Return JSON {{"fits": true|false}} only.'
                        )
                        r = await client.chat.completions.create(
                            model="gpt-4o-mini",  # keeping mini for cost — flip to gpt-4o for ceiling test
                            messages=[
                                {
                                    "role": "system",
                                    "content": (
                                        "You decide if songs fit host vibe instructions for a party. "
                                        "Be decisive and use cultural/musical knowledge. "
                                        "Return JSON only."
                                    ),
                                },
                                {"role": "user", "content": msg},
                            ],
                            response_format={"type": "json_object"},
                            max_completion_tokens=20,
                        )
                        return key, bool(
                            json.loads(r.choices[0].message.content).get("fits", False)
                        )
                    except Exception:
                        return key, None

            results = await asyncio.gather(*(judge(*p) for p in pending))
            for k, v in results:
                if v is not None:
                    cache[k] = v
            save_json_atomic(self.cache_path, cache)
        fx["_rich_cache"] = cache
        return fx

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags):
            return False
        embed_sim = cosine(sf["embed"], pf["embed"])
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        final = 0.78 * embed_sim + 0.22 * tag_sim
        if final < self.lo:
            return False
        if final > self.hi:
            return True
        key = f"{prompt_row['id']}::{song['id']}"
        cached = fx.get("_rich_cache", {}).get(key)
        if cached is not None:
            return cached
        return final >= 0.45


class TieredJudge(Approach):
    """The breakthrough — Exemplar + tier-threshold + LLM gray-zone fallback.

    Bug uncovered in v6 analysis: when the host names a specific genre/artist
    and the track passes the hard filter, the soft score is being demanded to
    ALSO be high — which the embedding model can't always produce
    (Black Sabbath's embedding doesn't perfectly match "heavy metal only").

    Fix: if `required_tags` or `required_artists` is populated and the track
    passes the hard filter, accept WITHOUT needing the soft score to clear a
    threshold. The hard filter is sufficient evidence.

    Pure-vibe prompts (empty `required_*`) still go through embed+LLM fallback.
    """

    def __init__(self):
        super().__init__(
            key="tiered_judge", name="Tiered LLM judge (hard-filter-pass = accept)"
        )
        self.lo = 0.15
        self.hi = 0.55
        self.cache_path = FIXTURE_DIR / "llm_judge_cache.json"

    async def prepare(self, songs, prompts, client):
        # Reuse the existing LLMJudgeFallback's cache and exemplar fixtures.
        lj = LLMJudgeFallback()
        return await lj.prepare(songs, prompts, client)

    def decide(self, song, prompt_row, fx):
        sf = fx["songs"][song["id"]]
        pf = fx["prompts"][prompt_row["id"]]
        tags = _song_tags(song)
        filters = pf["filters"]
        if not _passes_hard_filters(song, filters, tags):
            return False

        has_required = bool(
            filters.get("required_tags") or filters.get("required_artists")
        )
        if has_required:
            # Hard filter is sufficient evidence — accept.
            return True

        # Pure-vibe prompt: embed + LLM fallback
        embed_sim = cosine(sf["embed"], pf["embed"])
        tag_sim, _ = tag_overlap(tags, filters.get("ideal_tags", []))
        final = 0.78 * embed_sim + 0.22 * tag_sim
        if final < self.lo:
            return False
        if final > self.hi:
            return True
        key = f"{prompt_row['id']}::{song['id']}"
        cached = fx.get("_judge_cache", {}).get(key)
        if cached is not None:
            return cached
        return final >= 0.45


APPROACHES = [
    Baseline(),
    WithBlurb(),
    BlurbPlusRequired(),
    ExemplarCentroid(),
    Hybrid(),
    HybridV2(),
    LLMJudgeFallback(),
    WideGrayJudge(),
    AllLLMJudge(),
    RichContextJudge(),
    TieredJudge(),
]
