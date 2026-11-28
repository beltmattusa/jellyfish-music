"""
Minimal client for the Jellyfish Lighting controller's local WebSocket API.

The same file ships in jellyfish-gameday and jellyfish-music. If you change it
in one repo, copy it to the other.

Protocol (ws://<controller>:9000/ws, JSON):
  {"cmd": "toCtlrGet", "get": [["zones"]]}
  {"cmd": "toCtlrGet", "get": [["patternFileList"]]}
  {"cmd": "toCtlrGet", "get": [["runPattern", "Zone A", "Zone B"]]}
  {"cmd": "toCtlrSet", "runPattern": {"file": "...", "data": "...", "id": "", "state": 1, "zoneName": [...]}}
"""

import json
import logging
import os
import time

import websocket  # websocket-client

log = logging.getLogger("jellyfish")


def env(name, default=""):
    return os.environ.get(name, default).strip()


BRIGHTNESS = int(env("BRIGHTNESS", "100"))
RESTORE_PATTERN = env("RESTORE_PATTERN", "previous")  # "previous", "off", or "Folder/Pattern Name"

# Fields that identify a custom pattern. The controller may echo the data back
# with different spacing or key order, so compare these instead of raw strings.
_PATTERN_KEYS = ("colors", "type", "effectBetweenPixels", "spaceBetweenPixels", "skip", "numOfLeds", "direction")


def pattern_data(colors, ptype, speed, space=3, effect="Repeat", skip=1, num_leds=1,
                 direction="Right", brightness=None):
    """Build the 'data' string for a custom runPattern. Field order follows the API doc."""
    flat = [c for rgb in colors for c in rgb]
    data = {
        "colors": flat,
        "spaceBetweenPixels": space,
        "effectBetweenPixels": effect,
        "type": ptype,
        "skip": skip,
        "numOfLeds": num_leds,
        "runData": {
            "speed": speed,
            "brightness": BRIGHTNESS if brightness is None else brightness,
            "effect": "No Effect",
            "effectValue": 0,
            "rgbAdj": [100, 100, 100],
        },
        "direction": direction,
    }
    return json.dumps(data, separators=(",", ":"))


def same_pattern(a, b):
    """True if two custom-pattern data strings describe the same pattern."""
    try:
        da, db = json.loads(a), json.loads(b)
    except (TypeError, ValueError):
        return False
    return all(da.get(k) == db.get(k) for k in _PATTERN_KEYS) and \
        (da.get("runData") or {}).get("speed") == (db.get("runData") or {}).get("speed")


class Jellyfish:
    def __init__(self, host, port, zones=None):
        self.url = f"ws://{host}:{port}/ws"
        self._fixed_zones = zones or []
        self._zones_cache = None

    def _send(self, payload, expect_key=None, timeout=8):
        ws = websocket.create_connection(self.url, timeout=timeout)
        try:
            ws.send(json.dumps(payload))
            if not expect_key:
                return None
            deadline = time.time() + timeout
            while time.time() < deadline:
                msg = json.loads(ws.recv())
                if expect_key in msg:
                    return msg
            raise TimeoutError(f"no '{expect_key}' reply from controller")
        finally:
            ws.close()

    def zones(self):
        if self._fixed_zones:
            return self._fixed_zones
        if self._zones_cache is None:
            reply = self._send({"cmd": "toCtlrGet", "get": [["zones"]]}, expect_key="zones")
            self._zones_cache = list(reply["zones"].keys())
            log.info("Discovered zones: %s", ", ".join(self._zones_cache))
        return self._zones_cache

    def patterns(self):
        reply = self._send({"cmd": "toCtlrGet", "get": [["patternFileList"]]}, expect_key="patternFileList")
        return [f'{p["folders"]}/{p["name"]}' for p in reply["patternFileList"] if p.get("name")]

    def snapshot(self, timeout=6):
        """Ask the controller what each zone is running now.

        Returns a list of {"file","data","state","zoneName"} groups covering every zone.
        The controller answers with one runPattern message per group of zones that share a state.
        """
        zones = self.zones()
        ws = websocket.create_connection(self.url, timeout=timeout)
        groups, seen = [], set()
        try:
            ws.send(json.dumps({"cmd": "toCtlrGet", "get": [["runPattern", *zones]]}))
            deadline = time.time() + timeout
            while time.time() < deadline and not set(zones) <= seen:
                msg = json.loads(ws.recv())
                rp = msg.get("runPattern")
                if not rp or not rp.get("zoneName"):
                    continue
                mine = [z for z in rp["zoneName"] if z in zones and z not in seen]
                if not mine:
                    continue
                data = rp.get("data") or ""
                if not isinstance(data, str):
                    data = json.dumps(data, separators=(",", ":"))
                groups.append({"file": rp.get("file") or "", "data": data,
                               "state": int(rp.get("state") or 0), "zoneName": mine})
                seen.update(mine)
        finally:
            ws.close()
        missing = set(zones) - seen
        if missing:
            raise TimeoutError(f"controller didn't report state for: {', '.join(sorted(missing))}")
        return groups

    def is_running(self, data):
        """True if every zone is on and running this custom pattern."""
        return all(g["state"] == 1 and not g["file"] and same_pattern(g["data"], data)
                   for g in self.snapshot())

    def run_saved(self, file, zones=None):
        self._run(file=file, data="", state=1, zones=zones)

    def run_data(self, data, zones=None):
        self._run(file="", data=data, state=1, zones=zones)

    def off(self, zones=None):
        self._run(file="", data="", state=0, zones=zones)

    def apply(self, group):
        """Put a snapshot group back the way it was."""
        z = group["zoneName"]
        if group["state"] == 0:
            self.off(z)
        elif group["file"]:
            self.run_saved(group["file"], z)
        elif group["data"]:
            self.run_data(group["data"], z)
        else:
            self.off(z)

    def _run(self, file, data, state, zones=None):
        self._send({
            "cmd": "toCtlrSet",
            "runPattern": {"file": file, "data": data, "id": "", "state": state,
                           "zoneName": zones or self.zones()},
        })


def describe(groups):
    parts = []
    for g in groups:
        what = "off" if g["state"] == 0 else (g["file"] or "custom pattern")
        parts.append(f'{"/".join(g["zoneName"])}: {what}')
    return "; ".join(parts)


def take_snapshot(jf):
    """Remember the current lights, or None if we should fall back to RESTORE_PATTERN."""
    if RESTORE_PATTERN.lower() != "previous":
        return None
    try:
        snap = jf.snapshot()
        log.info("Saved current lights -> %s", describe(snap))
        return snap
    except Exception as e:
        log.warning("Couldn't read current lights (%s); will turn off after", e)
        return None


def restore(jf, snapshot=None):
    if snapshot:
        log.info("Restoring previous lights -> %s", describe(snapshot))
        for group in snapshot:
            jf.apply(group)
    elif RESTORE_PATTERN.lower() in ("off", "previous", ""):
        log.info("Restoring: lights off")
        jf.off()
    else:
        log.info("Restoring: '%s'", RESTORE_PATTERN)
        jf.run_saved(RESTORE_PATTERN)
