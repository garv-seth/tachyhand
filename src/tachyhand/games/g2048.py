"""2048 in a browser tab: read the board from the accessibility tree, decide, press arrow keys to the page's process.

No screenshots. Each tile is a web element whose text is its value and whose frame is its cell. Mid-animation
frames put tiles between cells, so a read only counts once every tile sits on a cell and the board equals the
predicted slide plus exactly one new 2 or 4 (the game's rule). That lets the next move go out as soon as the
page has settled, not after a fixed delay.

Brains:
  solver  expectimax over a 64-bit board with row tables (deterministic, a few ms a move)
  model   the local 4B picks U/D/L/R in one grammar-constrained token (slower, weaker; there to compare)
"""
from __future__ import annotations

import asyncio
import math
import statistics as st
import time
from dataclasses import dataclass, field

DIRS = ("up", "down", "left", "right")

# ---------- rules on a 64-bit board: 16 cells x 4 bits (log2 of the tile, 0 = empty), row-major ----------

_ROW_LEFT = [0] * 65536
_ROW_RIGHT = [0] * 65536
_ROW_SCORE = [0] * 65536       # points earned by sliding this row left
_ROW_HEUR = [0.0] * 65536
_COL_UP = [0] * 65536
_COL_DOWN = [0] * 65536


def _build_tables() -> None:
    for row in range(65536):
        line = [(row >> (4 * i)) & 0xF for i in range(4)]
        # heuristic (after nneonneo's 2048-ai): empties, merges, monotonicity, sum
        empty = line.count(0)
        merges = prev = counter = 0
        for v in line:
            if v:
                if prev == v:
                    counter += 1
                elif counter > 0:
                    merges += 1 + counter
                    counter = 0
                prev = v
        if counter > 0:
            merges += 1 + counter
        mono_l = mono_r = 0.0
        for i in range(1, 4):
            a, b = line[i - 1] ** 4, line[i] ** 4
            if line[i - 1] > line[i]:
                mono_l += a - b
            else:
                mono_r += b - a
        _ROW_HEUR[row] = 200000 + 270.0 * empty + 700.0 * merges - 47.0 * min(mono_l, mono_r) \
            - 11.0 * sum(v ** 3.5 for v in line)
        # slide left
        tiles = [v for v in line if v]
        out, score, i = [], 0, 0
        while i < len(tiles):
            if i + 1 < len(tiles) and tiles[i] == tiles[i + 1] and tiles[i] < 15:
                out.append(tiles[i] + 1)
                score += 1 << (tiles[i] + 1)
                i += 2
            else:
                out.append(tiles[i])
                i += 1
        out += [0] * (4 - len(out))
        res = sum(v << (4 * k) for k, v in enumerate(out))
        _ROW_LEFT[row] = res
        _ROW_SCORE[row] = score
    for row in range(65536):
        _ROW_RIGHT[row] = _reverse(_ROW_LEFT[_reverse(row)])
        _COL_UP[row] = _spread(_ROW_LEFT[row])
        _COL_DOWN[row] = _spread(_ROW_RIGHT[row])


def _reverse(row: int) -> int:
    return ((row & 0xF) << 12) | (((row >> 4) & 0xF) << 8) | (((row >> 8) & 0xF) << 4) | ((row >> 12) & 0xF)


def transpose(b: int) -> int:
    out = 0
    for r in range(4):
        for c in range(4):
            out |= ((b >> (4 * (4 * r + c))) & 0xF) << (4 * (4 * c + r))
    return out


def _rows(b: int):
    return [(b >> (16 * r)) & 0xFFFF for r in range(4)]


def _col(b: int, c: int) -> int:
    s = 4 * c
    return ((b >> s) & 0xF) | (((b >> (s + 16)) & 0xF) << 4) | (((b >> (s + 32)) & 0xF) << 8) | (((b >> (s + 48)) & 0xF) << 12)


def _spread(row: int) -> int:
    """A 16-bit line placed down column 0."""
    return (row & 0xF) | (((row >> 4) & 0xF) << 16) | (((row >> 8) & 0xF) << 32) | (((row >> 12) & 0xF) << 48)


def move(b: int, d: str) -> tuple[int, int]:
    """(new board, points). d in up/down/left/right."""
    if d == "left" or d == "right":
        tab = _ROW_LEFT if d == "left" else _ROW_RIGHT
        nb = pts = 0
        for i in range(4):
            r = (b >> (16 * i)) & 0xFFFF
            nb |= tab[r] << (16 * i)
            pts += _ROW_SCORE[r if d == "left" else _reverse(r)]
        return nb, pts
    tab = _COL_UP if d == "up" else _COL_DOWN
    nb = pts = 0
    for c in range(4):
        col = _col(b, c)
        nb |= tab[col] << (4 * c)
        pts += _ROW_SCORE[col if d == "up" else _reverse(col)]
    return nb, pts


def heur(b: int) -> float:
    h = _ROW_HEUR
    return (h[b & 0xFFFF] + h[(b >> 16) & 0xFFFF] + h[(b >> 32) & 0xFFFF] + h[(b >> 48) & 0xFFFF]
            + h[_col(b, 0)] + h[_col(b, 1)] + h[_col(b, 2)] + h[_col(b, 3)])


def empties(b: int) -> list[int]:
    return [i for i in range(16) if not (b >> (4 * i)) & 0xF]


def from_grid(grid: list[list[int]]) -> int:
    b = 0
    for r in range(4):
        for c in range(4):
            v = grid[r][c]
            b |= (int(math.log2(v)) if v else 0) << (4 * (4 * r + c))
    return b


def to_grid(b: int) -> list[list[int]]:
    return [[(1 << ((b >> (4 * (4 * r + c))) & 0xF)) if (b >> (4 * (4 * r + c))) & 0xF else 0 for c in range(4)]
            for r in range(4)]


def max_tile(b: int) -> int:
    return 1 << max((b >> (4 * i)) & 0xF for i in range(16))


class Solver:
    """Expectimax with a probability cutoff and a transposition cache (per decision)."""

    def __init__(self, depth: int | None = None):
        self.depth = depth

    def choose(self, b: int) -> str | None:
        n_empty = len(empties(b))
        depth = self.depth or (3 if n_empty <= 3 else 2)
        self._cache: dict = {}
        best, best_v = None, -1.0
        for d in DIRS:
            nb, _ = move(b, d)
            if nb == b:
                continue
            v = self._chance(nb, depth, 1.0)
            if v > best_v:
                best, best_v = d, v
        return best

    def _chance(self, b: int, depth: int, p: float) -> float:
        if depth == 0 or p < 0.0001:
            return heur(b)
        key = (b, depth)
        if key in self._cache:
            return self._cache[key]
        cells = empties(b)
        if not cells:
            return heur(b)
        pc = p / len(cells)
        total = 0.0
        for i in cells:
            total += 0.9 * self._max(b | (1 << (4 * i)), depth - 1, pc * 0.9)
            total += 0.1 * self._max(b | (2 << (4 * i)), depth - 1, pc * 0.1)
        v = total / len(cells)
        self._cache[key] = v
        return v

    def _max(self, b: int, depth: int, p: float) -> float:
        best = 0.0
        for d in DIRS:
            nb, _ = move(b, d)
            if nb != b:
                best = max(best, self._chance(nb, depth, p))
        return best


_build_tables()


# ---------- reading the page ----------

def front_window(nodes) -> list:
    """Only the front window's subtree (AXWindows lists front to back); other windows may hold another game."""
    win = next((n for n in nodes if n.role == "AXWindow"), None)
    if win is None:
        return list(nodes)
    by_id = {n.id: n for n in nodes}
    keep, memo = [], {win.id: True}
    for n in nodes:
        chain, cur, ok = [], n, False
        while cur is not None:
            if cur.id in memo:
                ok = memo[cur.id]
                break
            chain.append(cur.id)
            cur = by_id.get(cur.parent) if cur.parent else None
        for i in chain:
            memo[i] = ok
        if ok:
            keep.append(n)
    return keep


@dataclass
class Geometry:
    left: float
    top: float
    stride: float
    tile: float

    def cell(self, cx: float, cy: float, tol: float = 6.0) -> tuple[int, int] | None:
        """(row, col) when the centre sits on a cell centre within tol points; None mid-animation."""
        half = self.tile / 2
        c = (cx - self.left - (self.stride - self.tile) - half) / self.stride
        r = (cy - self.top - (self.stride - self.tile) - half) / self.stride
        rc, cc = round(r), round(c)
        if not (0 <= rc < 4 and 0 <= cc < 4):
            return None
        if abs(r - rc) * self.stride > tol or abs(c - cc) * self.stride > tol:
            return None
        return rc, cc


def _num(s: str | None) -> int | None:
    s = (s or "").strip()
    return int(s) if s.isdigit() and s != "0" and (int(s) & (int(s) - 1)) == 0 and int(s) >= 2 else None


def calibrate(nodes) -> Geometry | None:
    """Board origin from the unmodified original page: tiles are ~106x106 groups 15 apart (CSS units), the board
    is left-aligned with the page heading and sits below the New Game button."""
    groups = [n for n in nodes if n.role == "AXGroup" and n.frame and 80 <= n.frame[2] <= 140
              and abs(n.frame[2] - n.frame[3]) <= 3]
    heading = next((n for n in nodes if n.role == "AXHeading" and n.frame), None)
    new_game = next((n for n in nodes if n.role == "AXStaticText" and (n.value or n.label or "").strip() == "New Game"
                     and n.frame), None)
    if not groups or not heading or not new_game:
        return None
    # the game column is 500 CSS px wide (4 tiles of 106.25 + 5 gaps of 15); measure it, scale from it
    cols = [n.frame[2] for n in nodes if n.frame and abs(n.frame[0] - heading.frame[0]) <= 2 and 400 <= n.frame[2] <= 800]
    width = st.median(cols) if cols else st.median(g.frame[2] for g in groups) * 500 / 106.25
    k = width / 500
    tile, gap = 106.25 * k, 15 * k
    stride = tile + gap
    g = groups[0]
    lefts = [g.frame[0] - gap - k * stride for k in range(4)]
    tops = [g.frame[1] - gap - k * stride for k in range(4)]
    left = min((x for x in lefts if x >= heading.frame[0] - 8), default=None)
    floor = new_game.frame[1] + new_game.frame[3]
    top = min((y for y in tops if y >= floor), default=None)
    if left is None or top is None:
        return None
    return Geometry(left, top, stride, tile)


def read_board(nodes, geo: Geometry) -> int | None:
    """Board when every tile sits on a cell; None while tiles are moving. Merges leave the two sources under the
    merged tile for one frame, so a cell keeps its largest value."""
    grid = [[0] * 4 for _ in range(4)]
    for n in nodes:
        if n.role != "AXStaticText" or not n.frame:
            continue
        v = _num(n.value or n.label)
        if v is None:
            continue
        x, y, w, h = n.frame
        if w > geo.tile or h > geo.tile:
            continue
        cy = y + h / 2
        if not (geo.top <= cy <= geo.top + 4 * geo.stride + geo.stride * 0.15):
            continue
        rc = geo.cell(x + w / 2, cy)
        if rc is None:
            return None
        r, c = rc
        grid[r][c] = max(grid[r][c], v)
    return from_grid(grid)


def is_successor(after: int, before_moved: int) -> bool:
    """after == before_moved plus exactly one new 2 or 4 in an empty cell."""
    diff = []
    for i in range(16):
        a, m = (after >> (4 * i)) & 0xF, (before_moved >> (4 * i)) & 0xF
        if a != m:
            if m != 0 or a not in (1, 2):
                return False
            diff.append(i)
    return len(diff) == 1


# ---------- playing ----------

@dataclass
class GameReport:
    moves: int = 0
    seconds: float = 0.0
    score: int = 0
    max_tile: int = 0
    over: bool = False
    won: bool = False
    decide_ms: list[float] = field(default_factory=list)
    settle_ms: list[float] = field(default_factory=list)       # key sent -> page settled on the new board
    resyncs: int = 0

    def summary(self) -> dict:
        def p(xs, q):
            return round(sorted(xs)[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None
        return {"moves": self.moves, "seconds": round(self.seconds, 1),
                "moves_per_s": round(self.moves / self.seconds, 2) if self.seconds else None,
                "score": self.score, "max_tile": self.max_tile, "game_over": self.over, "won": self.won,
                "decide_ms_p50": p(self.decide_ms, 0.5), "decide_ms_p95": p(self.decide_ms, 0.95),
                "settle_ms_p50": p(self.settle_ms, 0.5), "settle_ms_p95": p(self.settle_ms, 0.95),
                "resyncs": self.resyncs}


class ModelBrain:
    """The 4B picks a direction in one token. Weaker than the solver; it's here to measure model-in-the-loop speed."""

    def __init__(self, url: str, model: str):
        from ..models.decide import Decider
        self.dec = Decider(url, model, "llama")

    def choose(self, b: int) -> str | None:
        legal = [d for d in DIRS if move(b, d)[0] != b]
        if not legal:
            return None
        rows = "\n".join(" ".join(f"{v or '.':>4}" for v in r) for r in to_grid(b))
        labels = [d[0].upper() for d in legal]
        msgs = [{"role": "system", "content": "You play 2048. Keep the biggest tile in a corner, keep rows ordered, "
                                              "merge when you can. Answer with one letter."},
                {"role": "user", "content": f"Board:\n{rows}\nMoves: " + ", ".join(f"{l}={d}" for l, d in zip(labels, legal))
                 + "\nAnswer:"}]
        try:
            dec = self.dec.decide(msgs, labels)
            return legal[labels.index(dec.label)] if dec.label in labels else legal[0]
        except Exception:
            return legal[0]


class Game:
    """One 2048 tab in a browser the host may operate."""

    def __init__(self, d, bundle_id: str = "com.apple.Safari"):
        self.d, self.bundle = d, bundle_id
        self.geo: Geometry | None = None
        self.board: int | None = None

    async def _nodes(self):
        o = await self.d.observe(self.bundle, max_nodes=900, max_age_ms=0)
        return front_window(o.nodes)

    async def sync(self, timeout_s: float = 2.0) -> int:
        end = time.perf_counter() + timeout_s
        while time.perf_counter() < end:
            nodes = await self._nodes()
            self.geo = self.geo or calibrate(nodes)
            if self.geo and (b := read_board(nodes, self.geo)) is not None and b:
                self.board = b
                return b
            await asyncio.sleep(0.02)
        raise RuntimeError("could not read a 2048 board in the front Safari tab")

    async def press(self, d: str, rep: GameReport | None = None, timeout_s: float = 0.6) -> bool:
        """Send one move and wait until the page shows its result. False when the move changes nothing."""
        before = self.board if self.board is not None else await self.sync()
        moved, _ = move(before, d)
        if moved == before:
            return False
        t0 = time.perf_counter()
        await self.d.call("key", bundle_id=self.bundle, key=d, command=False)
        end = t0 + timeout_s
        while time.perf_counter() < end:
            nodes = await self._nodes()
            b = read_board(nodes, self.geo)
            if b is not None and is_successor(b, moved):
                self.board = b
                if rep:
                    rep.settle_ms.append((time.perf_counter() - t0) * 1000)
                return True
            await asyncio.sleep(0.004)
        if rep:
            rep.resyncs += 1
        await self.sync()
        return self.board != before

    async def new_game(self) -> int:
        """Press the page's New Game button (an AX press on the link, no pointer)."""
        from ..types import Op
        o = await self.d.observe(self.bundle, max_nodes=900, max_age_ms=0)
        nodes = front_window(o.nodes)
        label = next((m for m in nodes if m.role == "AXStaticText" and (m.value or "").strip() == "New Game"
                      and m.frame), None)
        link = label and next((n for n in nodes if n.role == "AXLink" and n.frame
                               and n.frame[0] <= label.frame[0] <= n.frame[0] + n.frame[2]
                               and n.frame[1] <= label.frame[1] <= n.frame[1] + n.frame[3]), None)
        if not link:
            raise RuntimeError("no New Game button on the page")
        await self.d.act(self.bundle, o.generation, link.id, Op.PRESS)
        self.board = None
        await asyncio.sleep(0.25)
        return await self.sync()

    async def score(self) -> int:
        nodes = await self._nodes()
        lab = next((i for i, n in enumerate(nodes) if (n.value or "").strip() == "Score"), None)
        nums = [n for n in nodes if n.role == "AXStaticText" and (n.value or "").strip().isdigit() and n.frame
                and self.geo and n.frame[1] < self.geo.top]
        if lab is not None and nums:
            sx = nodes[lab].frame[0] if nodes[lab].frame else 0
            best = min(nums, key=lambda n: abs(n.frame[0] - sx))
            return int(best.value)
        return 0

    async def play(self, brain, max_moves: int = 100000, max_seconds: float = 600, rate: float | None = None,
                   stop: asyncio.Event | None = None, target: int = 2048) -> GameReport:
        """Plays until the target tile (the page stops taking moves at 2048 until 'Keep going'), no legal move,
        a limit, or `stop`."""
        rep = GameReport()
        await self.sync()
        t_start = time.perf_counter()
        stuck = 0
        while rep.moves < max_moves and time.perf_counter() - t_start < max_seconds:
            if stop and stop.is_set():
                break
            if max_tile(self.board) >= target:
                rep.won = True
                break
            t0 = time.perf_counter()
            d = await asyncio.to_thread(brain.choose, self.board)
            rep.decide_ms.append((time.perf_counter() - t0) * 1000)
            if d is None:
                rep.over = True
                break
            if not await self.press(d, rep):
                stuck += 1
                if stuck >= 3:          # the page isn't taking moves (overlay, lost focus, navigated away)
                    break
                continue
            stuck = 0
            rep.moves += 1
            if rate:
                wait = 1 / rate - (time.perf_counter() - t0)
                if wait > 0:
                    await asyncio.sleep(wait)
        rep.seconds = time.perf_counter() - t_start
        rep.max_tile = max_tile(self.board or 0)
        rep.score = await self.score()
        return rep
