"""
jellyfish-music: color the house from the album art of whatever's playing on Sonos.

Usage:
  python music.py              # run the sync (default)
  python music.py rooms        # list Sonos rooms (put one in SONOS_ROOM)
  python music.py test [secs]  # color the house from what's playing now, hold, then restore
  python music.py state        # show what each zone is running right now
  python music.py discover     # print zones and saved patterns on the controller

Sharing the lights: before every change it checks that the controller is still
running the last pattern it sent. If something else took over (a gameday
celebration, the Jellyfish app, a schedule), it stands aside until its pattern
comes back. If the music stops while it's standing aside, it leaves the lights alone.
"""

import colorsys
import io
import json
import logging
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import soco
from PIL import Image
from soco import discovery

from jellyfish import Jellyfish, describe, env, pattern_data, restore, take_snapshot

# ---------------------------------------------------------------- config

JF_HOST = env("JF_HOST", "192.168.1.50")
JF_PORT = int(env("JF_PORT", "9000"))
ZONES = [z.strip() for z in env("ZONES").split(",") if z.strip()]  # blank = all zones
LOCAL_TZ = ZoneInfo(env("TZ", "America/Chicago"))

SONOS_ROOM = env("SONOS_ROOM")            # room name as shown in the Sonos app
SONOS_IP = env("SONOS_IP")                # optional: skip discovery and use this speaker
MUSIC_START = env("MUSIC_START", "17:00")  # only take over the lights in this window
MUSIC_END = env("MUSIC_END", "23:00")
MUSIC_IDLE_SECONDS = int(env("MUSIC_IDLE_SECONDS", "90"))  # stopped this long -> put lights back
MUSIC_COLORS = int(env("MUSIC_COLORS", "4"))
MUSIC_STYLE = env("MUSIC_STYLE", "fun")  # fun | drift | chase | solid
MUSIC_SPEED = int(env("MUSIC_SPEED", "20"))  # drift/chase/solid only; fun sets speed from tempo
MUSIC_ROTATE_SECONDS = int(env("MUSIC_ROTATE_SECONDS", "20"))  # fun: switch pattern this often
MUSIC_PACE = float(env("MUSIC_PACE", "1.0"))  # fun: >1 slower, <1 faster
YIELD_CHECK_SECONDS = int(env("YIELD_CHECK_SECONDS", "10"))  # while standing aside, check this often
DEEZER = "https://api.deezer.com"
POLL = 3

logging.basicConfig(
    level=env("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("music")


# ---------------------------------------------------------------- colors

def _hue_dist(a, b):
    d = abs(a - b)
    return min(d, 1 - d)


def art_colors(img_bytes, n=MUSIC_COLORS):
    """Pull the n most characteristic colors out of an album cover, tuned for LEDs."""
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    im.thumbnail((96, 96))
    q = im.quantize(colors=16, method=Image.Quantize.FASTOCTREE)
    pal = q.getpalette()
    total = im.width * im.height

    picks = []
    for count, idx in sorted(q.getcolors(), reverse=True):
        r, g, b = pal[idx * 3: idx * 3 + 3]
        h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        if v < 0.18 or s < 0.22 or count / total < 0.03:
            continue  # near-black, gray/white, or a speck
        score = (count / total) * (0.4 + s) * (0.5 + v)
        picks.append((score, h, s))
    picks.sort(reverse=True)

    chosen = []
    for _score, h, s in picks:
        if all(_hue_dist(h, c[0]) > 0.07 for c in chosen):
            chosen.append((h, s))
        if len(chosen) >= n:
            break

    if not chosen:
        # black-and-white cover: soft warm white rather than harsh white
        return [[255, 190, 120]]

    out = []
    for h, s in chosen:
        s = min(1.0, s * 1.25 + 0.15)  # LEDs wash out; push saturation
        r, g, b = colorsys.hsv_to_rgb(h, s, 1.0)  # full brightness, BRIGHTNESS env does dimming
        out.append([round(r * 255), round(g * 255), round(b * 255)])
    return out


# ---------------------------------------------------------------- tempo ("fun" style)

_profiles = {}


def _clean_title(title):
    t = re.sub(r"\s*[\(\[][^)\]]*(remaster|live|version|edit|mono|stereo|deluxe|feat|with |mix)[^)\]]*[\)\]]",
               "", title, flags=re.I)
    t = re.sub(r"\s+-\s+.*(remaster|live|version|edit|mix|mono|stereo).*$", "", t, flags=re.I)
    return t.strip() or title


def track_profile(title, artist):
    """Look up (bpm, gain) on Deezer's free public API. Either can be None."""
    key = (title or "", artist or "")
    if key in _profiles:
        return _profiles[key]
    bpm = gain = None
    if title and artist:
        try:
            clean = _clean_title(title)
            for q in (f'artist:"{artist}" track:"{clean}"', f"{artist} {clean}"):
                hits = json.loads(fetch(f"{DEEZER}/search?q={urllib.parse.quote(q)}&limit=1")).get("data") or []
                if hits:
                    tr = json.loads(fetch(f"{DEEZER}/track/{hits[0]['id']}"))
                    bpm = float(tr.get("bpm") or 0) or None
                    gain = tr.get("gain")
                    break
        except Exception as e:
            log.debug("Tempo lookup failed for %s - %s: %s", artist, title, e)
    _profiles[key] = (bpm, gain)
    if len(_profiles) > 500:
        _profiles.pop(next(iter(_profiles)))
    return bpm, gain


def energy(bpm, gain):
    if not bpm:
        return "groove", None
    feel = bpm
    if gain is not None and gain < -13 and bpm > 130:
        feel = bpm / 2  # quiet track with a "fast" tempo is usually double-counted half-time
    if feel < 95:
        return "calm", feel
    if feel < 128:
        return "groove", feel
    return "hype", feel


# (type, spaceBetweenPixels, effectBetweenPixels, skip, numOfLeds, speed multiplier)
VARIANTS = {
    "calm": [
        ("Chase", 12, "Fade", 1, 1, 1.5),
        ("Paint", 8, "Fade", 1, 1, 1.2),
        ("Chase", 6, "Progression", 1, 1, 1.3),
    ],
    "groove": [
        ("Chase", 4, "Repeat", 1, 1, 1.0),
        ("Sequence", 5, "Repeat", 1, 1, 1.0),
        ("Multi-Paint", 3, "No Color Transform", 1, 3, 1.0),
        ("Chase", 6, "Fill with Black", 1, 1, 1.0),
    ],
    "hype": [
        ("Chase", 3, "Fill with Black", 2, 1, 1.0),
        ("Stacker", 2, "Repeat", 1, 1, 1.0),
        ("Sequence", 2, "Repeat", 1, 1, 0.8),
        ("Chase", 2, "Repeat", 3, 1, 1.0),
    ],
}
DEFAULT_SPEED = {"calm": 18, "groove": 9, "hype": 4}


def fun_pattern(colors, level, feel, step):
    """Pick the step-th variant for this energy level, with speed set from tempo."""
    if len(colors) == 1:  # one-color cover: pair it with a dim version so motion shows
        colors = [colors[0], [c // 4 for c in colors[0]]]
    ptype, space, effect, skip, leds, mult = VARIANTS[level][step % len(VARIANTS[level])]
    base = round(900 / feel) if feel else DEFAULT_SPEED[level]
    speed = max(1, min(40, round(base * mult * MUSIC_PACE)))
    direction = "Right" if step % 2 == 0 else "Left"
    desc = f"{ptype}/{effect} speed {speed}"
    return pattern_data(colors, ptype, speed=speed, space=space, effect=effect,
                        skip=skip, num_leds=leds, direction=direction), desc


def colors_to_pattern(colors):
    if MUSIC_STYLE == "solid" or len(colors) == 1:
        return pattern_data(colors[:1], "Color", speed=MUSIC_SPEED, space=1, effect="No Color Transform")
    if MUSIC_STYLE == "chase":
        return pattern_data(colors, "Chase", speed=MUSIC_SPEED, space=6, effect="Repeat")
    # drift: slow blend between the cover's colors
    return pattern_data(colors, "Chase", speed=MUSIC_SPEED, space=10, effect="Fade")


# ---------------------------------------------------------------- sonos

def find_speaker():
    if SONOS_IP:
        return soco.SoCo(SONOS_IP)
    if SONOS_ROOM:
        return discovery.by_name(SONOS_ROOM)
    return None


def list_rooms():
    zones = discovery.discover(timeout=5) or set()
    return sorted((z.player_name, z.ip_address) for z in zones)


def now_playing(speaker):
    """Return (playing, track_key, art_url) from the room's group coordinator."""
    coord = speaker.group.coordinator if speaker.group else speaker
    state = coord.get_current_transport_info().get("current_transport_state")
    if state != "PLAYING":
        return False, None, None
    t = coord.get_current_track_info()
    key = (t.get("title"), t.get("artist"), t.get("album"), t.get("album_art"))
    return True, key, t.get("album_art") or None


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "jellyfish-music"})
    with urllib.request.urlopen(req, timeout=8) as r:
        return r.read()


def in_window(now=None):
    def mins(hhmm):
        h, m = (int(x) for x in hhmm.split(":"))
        return h * 60 + m
    now = now or datetime.now(LOCAL_TZ)
    cur, start, end = now.hour * 60 + now.minute, mins(MUSIC_START), mins(MUSIC_END)
    return start <= cur < end if start <= end else (cur >= start or cur < end)


# ---------------------------------------------------------------- loop

def still_ours(jf, last_data):
    """True if the lights still show what we last sent (or we can't tell)."""
    if not last_data:
        return True
    try:
        return jf.is_running(last_data)
    except Exception as e:
        log.debug("Couldn't read the lights (%s); assuming they're still ours", e)
        return True


def run(jf):
    if not (SONOS_ROOM or SONOS_IP):
        rooms = ", ".join(n for n, _ in list_rooms()) or "none (is network_mode: host set?)"
        sys.exit(f"Set SONOS_ROOM (or SONOS_IP). Rooms found: {rooms}")

    log.info("Music sync -> Jellyfish at %s:%s, %s-%s, style %s", JF_HOST, JF_PORT, MUSIC_START, MUSIC_END, MUSIC_STYLE)
    speaker = None
    session_snapshot = None   # lights before music took over
    active = False            # we're in a music session
    yielded = False           # something else has the lights; stand aside
    last_key = None
    last_data = None          # the last pattern we sent
    last_playing = 0.0
    next_check = 0.0
    art_cache = {}
    colors = None
    level, feel, step, last_paint = "groove", None, 0, 0.0

    def end_session(why):
        nonlocal active, yielded, session_snapshot, last_key, last_data
        if yielded:
            log.info("Music sync off (%s); something else has the lights, leaving them as they are", why)
        else:
            log.info("Music sync off (%s)", why)
            restore(jf, session_snapshot)
        active, yielded, session_snapshot, last_key, last_data = False, False, None, None, None

    def paint(data):
        nonlocal last_data, last_paint, yielded, next_check
        if not still_ours(jf, last_data):
            log.info("Something else took over the lights; standing aside until they come back")
            yielded, next_check = True, time.time() + YIELD_CHECK_SECONDS
            return False
        jf.run_data(data)
        last_data, last_paint = data, time.time()
        return True

    while True:
        try:
            if speaker is None:
                speaker = find_speaker()
                if speaker is None:
                    log.warning("Sonos room '%s' not found; retrying in 60s", SONOS_ROOM)
                    time.sleep(60)
                    continue
                log.info("Following Sonos room '%s' (%s)", speaker.player_name, speaker.ip_address)

            playing, key, art = now_playing(speaker)
            now = time.time()
            if playing:
                last_playing = now

            if active and (not in_window() or now - last_playing > MUSIC_IDLE_SECONDS):
                end_session("music stopped" if in_window() else "outside the time window")

            elif active and yielded:
                if now >= next_check:
                    next_check = now + YIELD_CHECK_SECONDS
                    if still_ours(jf, last_data):
                        log.info("Lights are back; music sync resumes")
                        yielded, last_paint = False, now

            elif playing and in_window() and art:
                if not active:
                    session_snapshot = take_snapshot(jf)
                    active = True
                    log.info("Music sync on")
                if key != last_key:
                    if art not in art_cache:
                        art_cache[art] = art_colors(fetch(art))
                        if len(art_cache) > 200:
                            art_cache.pop(next(iter(art_cache)))
                    colors = art_cache[art]
                    title = f"{key[1] or '?'} - {key[0] or '?'}"
                    hexes = " ".join("#%02x%02x%02x" % tuple(c) for c in colors)
                    if MUSIC_STYLE == "fun":
                        bpm, gain = track_profile(key[0], key[1])
                        level, feel = energy(bpm, gain)
                        step = 0
                        data, desc = fun_pattern(colors, level, feel, step)
                        info = f"{hexes} | {f'{bpm:.0f} bpm' if bpm else 'tempo unknown'}, {level} | {desc}"
                    else:
                        data, info = colors_to_pattern(colors), hexes
                    if paint(data):
                        log.info("%s -> %s", title, info)
                        last_key = key

                elif MUSIC_STYLE == "fun" and colors and now - last_paint >= MUSIC_ROTATE_SECONDS:
                    step += 1
                    data, desc = fun_pattern(colors, level, feel, step)
                    if paint(data):
                        log.debug("Switching to %s", desc)

        except Exception as e:
            log.warning("Music sync hiccup: %s", e)
            speaker = None if "not found" in str(e).lower() else speaker
            time.sleep(10)
            continue

        time.sleep(POLL)


def test(jf, seconds=20):
    """Color the house from whatever's playing right now, hold, then put it back."""
    speaker = find_speaker()
    if not speaker:
        print("Room not found. Rooms:", list_rooms())
        return
    playing, key, art = now_playing(speaker)
    if not playing or not art:
        print(f"Nothing with album art is playing on {speaker.player_name}.")
        return
    colors = art_colors(fetch(art))
    print(f"{key[1]} - {key[0]}:", " ".join("#%02x%02x%02x" % tuple(c) for c in colors))
    before = take_snapshot(jf)
    if MUSIC_STYLE == "fun":
        bpm, gain = track_profile(key[0], key[1])
        level, feel = energy(bpm, gain)
        data, desc = fun_pattern(colors, level, feel, 0)
        print(f"{bpm:.0f} bpm" if bpm else "tempo unknown", "->", level, "|", desc)
    else:
        data = colors_to_pattern(colors)
    jf.run_data(data)
    time.sleep(seconds)
    restore(jf, before)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "watch"
    jf = Jellyfish(JF_HOST, JF_PORT, ZONES)
    if cmd == "watch":
        run(jf)
    elif cmd == "rooms":
        for name, ip in list_rooms():
            print(f"   {name}  ({ip})")
    elif cmd == "test":
        test(jf, int(sys.argv[2]) if len(sys.argv) > 2 else 20)
    elif cmd == "state":
        print(describe(jf.snapshot()))
    elif cmd == "discover":
        print("Zones:")
        for z in jf.zones():
            print("  ", z)
        print("Saved patterns (use as Folder/Name):")
        for p in jf.patterns():
            print("  ", p)
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
