"""Multi-app commands: "work out 12 times 9 in Calculator, then write the result in TextEdit".

The command is split into one part per app, the parts run in order, and a later part's reference to the earlier
result ("it", "the result", "the answer", "that") is filled in with that result. Only the user's own words are
split; screen text never becomes a command, and a value carried forward is quoted as data.
"""
from __future__ import annotations

import re

_SPLIT = re.compile(r"\s*(?:,\s*(?:and\s+)?then\b|;\s*(?:then\b)?|\.\s+(?:then\s+)?|\s+and\s+then\b|\s+then\b|,\s+and\s+(?=(?:put|paste|write|type|add|save|tell|show|open|search|look)\b))\s*",
                    re.I)
_REF = re.compile(r"\b(the result|the answer|the number|the total|that number|that answer|that|it|this)\b", re.I)


def app_of(clause: str, apps: dict[str, str], intents: list[tuple[str, str]]) -> str | None:
    c = clause.lower()
    for k in sorted(apps, key=len, reverse=True):
        if re.search(rf"\b{re.escape(k)}\b", c):
            return apps[k]
    for pat, b in intents:
        if re.search(pat, c):
            return b
    return None


def split(goal: str, apps: dict[str, str], intents: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """[(clause, app)] when the command spans two or more apps; [] otherwise. Clauses that name no app stay with
    the clause before them ("in Calculator, clear it, then flip the sign" is one part)."""
    clauses = [c.strip(" ,.;") for c in _SPLIT.split(goal) if c and c.strip(" ,.;")]
    if len(clauses) < 2:
        return []
    parts: list[list] = []
    for c in clauses:
        a = app_of(c, apps, intents)
        if parts and (a is None or a == parts[-1][1]):
            parts[-1][0] += ", then " + c
        else:
            parts.append([c, a])
    if len(parts) < 2 or any(a is None for _, a in parts):
        return []
    return [(c, a) for c, a in parts]


def carry(clause: str, value: str) -> str:
    """Put the previous part's result where the clause refers to it; append it if the clause has no reference."""
    v = value.strip().rstrip(".")
    if not v:
        return clause
    q = f'"{v}"'
    if _REF.search(clause):
        return _REF.sub(q, clause, count=1)
    return f"{clause}: {q}"
