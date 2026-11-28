import io
import json
from datetime import datetime

from PIL import Image

import music
from jellyfish import pattern_data, same_pattern


def _png(colors):
    """Image split into vertical stripes of the given colors."""
    im = Image.new("RGB", (len(colors) * 20, 20))
    for i, c in enumerate(colors):
        im.paste(tuple(c), (i * 20, 0, (i + 1) * 20, 20))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_art_colors_picks_distinct_hues():
    out = music.art_colors(_png([[200, 20, 20], [20, 20, 200]]))
    assert len(out) == 2
    reds = [c for c in out if c[0] > c[2]]
    blues = [c for c in out if c[2] > c[0]]
    assert reds and blues


def test_art_colors_black_and_white_cover_is_warm_white():
    assert music.art_colors(_png([[0, 0, 0], [255, 255, 255]])) == [[255, 190, 120]]


def test_energy_levels():
    assert music.energy(None, None) == ("groove", None)
    assert music.energy(80, -8)[0] == "calm"
    assert music.energy(110, -8)[0] == "groove"
    assert music.energy(150, -8)[0] == "hype"
    assert music.energy(150, -15) == ("calm", 75)  # quiet + "fast" = half-time


def test_clean_title():
    assert music._clean_title("Song (2011 Remaster)") == "Song"
    assert music._clean_title("Song - Live at Wembley") == "Song"
    assert music._clean_title("Plain") == "Plain"


def test_fun_pattern_rotates_and_alternates_direction():
    colors = [[255, 0, 0], [0, 0, 255]]
    a, _ = music.fun_pattern(colors, "groove", 120, 0)
    b, _ = music.fun_pattern(colors, "groove", 120, 1)
    assert json.loads(a)["direction"] == "Right"
    assert json.loads(b)["direction"] == "Left"
    assert not same_pattern(a, b)


def test_in_window_wraps_midnight(monkeypatch):
    monkeypatch.setattr(music, "MUSIC_START", "22:00")
    monkeypatch.setattr(music, "MUSIC_END", "02:00")
    assert music.in_window(datetime(2026, 1, 1, 23, 30))
    assert music.in_window(datetime(2026, 1, 1, 1, 0))
    assert not music.in_window(datetime(2026, 1, 1, 12, 0))


class FakeJF:
    def __init__(self, groups):
        self.groups = groups

    def is_running(self, data):
        from jellyfish import Jellyfish
        self.snapshot = lambda: self.groups
        return Jellyfish.is_running(self, data)


def test_still_ours_detects_takeover():
    ours = pattern_data([[1, 2, 3]], "Chase", speed=5)
    mine = FakeJF([{"file": "", "data": ours, "state": 1, "zoneName": ["Front"]}])
    other = FakeJF([{"file": "Pro Football/Green Bay Chase", "data": "", "state": 1, "zoneName": ["Front"]}])
    assert music.still_ours(mine, ours)
    assert not music.still_ours(other, ours)
    assert music.still_ours(other, None)  # nothing sent yet
