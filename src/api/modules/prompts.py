from functools import cache
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PROMPTS_DIR = Path.cwd() / "prompts"


@cache
def load(name: str) -> str:
    path = _PROMPTS_DIR / f"{name}.md"
    if not path.exists():
        raise FileNotFoundError(f"Prompt not found: {path}")
    raw = path.read_text(encoding="utf-8")
    return _extract_system_section(raw)


def _extract_system_section(raw: str) -> str:
    marker = "\n## System\n"
    if marker not in raw:
        return raw.strip()
    body = raw.split(marker, 1)[1]
    for line in body.splitlines():
        if line.startswith("## ") and not line.startswith("### "):
            body = body.split(f"\n{line}\n", 1)[0]
            break
    return body.strip()
