import json
import random

from tachyhand.canvas.diagram import Graph, layout, to_excalidraw
from tachyhand.games.g2048 import (Geometry, Solver, empties, from_grid, is_successor, max_tile, move, read_board,
                                   to_grid)
from tachyhand.games.voice2048 import _tokens
from tachyhand.types import UINode


def test_2048_rules():
    g = [[2, 2, 4, 0], [0, 0, 0, 0], [2, 0, 0, 2], [4, 4, 4, 4]]
    b = from_grid(g)
    assert to_grid(move(b, "left")[0]) == [[4, 4, 0, 0], [0, 0, 0, 0], [4, 0, 0, 0], [8, 8, 0, 0]]
    assert to_grid(move(b, "right")[0]) == [[0, 0, 4, 4], [0, 0, 0, 0], [0, 0, 0, 4], [0, 0, 8, 8]]
    assert to_grid(move(b, "up")[0]) == [[4, 2, 8, 2], [4, 4, 0, 4], [0, 0, 0, 0], [0, 0, 0, 0]]
    assert to_grid(move(b, "down")[0]) == [[0, 0, 0, 0], [0, 0, 0, 0], [4, 2, 0, 2], [4, 4, 8, 4]]
    assert move(b, "left")[1] == 4 + 4 + 8 + 8


def test_successor_needs_exactly_one_new_tile():
    moved = from_grid([[4, 0, 0, 0], [0] * 4, [0] * 4, [0] * 4])
    assert is_successor(from_grid([[4, 0, 2, 0], [0] * 4, [0] * 4, [0] * 4]), moved)
    assert not is_successor(moved, moved)
    assert not is_successor(from_grid([[4, 2, 2, 0], [0] * 4, [0] * 4, [0] * 4]), moved)
    assert not is_successor(from_grid([[8, 0, 0, 0], [0] * 4, [0] * 4, [0] * 4]), moved)


def test_solver_reaches_512_quickly():
    rng = random.Random(3)
    b = from_grid([[2, 0, 0, 0], [0] * 4, [0, 0, 2, 0], [0] * 4])
    s = Solver(depth=1)
    for _ in range(400):
        d = s.choose(b)
        if d is None:
            break
        b = move(b, d)[0]
        i = rng.choice(empties(b))
        b |= (1 if rng.random() < 0.9 else 2) << (4 * i)
    assert max_tile(b) >= 512


def _text(v, x, y, w=30, h=50):
    return UINode(id=f"t{x}{y}", role="AXStaticText", title=None, label=None, value=str(v), frame=(x, y, w, h))


def test_read_board_waits_for_tiles_to_land():
    geo = Geometry(left=0, top=0, stride=121.25, tile=106.25)
    c = lambda i: 15 + 106.25 / 2 + i * 121.25          # cell centre
    on_grid = [_text(2, c(0) - 15, c(0) - 25), _text(4, c(3) - 15, c(1) - 25)]
    b = read_board(on_grid, geo)
    assert to_grid(b)[0][0] == 2 and to_grid(b)[1][3] == 4
    sliding = on_grid + [_text(8, c(1) + 40 - 15, c(2) - 25)]
    assert read_board(sliding, geo) is None


def test_voice_tokens_in_order_once():
    assert _tokens("Up. Left left. Done. Okay, play by yourself. Faster. Stop") == \
        ["up", "left", "left", "done", "auto", "faster", "stop"]
    assert _tokens("let's play 2048") == []


def test_diagram_graph_and_clipboard():
    g = Graph.parse({"nodes": ["Phone App", "API", "api", "DB"],
                     "edges": [{"from": "Phone App", "to": "API", "label": "https"}, {"from": "API", "to": "Nope", "label": ""},
                               {"from": "api", "to": "DB", "label": "writes"}, {"from": "DB", "to": "Phone App", "label": "push"}]})
    assert g.nodes == ["Phone App", "API", "DB"]
    assert [e[:2] for e in g.edges] == [("Phone App", "API"), ("API", "DB"), ("DB", "Phone App")]
    pos = layout(g)
    assert pos["Phone App"][0] < pos["API"][0] < pos["DB"][0]          # back edge doesn't break the ranks
    clip = json.loads(to_excalidraw(g))
    assert clip["type"] == "excalidraw/clipboard"
    kinds = [e["type"] for e in clip["elements"]]
    assert kinds.count("rectangle") == 3 and kinds.count("arrow") == 3
    ids = {e["id"] for e in clip["elements"]}
    for e in clip["elements"]:
        if e["type"] == "arrow":
            assert e["startBinding"]["elementId"] in ids and e["endBinding"]["elementId"] in ids
