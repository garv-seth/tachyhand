from pathlib import Path

from tachyhand.phone.android import parse

XML = (Path(__file__).parent / "fixtures" / "android_settings.xml").read_text()


def screen():
    return parse(XML, "com.android.settings", (1080, 2340))


def test_rows_are_named_after_their_text():
    names = [c.name for c in screen().controls]
    assert "Connections Wi-Fi • Bluetooth • SIM manager" in names
    assert "Display Brightness • Eye comfort shield • Navigation bar" in names


def test_fields_icons_switches_and_offscreen():
    s = screen()
    field = next(c for c in s.controls if c.kind == "field")
    assert field.name == "Search settings" and field.value == ""
    sw = next(c for c in s.controls if c.name == "Dark mode")
    assert sw.checked is False and sw.option()[2] == "Dark mode (off)"
    assert any(c.name == "back" for c in s.controls)          # unnamed icon -> resource id
    assert not any(c.name == "Hidden" for c in s.controls)    # below the screen
    assert any(c.kind == "scroll" for c in s.controls)


def test_screen_text_excludes_control_text_and_find():
    s = screen()
    assert "Settings" in s.texts and "Connections" not in s.texts
    assert s.find("Display").name.startswith("Display")
    assert s.find("dark mode").name == "Dark mode"
    assert s.find("nonexistent") is None
    assert parse(XML, "x", (1080, 2340)).digest == s.digest
