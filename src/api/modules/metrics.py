from api.modules.data import AsyncSessionLocal

PRICE_PER_1K_TOKENS = {
    "chat": 0.00015,
    "embedding": 0.00002,
}


async def record_ai_call(kind: str, tokens: int) -> None:
    from api.models import Setting

    try:
        async with AsyncSessionLocal() as db:
            await Setting.increment(f"ai_calls_{kind}", db, 1)
            await Setting.increment(f"ai_tokens_{kind}", db, tokens)
    except Exception:
        pass


async def estimated_cost_usd(db) -> dict:
    from api.models import Setting

    out = {"total": 0.0, "by_kind": {}}
    for kind, price in PRICE_PER_1K_TOKENS.items():
        tokens = await Setting.get_int(f"ai_tokens_{kind}", db, 0)
        calls = await Setting.get_int(f"ai_calls_{kind}", db, 0)
        cost = tokens / 1000 * price
        out["by_kind"][kind] = {
            "calls": calls,
            "tokens": tokens,
            "cost_usd": round(cost, 4),
        }
        out["total"] += cost
    out["total"] = round(out["total"], 4)
    return out
