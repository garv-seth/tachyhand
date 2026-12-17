"""Who's who on camera, on-device.

Faces: YuNet (detector, ~3 ms/frame) + SFace (128-d identity embedding), both from OpenCV's model zoo
(Apache-2.0 / MIT), run through OpenCV's DNN. Names live in one local file (people.json: name -> embeddings);
nothing is uploaded, and `tachyhand people --forget NAME` removes a person.

"This is Sam" tags the face you mean (the only one, the biggest unknown one, or "on the left/right");
"who's here?" names everyone in view; anything else about the scene goes to the local 9B vision model.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..config import SUPPORT

DIR = SUPPORT / "models" / "faces"
BOOK = SUPPORT / "people.json"
URLS = {
    "yunet.onnx": "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "sface.onnx": "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
MATCH = 0.40        # cosine; SFace's published operating point is 0.363 (LFW). A little stricter: unknown > wrong name.


def download(progress=print) -> None:
    import urllib.request
    DIR.mkdir(parents=True, exist_ok=True)
    for name, url in URLS.items():
        p = DIR / name
        if not p.exists():
            progress(f"downloading {name}…")
            urllib.request.urlretrieve(url, p.with_suffix(".part"))
            p.with_suffix(".part").rename(p)


@dataclass
class Face:
    box: tuple[float, float, float, float]      # x, y, w, h in frame pixels
    score: float
    raw: np.ndarray                              # YuNet row (box + 5 landmarks + score) for alignment
    emb: np.ndarray | None = None
    name: str | None = None
    sim: float = 0.0
    track: int = -1

    @property
    def cx(self) -> float:
        return self.box[0] + self.box[2] / 2

    @property
    def area(self) -> float:
        return self.box[2] * self.box[3]


class Faces:
    def __init__(self, det_score: float = 0.8):
        import cv2
        self.cv2 = cv2
        self.det = cv2.FaceDetectorYN.create(str(DIR / "yunet.onnx"), "", (320, 320), det_score, 0.3, 50)
        self.rec = cv2.FaceRecognizerSF.create(str(DIR / "sface.onnx"), "")
        self._size = None

    def detect(self, frame: np.ndarray) -> list[Face]:
        h, w = frame.shape[:2]
        if self._size != (w, h):
            self.det.setInputSize((w, h)); self._size = (w, h)
        _, rows = self.det.detect(frame)
        if rows is None:
            return []
        return [Face(tuple(float(v) for v in r[:4]), float(r[14]), r) for r in rows]

    def embed(self, frame: np.ndarray, f: Face) -> np.ndarray:
        crop = self.rec.alignCrop(frame, f.raw)
        e = self.rec.feature(crop).reshape(-1).astype(np.float32)
        return e / (np.linalg.norm(e) + 1e-9)


class Book:
    """name -> list of unit embeddings. A person gets a few views over time (front, turned), capped."""

    def __init__(self, path: Path = BOOK):
        self.path = path
        self.people: dict[str, list[np.ndarray]] = {}
        if path.exists():
            raw = json.loads(path.read_text())
            self.people = {n: [np.asarray(v, np.float32) for v in vs] for n, vs in raw.items()}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({n: [v.round(5).tolist() for v in vs] for n, vs in self.people.items()}))
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def add(self, name: str, emb: np.ndarray, cap: int = 12) -> None:
        vs = self.people.setdefault(name, [])
        if all(float(v @ emb) < 0.92 for v in vs):      # only keep views that add something
            vs.append(emb)
            del vs[:-cap]

    def forget(self, name: str) -> bool:
        hit = next((n for n in self.people if n.lower() == name.lower()), None)
        if hit:
            del self.people[hit]; self.save()
        return hit is not None

    def match(self, emb: np.ndarray) -> tuple[str | None, float]:
        best, sim = None, -1.0
        for n, vs in self.people.items():
            s = max(float(v @ emb) for v in vs)
            if s > sim:
                best, sim = n, s
        return (best, sim) if sim >= MATCH else (None, sim)


def _iou(a, b) -> float:
    ax, ay, aw, ah = a; bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx)); iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    return inter / (aw * ah + bw * bh - inter + 1e-9)


@dataclass
class Track:
    id: int
    box: tuple
    name: str | None = None
    sim: float = 0.0
    votes: dict = field(default_factory=dict)
    seen: float = 0.0
    emb: np.ndarray | None = None


class People:
    """Detect every frame, embed + match each track every `every` frames; names stick to tracks between."""

    def __init__(self, book: Book | None = None, every: int = 3):
        self.faces = Faces()
        self.book = book or Book()
        self.tracks: list[Track] = []
        self.every = every
        self.n = 0
        self._next = 0
        self.ms: list[float] = []

    def step(self, frame: np.ndarray, now: float | None = None) -> list[Face]:
        t0 = time.perf_counter()
        now = time.monotonic() if now is None else now
        found = self.faces.detect(frame)
        used = set()
        for f in found:
            best = max(((i, _iou(tr.box, f.box)) for i, tr in enumerate(self.tracks) if i not in used),
                       key=lambda p: p[1], default=(None, 0.0))
            if best[0] is not None and best[1] > 0.3:
                tr = self.tracks[best[0]]; used.add(best[0])
            else:
                tr = Track(self._next, f.box); self._next += 1; self.tracks.append(tr); used.add(len(self.tracks) - 1)
            fresh = tr.emb is None or self.n % self.every == 0
            tr.box, tr.seen = f.box, now
            if fresh:
                tr.emb = self.faces.embed(frame, f)
                name, sim = self.book.match(tr.emb)
                key = name or "?"
                for k_ in tr.votes:                                    # decaying vote: no flicker, still adapts
                    tr.votes[k_] *= 0.5
                tr.votes[key] = tr.votes.get(key, 0) + 1.0
                top = max(tr.votes, key=tr.votes.get)
                tr.name, tr.sim = (None if top == "?" else top), sim
            f.emb, f.name, f.sim, f.track = tr.emb, tr.name, tr.sim, tr.id
        # one name per frame: if two faces claim it, the better match keeps it
        by: dict[str, Face] = {}
        for f in sorted(found, key=lambda f: -f.sim):
            if f.name and f.name in by:
                f.name = None
            elif f.name:
                by[f.name] = f
        self.tracks = [t for t in self.tracks if now - t.seen < 1.0]
        self.n += 1
        self.ms.append((time.perf_counter() - t0) * 1000)
        return found

    def tag(self, name: str, faces: list[Face], where: str | None = None) -> Face | None:
        """Attach `name` to the face the speaker means. Returns that face, or None if there's no one to tag."""
        if not faces:
            return None
        if where == "left":
            f = min(faces, key=lambda x: x.cx)
        elif where == "right":
            f = max(faces, key=lambda x: x.cx)
        else:
            unknown = [x for x in faces if not x.name]
            f = max(unknown or faces, key=lambda x: x.area)
        if f.emb is None:
            return None
        # a re-tag (wrong name earlier) moves the face to the new name
        for n in list(self.book.people):
            if n != name:
                self.book.people[n] = [v for v in self.book.people[n] if float(v @ f.emb) < 0.75] or self.book.people[n]
        self.book.add(name, f.emb)
        self.book.save()
        for tr in self.tracks:
            if tr.id == f.track:
                tr.name, tr.votes = name, {name: 3.0}
        f.name = name
        return f

    def learn(self, faces: list[Face]) -> None:
        """Keep adding fresh views of people we're confident about (turned heads, new light)."""
        for f in faces:
            if f.name and f.emb is not None and f.sim >= 0.55:
                self.book.add(f.name, f.emb)


# --- what the user says -------------------------------------------------------------------------

_NAME = r"([A-Z][a-zA-Z'\-]+(?:\s[A-Z][a-zA-Z'\-]+)?)"
TAG = re.compile(r"\b(?i:this is|that's|that is|meet|say hi to|say hello to|here's|this here is|his name is|her name is|their name is|my name is|i'm|i am)\s+" + _NAME)
WHERE = re.compile(r"\bon the (left|right)\b", re.I)
WHO = re.compile(r"\b(who'?s (?:here|this|that|there|in the room|with me)|who is (?:this|that|here)|who do you see|do you know (?:them|who)|who am i)\b", re.I)
SEE = re.compile(r"\b(what (?:do you see|am i holding|is this|is that|'s this|'s that)|what's in my hand|describe|look at)\b", re.I)
NOT_NAMES = {"I", "It", "That", "This", "The", "A", "An", "My", "Our", "Okay", "So", "And", "Me", "Done"}


def parse(text: str) -> tuple[str, dict]:
    m = TAG.search(text)
    if m:
        name = m.group(1).split()[0] if m.group(1).split()[-1] in NOT_NAMES else m.group(1)
        name = " ".join(w for w in name.split() if w not in NOT_NAMES)
        if name:
            w = WHERE.search(text)
            mine = bool(re.search(r"\b(my name is|i'm|i am)\b", text, re.I))
            return "tag", {"name": name, "where": (w.group(1).lower() if w else None), "self": mine}
    if WHO.search(text):
        return "who", {}
    if SEE.search(text) or text.strip().endswith("?"):
        return "see", {"question": text.strip()}
    return "none", {}


def who_line(faces: list[Face]) -> str:
    names = [f.name for f in sorted(faces, key=lambda f: f.cx) if f.name]
    unknown = sum(1 for f in faces if not f.name)
    if not faces:
        return "I don't see anyone."
    parts = []
    if names:
        parts.append(names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])
    if unknown:
        parts.append(f"{'and ' if names else ''}{unknown} {'person' if unknown == 1 else 'people'} I don't know yet")
    s = " ".join(parts)
    return s[0].upper() + s[1:] + ("." if len(faces) > 1 or not names else ".")
