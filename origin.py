"""Where and when a photo or video was taken, read from the file itself. Nothing is looked up online.

Phones write the GPS position into the file. The place name comes from places.tsv.gz, a list of the
world's towns made from GeoNames (geonames.org, CC BY 4.0)."""
import gzip, re, struct
from datetime import datetime
from pathlib import Path

import numpy as np

PLACES = Path(__file__).resolve().parent / "places.tsv.gz"
_places = None


def valid(lat, lon):
    """Some cameras write 0, 0 when they don't know the position."""
    return abs(lat) <= 90 and abs(lon) <= 180 and (abs(lat) > 1e-4 or abs(lon) > 1e-4)


def of_photo(data):
    """(lat, lon, time taken) from the EXIF part of a JPEG, HEIC, PNG or WebP; None for what isn't there."""
    for mark in re.finditer(rb"Exif\x00\x00(?=II\*\x00|MM\x00\*)|(?:eXIf|EXIF.{4})(?=II\*\x00|MM\x00\*)", data, re.S):
        try:
            found = _exif(data[mark.end():mark.end() + 262144])
        except (struct.error, IndexError, ZeroDivisionError, ValueError):
            continue
        if any(v is not None for v in found): return found
    return None, None, None


def _exif(b):
    e = "<" if b[:2] == b"II" else ">"
    def tags(at):
        out = {}
        for i in range(struct.unpack_from(e + "H", b, at)[0]):
            tag, kind, n = struct.unpack_from(e + "HHI", b, at + 2 + 12 * i)
            size = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 10: 8}.get(kind, 1) * n
            pos = at + 10 + 12 * i
            out[tag] = (kind, n, pos if size <= 4 else struct.unpack_from(e + "I", b, pos)[0])
        return out
    number = lambda t: struct.unpack_from(e + "I", b, t[2])[0]
    text = lambda t: b[t[2]:t[2] + t[1]].split(b"\0")[0].decode("ascii", "ignore").strip()
    def degrees(t):
        v = struct.unpack_from(e + "6I", b, t[2])
        return sum(v[i] / v[i + 1] / 60 ** (i // 2) for i in (0, 2, 4) if v[i + 1])
    top, lat, lon, taken = tags(number((4, 1, 4))), None, None, None
    if 0x8825 in top:
        gps = tags(number(top[0x8825]))
        if all(k in gps for k in (1, 2, 3, 4)):
            lat = degrees(gps[2]) * (-1 if text(gps[1]).upper().startswith("S") else 1)
            lon = degrees(gps[4]) * (-1 if text(gps[3]).upper().startswith("W") else 1)
            if not valid(lat, lon): lat = lon = None
    if 0x8769 in top:
        more = tags(number(top[0x8769]))
        if 0x9003 in more:
            try: taken = datetime.strptime(text(more[0x9003]), "%Y:%m:%d %H:%M:%S").timestamp()
            except ValueError: pass
    return lat, lon, taken


def of_video(path):
    """(lat, lon, time taken) from the information part ('moov') of an MP4 or MOV file."""
    size = Path(path).stat().st_size
    with open(path, "rb") as f:
        at = 0
        while at + 8 <= size:
            f.seek(at)
            n, kind = struct.unpack(">I4s", f.read(8))
            if n == 1: n = struct.unpack(">Q", f.read(8))[0]
            if n == 0: n = size - at
            if n < 8: break
            if kind == b"moov":
                f.seek(at)
                return _moov(f.read(min(n, 64_000_000)))
            at += n
    return None, None, None


def _moov(b):
    lat = lon = taken = None
    if b"\xa9xyz" in b or b"location.ISO6709" in b:
        m = re.search(rb"([+-]\d{2}\.\d+)([+-]\d{3}\.\d+)", b)
        if m and valid(float(m[1]), float(m[2])): lat, lon = float(m[1]), float(m[2])
    m = re.search(rb"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)([+-]\d\d):?(\d\d)", b)           # iPhone: with the time zone
    if m:
        taken = datetime.strptime((m[1] + m[2] + m[3]).decode(), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    return lat, lon, taken


def place(lat, lon):
    """The nearest town: 'Pokhara, Gandaki Pradesh, Nepal', or 'about 60 km from ...'."""
    global _places
    if _places is None:
        rows = [r.split("\t") for r in gzip.open(PLACES, "rt", encoding="utf8").read().split("\n")]
        _places = [r[:3] for r in rows], np.radians(np.array([[float(r[3]), float(r[4])] for r in rows])), np.array([int(r[5]) for r in rows])
    names, points, people = _places
    a, o = np.radians(lat), np.radians(lon)
    h = np.sin((points[:, 0] - a) / 2) ** 2 + np.cos(a) * np.cos(points[:, 0]) * np.sin((points[:, 1] - o) / 2) ** 2
    km = 12742 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))
    # a big city reaches further than a village, so inside a city its name wins over a small suburb's
    i = int(np.argmin(km / np.clip(np.sqrt(people / 20000), 1, 8) if km.min() < 15 else km))
    name = ", ".join(dict.fromkeys(x for x in names[i] if x))
    return name if km[i] < 15 else f"about {km[i]:.0f} km from {name}"


def numbers(lat, lon):
    return f"{abs(lat):.5f}° {'N' if lat >= 0 else 'S'}, {abs(lon):.5f}° {'E' if lon >= 0 else 'W'}"
