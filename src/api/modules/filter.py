import json
import os

from openai import AsyncOpenAI

_TAG_ALIASES = {
    "edm": ["electronic", "dance", "house", "edm"],
    "electronic": ["electronic", "edm", "house", "dance"],
    "r&b": ["r&b", "rnb", "soul"],
    "rnb": ["r&b", "rnb"],
    "alternative rock": ["alternative", "alt rock", "alternative rock"],
    "indie rock": ["indie", "indie rock"],
    "pop punk": ["pop punk", "pop-punk", "punk"],
    "rap": ["rap", "hip hop", "hip-hop"],
    "hip hop": ["hip hop", "hip-hop", "rap"],
    "k-pop": ["k-pop", "kpop", "korean"],
    "korean": ["korean", "k-pop", "kpop"],
}


_client: AsyncOpenAI | None = None


def _get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])
    return _client


def tag_matches(needle: str, haystack: list[str]) -> bool:
    candidates = _TAG_ALIASES.get(needle.lower(), [needle.lower()])
    for tag in haystack:
        t = tag.lower()
        if any(c in t or t in c for c in candidates):
            return True
    return False


def tag_overlap_score(
    track_tags: list[str], ideal_tags: list[str]
) -> tuple[float, list[str]]:
    if not ideal_tags:
        return 0.5, []
    matched = [t for t in track_tags if any(tag_matches(i, [t]) for i in ideal_tags)]
    return min(1.0, len(matched) / max(len(ideal_tags) * 0.3, 1)), matched


def audio_match_score(track_features: dict, ideal_features: dict) -> float:
    TEMPO_MAX = 200.0
    shared = set(track_features) & set(ideal_features)
    if not shared:
        return 0.5
    diffs = []
    for key in shared:
        t = track_features[key] / TEMPO_MAX if key == "tempo" else track_features[key]
        i = ideal_features[key] / TEMPO_MAX if key == "tempo" else ideal_features[key]
        diffs.append(abs(t - i))
    return 1.0 - (sum(diffs) / len(diffs))


def build_track_doc(
    title: str, artists: list[str], genres: list[str], tags: list[str], blurb: str = ""
) -> str:
    parts = [f"{title} by {', '.join(artists)}"]
    if blurb:
        parts.append(blurb)
    if genres:
        parts.append(f"Genres: {', '.join(genres)}")
    if tags:
        parts.append(f"Tags: {', '.join(tags)}")
    return ". ".join(parts)


def build_reason(embed_sim: float, matched_tags: list[str]) -> str:
    tag_str = (
        f" — {', '.join(matched_tags[:3])}" if matched_tags else " — no tag overlap"
    )
    if embed_sim >= 0.65:
        return f"Strong vibe match{tag_str}"
    if embed_sim >= 0.45:
        return f"Partial vibe match{tag_str}"
    return f"Doesn't fit the vibe{tag_str}"


async def expand_instruction(prompt: str) -> tuple[str, str, dict]:
    from api.modules.metrics import record_ai_call
    from api.modules.prompts import load

    r = await _get_client().chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": load("expand_instruction")},
            {"role": "user", "content": prompt},
        ],
        response_format={"type": "json_object"},
        max_completion_tokens=400,
    )
    await record_ai_call("chat", r.usage.total_tokens if r.usage else 500)
    data = json.loads(r.choices[0].message.content)
    return (
        data.get("expanded", prompt),
        data.get("negative", ""),
        data.get("filters", {}),
    )


async def generate_track_blurb(title: str, artists: list[str]) -> str:
    from api.modules.metrics import record_ai_call
    from api.modules.prompts import load

    try:
        r = await _get_client().chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": load("track_blurb")},
                {"role": "user", "content": f"{title} by {', '.join(artists)}"},
            ],
            max_completion_tokens=120,
        )
        await record_ai_call("chat", r.usage.total_tokens if r.usage else 80)
        return (r.choices[0].message.content or "").strip()
    except Exception:
        return ""


async def generate_exemplars(prompt: str) -> list[str]:
    from api.modules.metrics import record_ai_call

    try:
        r = await _get_client().chat.completions.create(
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
        await record_ai_call("chat", r.usage.total_tokens if r.usage else 120)
        return json.loads(r.choices[0].message.content).get("tracks", [])[:6]
    except Exception:
        return []


async def llm_judge_track(
    prompt: str, title: str, artists: list[str], genres: list[str]
) -> bool:
    from api.modules.metrics import record_ai_call

    try:
        r = await _get_client().chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You decide if a song fits a host's vibe instruction. "
                        "Use cultural and musical knowledge. Pay attention to era constraints. "
                        'Return JSON {"fits": true|false} only.'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Vibe instruction: {prompt}\n"
                        f"Song: {title} by {', '.join(artists)}\n"
                        f"Genres: {', '.join(genres)}"
                    ),
                },
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=20,
        )
        await record_ai_call("chat", r.usage.total_tokens if r.usage else 30)
        return bool(json.loads(r.choices[0].message.content).get("fits", False))
    except Exception:
        return False
