"""Verification is separate from execution: a receipt is not success."""
from __future__ import annotations

import re

from ..types import Observation, VerificationResult

_STRIP = re.compile(r"[,\s  ‎‏]")


def normalize_number(s: str | None) -> str | None:
    if s is None:
        return None
    s = _STRIP.sub("", s).replace("−", "-")
    try:
        v = float(s)
    except ValueError:
        return None
    return str(int(v)) if v.is_integer() else repr(v)


def verify_display(obs: Observation, expected: str) -> VerificationResult:
    """True if any static text in the tree shows the expected number."""
    seen = []
    for n in obs.nodes:
        if n.role == "AXStaticText" and n.value is not None:
            seen.append(n.value)
            if normalize_number(n.value) == expected:
                return VerificationResult(True, expected, n.value, f"node {n.id}")
    return VerificationResult(False, expected, seen[-1] if seen else None, f"static texts: {seen[:5]}")
