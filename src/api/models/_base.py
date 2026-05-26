import random
import string
from datetime import datetime, UTC


def short_code() -> str:
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=6))


def utcnow() -> datetime:
    """Naive UTC datetime — matches TIMESTAMP WITHOUT TIME ZONE columns in PostgreSQL."""
    return datetime.now(UTC).replace(tzinfo=None)
