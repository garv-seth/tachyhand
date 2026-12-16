"""First sense of a word from macOS's on-device dictionary (DictionaryServices), for the spoken answer."""
from __future__ import annotations

import ctypes
import ctypes.util
import re
from functools import lru_cache

_UTF8 = 0x08000100
_POS = r"(?:noun|verb|adjective|adverb|pronoun|preposition|conjunction|exclamation|determiner|abbreviation)"


@lru_cache(maxsize=1)
def _libs():
    cs = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreServices"))
    cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cs.DCSCopyTextDefinition.restype = ctypes.c_void_p
    cs.DCSCopyTextDefinition.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long, ctypes.c_long]
    return cs, cf


def raw_definition(word: str) -> str | None:
    try:
        cs, cf = _libs()
    except OSError:
        return None
    s = cf.CFStringCreateWithCString(None, word.encode(), _UTF8)
    r = cs.DCSCopyTextDefinition(None, s, 0, len(word))
    cf.CFRelease(s)
    if not r:
        return None
    buf = ctypes.create_string_buffer(1 << 17)
    ok = cf.CFStringGetCString(r, buf, len(buf), _UTF8)
    cf.CFRelease(r)
    return buf.value.decode() if ok else None


def first_sense(word: str) -> str | None:
    """'serendipity' -> 'the occurrence and development of events by chance in a happy or beneficial way'."""
    text = raw_definition(word)
    if not text:
        return None
    m = re.search(rf"\b{_POS}\b\s+(.*)", text, re.S)
    if not m:
        return None
    rest = m.group(1)
    while True:                       # inflections "(runs) (, running | …|)", labels "[no object]", sense "1"
        nxt = re.sub(r"^\s*(?:\([^()]*\)|\[[^\]]*\]|\d+\s|informal\s|formal\s|archaic\s)", "", rest)
        if nxt == rest:
            break
        rest = nxt
    m = re.match(r"\s*(.+?)(?::|\.\s|\s•|\s\d+\s|$)", rest, re.S)
    return m.group(1).strip() if m else None
