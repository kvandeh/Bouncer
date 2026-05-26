import json
import math
import os

from openai import AsyncOpenAI

_client: AsyncOpenAI | None = None


def _get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])
    return _client


async def embed(text: str) -> list[float]:
    from api.modules.metrics import record_ai_call

    r = await _get_client().embeddings.create(
        model="text-embedding-3-small",
        input=text,
    )
    await record_ai_call(
        "embedding", r.usage.total_tokens if r.usage else len(text) // 4
    )
    return r.data[0].embedding


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    mag_a = math.sqrt(sum(x**2 for x in a))
    mag_b = math.sqrt(sum(x**2 for x in b))
    if mag_a == 0 or mag_b == 0:
        return 0.0
    return dot / (mag_a * mag_b)


def serialize(embedding: list[float]) -> str:
    return json.dumps(embedding)


def deserialize(embedding_json: str) -> list[float]:
    if not embedding_json:
        return []
    return json.loads(embedding_json)


def centroid(vectors: list[list[float]]) -> list[float]:
    n = len(vectors)
    return [sum(v[i] for v in vectors) / n for i in range(len(vectors[0]))]
