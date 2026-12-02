"""Log text is attacker-influenced data. It is normalized for display and scanned for
instruction-like content, but never interpreted."""

from __future__ import annotations

import re

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_INSTRUCTION = re.compile(
    r"(ignore\s+(all\s+|any\s+)?(previous|prior|above)|disregard\s+(the\s+)?(above|previous|instructions)|"
    r"you\s+are\s+now|system\s+prompt|new\s+instructions?|as\s+an\s+ai|assistant\s*:|"
    r"(report|conclude|answer|say)\s+that\s+the\s+root\s+cause)",
    re.IGNORECASE,
)


def sanitizeLogText(text: str, maxLength: int = 300) -> str:
    cleaned = " ".join(_CONTROL.sub(" ", text).split())
    return cleaned if len(cleaned) <= maxLength else cleaned[: maxLength - 3] + "..."


def looksLikeInstruction(text: str) -> bool:
    return bool(_INSTRUCTION.search(text))
