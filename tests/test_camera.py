import pytest

np = pytest.importorskip("numpy")      # camera extra; CI runs the core install

from tachyhand.camera.people import Book, Face, parse, who_line


def test_parse_phrases():
    assert parse("This is Sam.") == ("tag", {"name": "Sam", "where": None, "self": False})
    assert parse("okay this is Priya on the left")[1]["where"] == "left"
    assert parse("My name is Garv.")[1] == {"name": "Garv", "where": None, "self": True}
    assert parse("Meet Jordan Lee")[1]["name"] == "Jordan Lee"
    assert parse("This is great.")[0] == "none"          # lowercase words are not names
    assert parse("Who's here?")[0] == "who"
    assert parse("What am I holding?")[0] == "see"


def _unit(v):
    v = np.asarray(v, np.float32)
    return v / np.linalg.norm(v)


def test_book_match_forget_and_persist(tmp_path):
    p = tmp_path / "people.json"
    b = Book(p)
    sam, priya = _unit([1, 0, 0, 0]), _unit([0, 1, 0, 0])
    b.add("Sam", sam); b.add("Priya", priya); b.save()
    b2 = Book(p)
    assert b2.match(_unit([0.95, 0.1, 0, 0]))[0] == "Sam"
    assert b2.match(_unit([0, 0, 1, 0]))[0] is None       # a stranger stays unknown
    assert b2.forget("sam") and b2.match(sam)[0] is None
    assert oct(p.stat().st_mode & 0o777) == "0o600"


def test_who_line():
    f = lambda x, n: Face((x, 0, 10, 10), 1.0, np.zeros(15), name=n)
    assert who_line([]) == "I don't see anyone."
    assert who_line([f(50, "Theo"), f(0, "Maya")]) == "Maya and Theo."
    assert who_line([f(0, "Maya"), f(50, None)]) == "Maya and 1 person I don't know yet."
