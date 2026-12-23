#!/usr/bin/env python3
"""Last Seen: a private camera memory you can ask questions.

  camera frame -> notice a change -> describe it (local vision model) -> save picture + words
  question (typed or spoken) -> search the memories -> answer + the picture from that moment

Everything runs on this computer. The web page is only reachable from this computer, and from phones you pair
after switching that on (phone.py).
"""
import argparse, json, os, re, secrets, socket, sqlite3, struct, subprocess, sys, tempfile, threading, time, urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

import origin
import phone

HERE = Path(__file__).resolve().parent
MODEL = "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
MMPROJ = "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"
WHISPER = "ggml-small-q5_1.bin"


# ---------------------------------------------------------------- memory store
class Store:
    def __init__(self, folder):
        self.dir = Path(folder)
        for sub in ("pictures", "videos"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.dir / "memory.db"), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          create table if not exists memory(id integer primary key autoincrement, ts real, camera text,
            kind text, summary text, items text, gone text, picture text, closeup text, video text, at real);
          create index if not exists memory_ts on memory(ts);
          create virtual table if not exists words using fts5(summary, items, tokenize='porter');
          create table if not exists story(video text primary key, text text);""")
        have = {r[1] for r in self.db.execute("pragma table_info(memory)")}
        for name, kind in (("lat", "real"), ("lon", "real"), ("place", "text"), ("dated", "integer")):   # added later
            if name not in have: self.db.execute(f"alter table memory add column {name} {kind}")
        self.db.commit()

    def add(self, ts, camera, kind, summary, items, picture, closeup=None, video=None, at=None, gone=(), taken_at=None):
        stem = datetime.fromtimestamp(ts).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        names = [None, None]
        for i, img in enumerate((picture, closeup)):
            if img is not None:
                names[i] = f"{stem}{'-close' if i else ''}.jpg"
                cv2.imwrite(str(self.dir / "pictures" / names[i]), img, [cv2.IMWRITE_JPEG_QUALITY, 82])
        with self.lock, self.db:
            cur = self.db.execute("insert into memory(ts,camera,kind,summary,items,gone,picture,closeup,video,at,lat,lon,place,dated) "
                                  "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (ts, camera, kind, summary, ", ".join(items), ", ".join(gone), *names, video, at,
                                   *[(taken_at or {}).get(k) for k in ("lat", "lon", "place", "dated")]))
            self.db.execute("insert into words(rowid,summary,items) values(?,?,?)", (cur.lastrowid, summary, ", ".join([*items, *gone, (taken_at or {}).get("place") or ""])))
            return cur.lastrowid

    def search(self, terms, start=None, end=None, limit=12):
        """Newest memories that mention any of the terms."""
        words = [w for t in terms for w in re.findall(r"\w+", t.lower()) if len(w) > 1]
        if not words:
            return self.recent(limit, start, end)
        query = " OR ".join(f'"{w}"' for w in dict.fromkeys(words))
        with self.lock:
            return self.db.execute(
                "select m.* from words w join memory m on m.id=w.rowid where words match ? and m.ts between ? and ? "
                "order by m.ts desc limit ?", (query, start or 0, end or 9e12, limit)).fetchall()

    def recent(self, limit=30, start=None, end=None):
        with self.lock:
            return self.db.execute("select * from memory where ts between ? and ? order by ts desc limit ?",
                                   (start or 0, end or 9e12, limit)).fetchall()

    def get(self, i):
        with self.lock:
            return self.db.execute("select * from memory where id=?", (i,)).fetchone()

    def latest(self, kind):
        """The photo or video that was added last."""
        with self.lock:
            return self.db.execute("select * from memory where kind=? order by id desc limit 1", (kind,)).fetchone()

    def moments(self, video):
        with self.lock:
            return self.db.execute("select * from memory where video=? order by at", (video,)).fetchall()

    def story(self, video, text=None):
        with self.lock, self.db:
            if text:
                self.db.execute("insert or replace into story values(?,?)", (video, text))
            row = self.db.execute("select text from story where video=?", (video,)).fetchone()
            return row and row[0]

    def count(self):
        with self.lock:
            return self.db.execute("select count(*) from memory").fetchone()[0]

    def delete(self, where="1=1", args=()):
        with self.lock, self.db:
            rows = self.db.execute(f"select id,picture,closeup from memory where {where}", args).fetchall()
            for r in rows:
                for name in (r["picture"], r["closeup"]):
                    if name:
                        try: (self.dir / "pictures" / name).unlink()
                        except FileNotFoundError: pass
                self.db.execute("delete from memory where id=?", (r["id"],))
                self.db.execute("delete from words where rowid=?", (r["id"],))
            used = {r[0] for r in self.db.execute("select distinct video from memory where video is not null")}
            for f in (self.dir / "videos").glob("*"):
                if f.name not in used and rows and not f.name.startswith("."):
                    f.unlink()                       # no memory points at this video any more
                    self.db.execute("delete from story where video=?", (f.name,))
            return len(rows)


# ---------------------------------------------------------------- noticing changes
class Watcher:
    """Turns a stream of frames from one camera into a few moments worth remembering.

    Every part of the picture has its own "how long has this been still" counter. A change is
    reported once that part has settled, so passing hands and a running TV don't get in the way."""
    W, H = 320, 180
    PIXEL = 24            # how different a pixel must be (0-255)
    MOVING = 0.004        # share of the picture that changes when someone is active
    MIN_AREA = 14         # smallest change to notice, in pixels of the 320x180 picture
    SETTLED = 3           # frames a changed area must stay still
    ACTIVITY_GAP = 4      # least seconds between pictures while someone is active

    def __init__(self, name, emit, waiting=lambda: 0):
        self.name, self.emit, self.waiting = name, emit, waiting      # waiting(): moments not yet looked at
        self.active, self.best = False, None                          # sharpest recent frame of the activity
        self.prev = self.ref = self.ref_full = self.age = None
        self.moving, self.last_activity, self.latest = 0, 0, None

    def _small(self, frame):
        g = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (self.W, self.H), interpolation=cv2.INTER_AREA)
        return cv2.GaussianBlur(g, (3, 3), 0).astype(np.float32)

    def _changed(self, a, b):
        d = a - b
        return (np.abs(d - np.median(d)) > self.PIXEL)   # ignore the whole room getting brighter or darker

    def feed(self, frame, ts):
        small, self.latest = self._small(frame), (ts, frame)
        if self.ref is None or frame.shape != self.ref_full.shape:
            self.ref, self.ref_full, self.prev = small, frame.copy(), small
            self.age = np.zeros(small.shape, np.int32)
            self.emit(dict(kind="start", ts=ts, camera=self.name, after=frame))
            return
        motion = self._changed(small, self.prev)
        self.prev = small
        near = cv2.dilate(motion.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
        self.age = np.where(near, 0, self.age + 1)
        self.moving = self.moving + 1 if motion.mean() > self.MOVING else 0
        if self.moving:
            sharp = cv2.Laplacian(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
            if self.best is None or sharp > self.best[0]:
                self.best = (sharp, ts, frame)
            self.active = self.active or self.moving >= 2
        waiting = self.waiting()
        # while someone is active, look as often as this computer can keep up with
        if self.active and not waiting and ts - self.last_activity >= self.ACTIVITY_GAP:
            self.emit(dict(kind="activity", ts=self.best[1], camera=self.name, after=self.best[2]))
            self.last_activity, self.best, self.active = ts, None, False
        if waiting > 3:
            return                                           # changes stay pending until there is time for them

        changed = self._changed(small, self.ref)
        joined = cv2.dilate(changed.astype(np.uint8), np.ones((9, 9), np.uint8))
        count, label, stats, _ = cv2.connectedComponentsWithStats(joined)
        ready = []
        for i in range(1, count):
            part = (label == i) & changed
            if part.sum() >= self.MIN_AREA and self.age[part].min() >= self.SETTLED:
                ready.append(tuple(int(v) for v in stats[i][:4]))
        ready.sort(key=lambda r: -r[2] * r[3])
        if ready:
            self.emit(dict(kind="change", ts=ts, camera=self.name, before=self.ref_full.copy(), after=frame,
                           boxes=[self._full_box(r, frame) for r in ready[:3]]))
            fy, fx = frame.shape[0] / self.H, frame.shape[1] / self.W
            for x, y, w, h in ready:                     # remember only the parts that settled
                self.ref[y:y + h, x:x + w] = small[y:y + h, x:x + w]
                Y, X = slice(int(y * fy), int((y + h) * fy) + 1), slice(int(x * fx), int((x + w) * fx) + 1)
                self.ref_full[Y, X] = frame[Y, X]
        calm = ~changed                                  # follow slow daylight changes
        self.ref[calm] += 0.05 * (small - self.ref)[calm]

    def _full_box(self, b, frame):
        """Scale a box to the full picture and add surroundings, so small things are shown in context."""
        h, w = frame.shape[:2]
        sx, sy = w / self.W, h / self.H
        cx, cy = (b[0] + b[2] / 2) * sx, (b[1] + b[3] / 2) * sy
        side = max(b[2] * sx * 1.8, b[3] * sy * 1.8, 256)
        bw, bh = min(side, w), min(side, h)
        x, y = int(min(max(cx - bw / 2, 0), w - bw)), int(min(max(cy - bh / 2, 0), h - bh))
        return x, y, int(bw), int(bh)


def video_moments(path, every=3.0):
    """For recorded videos: the sharpest frame of every few seconds, skipping near-duplicates."""
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    step, n, window, best, kept = max(1, round(fps / 4)), 0, 0, None, None
    def differs(img):
        small = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (64, 36), interpolation=cv2.INTER_AREA).astype(np.int16)
        nonlocal kept
        if kept is not None and np.abs(small - kept).mean() < 3 and (np.abs(small - kept) > 24).mean() < 0.004:
            return False
        kept = small
        return True
    try:
        while cap.grab():
            t = n / fps
            if t >= (window + 1) * every:
                if best and differs(best[2]):
                    yield best[1], best[2]
                window, best = int(t // every), None
            if n % step == 0:
                ok, img = cap.retrieve()
                if ok:
                    sharp = cv2.Laplacian(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
                    if best is None or sharp > best[0]:
                        best = (sharp, t, img)
            n += 1
        if best and differs(best[2]):
            yield best[1], best[2]
    finally:
        cap.release()


def frame_at(path, t):
    """The picture at one exact moment of a video."""
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30
        last = max(0, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) - 1)
        cap.set(cv2.CAP_PROP_POS_FRAMES, min(int(t * fps), last) if last else int(t * fps))
        ok, img = cap.read()
        return img if ok else None
    finally:
        cap.release()


def read_photo(data, folder):
    """JPEG, PNG and WebP directly; iPhone photos (HEIC) through a tool that every Mac has."""
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    if img is None and data[4:8] == b"ftyp" and Path("/usr/bin/sips").exists():
        with tempfile.TemporaryDirectory(dir=str(folder)) as d:
            a, b = Path(d) / "in.heic", Path(d) / "out.jpg"
            a.write_bytes(data)
            subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", str(a), "--out", str(b)], capture_output=True, timeout=60)
            img = cv2.imread(str(b)) if b.exists() else None
    return None if img is None else fit(img, 1920)


# ---------------------------------------------------------------- the AI models
def fit(img, side):
    k = side / max(img.shape[:2])
    return cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img


class EngineError(Exception):
    pass


class Brain:
    """Talks to a llama.cpp server that only this computer can reach."""
    LOOK = {"type": "object", "required": ["summary", "items"], "properties": {
        "summary": {"type": "string", "maxLength": 300},
        "items": {"type": "array", "maxItems": 14, "items": {"type": "string", "maxLength": 50}}}}

    def __init__(self, engine, models, log=None):
        self.engine, self.models, self.log = engine, models, log or HERE / "engine.log"
        self.lock, self.proc = threading.Lock(), None
        self.start()

    def start(self):
        self.key = secrets.token_hex(16)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]
        log = open(self.log, "a" if self.proc else "w")       # a restart keeps the reason for it
        env = dict(os.environ, LLAMA_API_KEY=self.key)
        self.proc = subprocess.Popen([str(Path(self.engine) / "llama-server"), "-m", str(Path(self.models) / MODEL),
            "--mmproj", str(Path(self.models) / MMPROJ), "--host", "127.0.0.1", "--port", str(self.port),
            "-c", "4096", "-np", "1", "-ngl", "99", "-b", "1024", "-ub", "512",
            "--cache-ram", "0"], stdout=log, stderr=log, env=env)

    def ready(self):
        if self.proc.poll() is not None:
            return False
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=2).status == 200
        except OSError:
            return False

    def ask(self, prompt, images=(), schema=None, tokens=300):
        import base64
        content = []
        for img in images:
            jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 88])[1]
            content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpg).decode()}})
        content.append({"type": "text", "text": prompt})
        body = {"messages": [{"role": "user", "content": content}], "temperature": 0, "repeat_penalty": 1.05, "max_tokens": tokens}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "r", "strict": True, "schema": schema}}
        with self.lock:
            try:
                text = self._send(body)
            except OSError as e:                         # usually out of memory; the engine doesn't recover by itself
                print(f"The AI engine failed ({e}). Restarting it.", file=sys.stderr, flush=True)
                self.restart()
                try:
                    text = self._send(body)
                except OSError:
                    raise EngineError("The AI engine keeps failing, probably because this Mac is short of memory. "
                                      "Close other apps, or a second copy of Last Seen, and try again.") from None
        return json.loads(text) if schema else text.strip()

    def _send(self, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": "Bearer " + self.key})
        return json.load(urllib.request.urlopen(req, timeout=180))["choices"][0]["message"]["content"]

    def restart(self):
        self.stop()
        self.start()
        for _ in range(120):
            if self.ready() or self.proc.poll() is not None: return
            time.sleep(0.5)

    @staticmethod
    def tidy(d):
        """The model sometimes runs on: keep whole sentences and drop repeated items."""
        text = d["summary"].strip()
        if not text.endswith((".", "!", "?")) and ". " in text:
            text = text[:text.rindex(". ") + 1]
        return dict(summary=text, items=list(dict.fromkeys(i.strip().lower() for i in d["items"] if i.strip())))

    def shows(self, img, thing):
        """A yes/no second look, used before claiming that something was taken away."""
        return self.ask(f"Is there a {thing} in this picture?", [fit(img, 512)],
                        {"type": "object", "required": ["yes"], "properties": {"yes": {"type": "boolean"}}}, 12)["yes"]

    def describe(self, img):
        d = self.tidy(self.ask("Describe this picture for a memory diary. summary: one or two short sentences saying what is "
                        "where. If there is a person, say what they are doing and name anything they hold or show. items: every "
                        "object you can see, first anything held in a hand, then others, including small ones such as "
                        "keys, phones, glasses, wallets and cups. Only name things you clearly see.", [fit(img, 960)], self.LOOK))
        said = re.split(r"(?<=[.!?])\s+", d["summary"])     # "No person is visible" would later be found as a sighting
        d["summary"] = " ".join([x for x in said if not re.search(r"(?i)\b(no|not|isn't|aren't)\b.*\b(visible|seen|present)\b", x)] or said)
        return d

    def look(self, img, question):
        """Looks at one picture again to answer a question, or to describe it when there is no question."""
        prompt = ("Describe this picture in two or three short, simple English sentences: the place, what people are doing, and the "
                  "main things. Only say what you clearly see." if not question else
                  f"Question about this picture: {plainly(question)}\nAnswer in English with one or two short, complete sentences. Only say what "
                  "you clearly see. If the thing asked about isn't there, say that you don't see it here.")
        text = re.sub(r"\bi\b", "I", self.ask(prompt, [fit(img, 960)], tokens=160))
        text = self.tidy(dict(summary=text, items=[]))["summary"]
        return text[:1].upper() + text[1:]

    def tell(self, frames):
        """What happens in a video, from pictures in order."""
        parts = [frames[i:i + 10] for i in range(0, len(frames), 10)]
        told = [self.tidy(dict(items=[], summary=self.ask(
            "These pictures are from one video, in order. Tell what happens in the video, from start to end, in two to four short "
            "sentences. Say what people do and what changes. Only say what you clearly see.", [fit(f, 512) for f in part],
            tokens=220)))["summary"] for part in parts]
        if len(told) == 1:
            return told[0]
        return self.tidy(dict(items=[], summary=self.ask(
            "These notes describe the parts of one video, in order:\n" + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(told)) +
            "\n\nTell what happens in the whole video in three to five short sentences. Use only these notes.", tokens=260)))["summary"]

    def look_closely(self, crop):
        if max(crop.shape[:2]) < 448:                    # small things are recognised better when enlarged
            k = 448 / max(crop.shape[:2])
            crop = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
        return self.tidy(self.ask("This is a close-up from a room camera. summary: one short sentence saying which objects are here and "
                        "what they are on or next to. items: the objects. Only name things you clearly see.",
                        [fit(crop, 512)], self.LOOK, 300))

    def spot(self, full, crop):
        """Only the place, so that things elsewhere in the room can't slip into this memory."""
        text = self.ask("Picture 2 is a close-up of one part of the room in picture 1. Where in the room is that part? Answer only "
                        "with a short place, such as: on the desk near the window", [fit(full, 768), fit(crop, 448)], tokens=25)
        return re.split(r"[.\n]", text.strip())[0].strip().lower()

    def stop(self):
        self.proc.terminate()
        try: self.proc.wait(10)
        except subprocess.TimeoutExpired: self.proc.kill()


class Ears:
    """Speech to text with whisper.cpp. Other languages are translated to English."""
    def __init__(self, models):
        self.path, self.model, self.lock = str(Path(models) / WHISPER), None, threading.Lock()

    def _load(self):
        import _pywhispercpp as pw
        from pywhispercpp.model import Model

        class Checked(Model):                            # the library itself ignores failures and returns no words
            def _transcribe(self, audio, n_processors=None):
                if pw.whisper_full(self._ctx, self._params, audio, audio.size) != 0:
                    raise EngineError("I couldn't listen, probably because this Mac is short of memory. Close other apps and try again.")
                return Model._get_segments(self._ctx, 0, pw.whisper_full_n_segments(self._ctx))
        return Checked(self.path, print_progress=False, print_realtime=False, redirect_whispercpp_logs_to=None)

    def _run(self, pcm):
        with self.lock:
            errors, quiet = os.dup(2), os.open(os.devnull, os.O_WRONLY)
            os.dup2(quiet, 2); os.close(quiet)           # this library is noisy, and doesn't bring error messages back by itself
            try:
                for again in (False, True):
                    try:
                        if self.model is None: self.model = self._load()
                        return " ".join(s.text for s in self.model.transcribe(pcm, language="auto", translate=True))
                    except EngineError:                  # after one failure it stays broken, so start it afresh
                        self.model = None
                        os.write(errors, b"Speech recognition failed. Restarting it.\n")
                        if again: raise
                        time.sleep(1)
            finally:
                os.dup2(errors, 2); os.close(errors)

    def warm_up(self):
        """The first run is slow, so do it before anyone speaks."""
        self._run(np.zeros(16000, np.float32))

    def hear(self, wav):
        import io, wave
        with wave.open(io.BytesIO(wav)) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
                raise ValueError("expected 16 kHz mono 16-bit sound")
            pcm = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        if len(pcm) < 4800 or np.abs(pcm).max() < 0.01:
            return ""
        text = self._run(np.pad(pcm, (0, 8000)))
        return re.sub(r"[\[(][^\])]*[\])]", "", text).strip()


# ---------------------------------------------------------------- the app
BACKGROUND = set("""table tabletop surface floor wall walls countertop counter carpet rug desk shelf edge object objects leg frame
background ground room corner light lighting shadow window curtain curtains texture furniture metal wood wooden item""".split())
STOP = set("""a an the of on in at is are was were my your his her our i we you it to and or do did does have has had where what when
who which how last see saw seen time today yesterday please hey hi hello ok app put keep kept leave left place placed find show me
there any anyone someone this that with for from been be can could tell about he she they them their picture video""".split())


VAGUE = set("object item thing something anything person people man woman video picture camera".split())


def nouns(item):
    return {re.sub(r"(?<=[^s])s$", "", w) for w in re.findall(r"[a-z]+", item.lower())}


def gone(before, after):
    """Things in the 'before' close-up that nothing in the 'after' close-up mentions."""
    seen = set().union(*(nouns(x) for x in after["items"] + [after["summary"]]))
    return [x for x in before["items"] if x and nouns(x.split(" of ")[0]) and
            not (nouns(x.split()[-1]) & (seen | BACKGROUND))]


def period(text, now=None):
    """Turns 'yesterday evening' or 'last 2 hours' into a start and end time."""
    now, t = now or datetime.now(), text.lower()
    m = re.search(r"(?:last|past)\s+(\d+)?\s*(minute|hour|day)s?", t)
    if m:
        return (now - timedelta(**{m[2] + "s": int(m[1] or 1)})).timestamp(), now.timestamp()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    parts = {"morning": (4, 12), "afternoon": (12, 17), "evening": (17, 22), "tonight": (18, 24), "night": (20, 24)}
    part = next((parts[w] for w in parts if re.search(rf"\b{w}\b", t)), None)
    if "yesterday" in t: day -= timedelta(days=1)
    elif "today" not in t and part is None: return None, None
    a, b = part or (0, 24)
    return (day + timedelta(hours=a)).timestamp(), (day + timedelta(hours=b)).timestamp()


def mentions(text, name):
    """Whole-word match, also at the end of a longer word: 'phone' finds 'smartphone', 'key' doesn't find 'monkey'."""
    last = (re.findall(r"[a-z]+", name.lower()) or [""])[-1]
    last = re.sub(r"(?<=x|h)es$|(?<=[^s])s$", "", last)
    return bool(last) and re.search(rf"\b(?:[a-z]{{4,}})?{last}(?:s|es)?\b", (text or "").lower()) is not None


TELL = (r"\b(describe|summar\w+|explain|tell me about|happen\w*(?! to\b)|going on|what('s| is| was) (in|on)|"
        r"what (do|can|did) (you|i) see)\b|\babout\W*$")
CLIP, PHOTO = r"\b(videos?|recordings?|clips?|film|footage)\b", r"\b(photos?|pictures?|images?|snapshots?)\b"
NOW = r"\bwhat (do|can) you see( right)?( now)?\W*$|\bwhat('s| is) (happening|going on)( around\w*| here| there)?( me| us)?( right)?( now)?\W*$"


FILE = r"(photos?|pictures?|images?|snapshots?|videos?|recordings?|clips?|film|footage)"
WHERE = (rf"\b(latitude|longitude|gps|coordinates?|geo ?location|location)\b|\bwhere\b.*\b{FILE}\b.*\b(from|taken|shot|recorded|filmed|captured|clicked|made)\b|"
         rf"\b(which|what) (place|city|town|country|state|area)\b.*\b({FILE}|this|taken|shot|recorded|filmed)\b")
WHERE_THIS = rf"\bwhere (is|was|are|were) (this|it|that|these)( {FILE})?( from| taken| shot| recorded| filmed| place)?\W*$|\b(which|what) (place|city|town|country|state|area) is (this|it)\b"
WHEN = r"\bwhen\b.*\b(taken|shot|recorded|filmed|captured|clicked)\b|\bwhat (date|day|time)\b.*\b(taken|shot|recorded|filmed|captured|clicked)\b"


def plainly(question):
    """'Hey, where did I put my glasses?' -> 'Where are the glasses?': the small model finds more with simple words."""
    q = re.sub(r"(?i)^\W*(hey|hi|hello|ok|please)\b[\s,.!]*", "", question).strip()
    m = re.match(r"(?i)where (?:did|have|had) (?:i|we|you) (?:put|puts|leave|left|keep|kept|place|placed|drop|dropped|see|seen) (?:my|our|the) ([\w ]+?)\W*$", q)
    return f"Where {'are' if m[1].endswith('s') else 'is'} the {m[1]}?" if m else re.sub(r"(?i)\b(my|our)\b", "the", q)


def asked_time(text):
    """(seconds, sure): a moment in a video such as '14 seconds' or '1:05'. Not sure: 15:35 may also be a time of day."""
    t = text.lower()
    m = re.search(r"\b(?:(\d+) ?(?:minutes?|mins?|m)\b(?: and)? ?)?(\d+) ?(?:seconds?|secs?|s)\b|\b(\d+)(?:st|nd|rd|th) second\b", t)
    if m and not re.search(r"\b(last|past|for) \d|\bago\b", t):
        return int(m[1] or 0) * 60 + int(m[2] or m[3]), True
    m = re.search(r"\b(\d{1,3}):(\d\d)\b(?! ?[ap]\.?m)", t)
    return (int(m[1]) * 60 + int(m[2]), bool(re.search(CLIP, t))) if m else (None, False)


class App:
    ANSWER = {"type": "object", "required": ["found", "id", "answer"], "properties": {
        "found": {"type": "boolean"}, "id": {"type": "integer"}, "answer": {"type": "string", "maxLength": 300}}}
    TERMS = {"type": "object", "required": ["english", "asks_where_a_thing_is", "thing", "other_names"], "properties": {
        "english": {"type": "string", "maxLength": 150}, "asks_where_a_thing_is": {"type": "boolean"},
        "thing": {"type": "string", "maxLength": 30},
        "other_names": {"type": "array", "maxItems": 3, "items": {"type": "string", "maxLength": 25}}}}

    def __init__(self, store, brain, ears, keep_days):
        self.store, self.brain, self.ears, self.keep_days = store, brain, ears, keep_days
        self.jobs, self.watchers, self.busy, self.imports, self.lock = Queue(), {}, None, {}, threading.Lock()
        for work in (self._worker, self._cleaner, *([self._warm_up] if ears else [])):
            threading.Thread(target=work, daemon=True).start()

    def _warm_up(self):
        while not self.brain.ready(): time.sleep(0.5)    # one after the other: loading both at once can run out of graphics memory
        try: self.ears.warm_up()
        except EngineError as e: print(e, flush=True)

    # ---- seeing
    def frame(self, camera, img, ts=None):
        with self.lock:
            w = self.watchers.setdefault(camera, Watcher(camera, self.jobs.put, lambda: self.jobs.unfinished_tasks))
            w.feed(img, ts or time.time())

    def _worker(self):
        while True:
            m = self.jobs.get()
            try:
                while not self.brain.ready():
                    time.sleep(1)
                self.busy = m["kind"]
                if m["kind"] == "import": self._import(m)
                elif m["kind"] == "photo": self._photo(m)
                else: self._remember(m)
            except Exception as e:
                if m["kind"] in ("import", "photo"):
                    self.imports[m["name"]]["error"] = str(e)
                print("could not process a picture:", e, file=sys.stderr)
            finally:
                self.busy = None
                self.jobs.task_done()

    def _remember(self, m):
        if m["kind"] != "change":
            d = self.brain.describe(m["after"])
            return self.store.add(m["ts"], m["camera"], m["kind"], d["summary"], d["items"], m["after"], taken_at=m.get("taken_at"))
        for x, y, w, h in m["boxes"]:
            cut = lambda img: img[y:y + h, x:x + w]
            old, new = self.brain.look_closely(cut(m["before"])), self.brain.look_closely(cut(m["after"]))
            before, after = cut(m["before"]), cut(m["after"])
            sure = lambda x, there, not_there: self.brain.shows(there, x) and not self.brain.shows(not_there, x)
            arrived = any(sure(x, after, before) for x in gone(new, old)[:3])
            # something new often hides what was behind it, so only then trust "taken away" when nothing arrived
            left = [] if arrived else [x for x in gone(old, new)[:3] if sure(x, before, after)]
            text = (old if left else new)["summary"].rstrip(".") + f". Place: {self.brain.spot(m['after'], before if left else after)}."
            self.store.add(m["ts"], m["camera"], "gone" if left else "change", text, old["items"] if left else new["items"],
                           m["after"], before if left else after, gone=left)

    def _import(self, m):
        job = self.imports[m["name"]]
        for at, img in video_moments(m["path"]):
            d = self.brain.describe(img)
            self.store.add(m["ts"] + at, m["title"], "video", d["summary"], d["items"], img, video=m["name"], at=at, taken_at=m["taken_at"])
            job["moments"] += 1; job["at"] = at
        job["story"] = self.story_of(m["name"])
        job["memory"] = next((r["id"] for r in self.store.moments(m["name"])), None)
        job["done"] = True

    def _photo(self, m):
        job = self.imports[m["name"]]
        job["memory"] = self._remember(m)
        job.update(story=self.store.get(job["memory"])["summary"], done=True)

    @staticmethod
    def origin(found, given):
        """Where and when a file was made. 'given' is the file's own date, which copying may have changed."""
        lat, lon, taken = found
        return taken or given, dict(lat=lat, lon=lon, place=origin.place(lat, lon) if lat is not None else None, dated=int(taken is not None))

    def add_photo(self, img, title, taken, found=(None, None, None)):
        taken, info = self.origin(found, taken)
        name = secrets.token_hex(6)
        self.imports[name] = dict(title=title, moments=0, at=0, length=1, done=False)
        self.jobs.put(dict(kind="photo", name=name, camera=title, after=img, ts=taken, taken_at=info))

    def story_of(self, video):
        """The description of a whole video: made once, then kept."""
        text = self.store.story(video)
        if not text:
            rows = self.store.moments(video)
            if len(rows) > 40:                           # long videos: 40 pictures spread over the whole length
                rows = [rows[round(i * (len(rows) - 1) / 39)] for i in range(40)]
            frames = [cv2.imread(str(self.store.dir / "pictures" / r["picture"])) for r in rows]
            frames = [f for f in frames if f is not None]
            text = self.store.story(video, self.brain.tell(frames)) if frames else "I couldn't see anything in this video."
        return text

    def add_video(self, name, title, taken):
        cap = cv2.VideoCapture(str(self.store.dir / "videos" / name))
        length = cap.get(cv2.CAP_PROP_FRAME_COUNT) / (cap.get(cv2.CAP_PROP_FPS) or 30); cap.release()
        self.imports[name] = dict(title=title, moments=0, at=0, length=length, done=False)
        try: found = origin.of_video(self.store.dir / "videos" / name)
        except (OSError, ValueError, struct.error): found = (None, None, None)
        taken, info = self.origin(found, taken)
        self.jobs.put(dict(kind="import", name=name, title=title, path=self.store.dir / "videos" / name, ts=taken, taken_at=info))

    def _cleaner(self):
        while True:                                      # imported videos stay until you delete them
            if self.keep_days:
                self.store.delete("ts < ? and kind not in ('video','photo')", (time.time() - self.keep_days * 86400,))
            time.sleep(3600)

    # ---- answering
    TIME = re.compile(r"(?i)[, ]*\b(at|around|about|after)? ?(\d+ ?min\w*( and)? ?)?(\d+ ?(seconds?|secs?)|\d+:\d\d)\b( (in|into|of)( the)? (video|recording|clip))?")

    def look_again(self, question, text, about, at):
        """Questions about one photo, one moment or one whole video. None: it is a question for the whole memory."""
        t, now = text.lower(), time.time()
        tell, clip, photo = (bool(re.search(p, t)) for p in (TELL, CLIP, PHOTO))
        r = self.store.get(about) if about else None
        place, when = re.search(WHERE, t) or r and re.search(WHERE_THIS, t), re.search(WHEN, t)
        if place or when:
            f = r or (self.store.latest("video") if clip else self.store.latest("photo") if photo else
                      max(filter(None, map(self.store.latest, ("photo", "video"))), key=lambda x: x["id"], default=None))
            if f: return self.where_from(question, f) if place else self.when_from(question, f)
            if clip or photo: return dict(question=question, answer="Add a photo or video first, then I can check.", found=False, memory=None)
        second, sure = asked_time(t)
        if r is None:                                    # nothing is open on the screen: find out what is meant
            if period(t) != (None, None):
                return None
            if re.search(NOW, t):
                live = max((w.latest for w in list(self.watchers.values()) if w.latest), key=lambda x: x[0], default=None)
                if live and now - live[0] < 15:
                    return dict(question=question, answer=self.brain.look(live[1], None), found=True, memory=None)
                return None
            if second is not None:
                r = self.store.latest("video")
                rows = self.store.moments(r["video"]) if r else []
                if not rows or (not sure and second > rows[-1]["at"] + 5):
                    return None
            elif tell and (clip or photo):
                r = self.store.latest("video" if clip else "photo")
                if r is None and photo and self.store.count():
                    return None                          # they mean a picture from the camera
                if r is None:
                    return dict(question=question, answer=f"I don't have a {'video' if clip else 'photo'} yet. Add one first.",
                                found=False, memory=None)
            else:
                return None
        if r["video"] and second is None and tell and clip:
            first = self.store.moments(r["video"])[0]
            return dict(question=question, answer=self.story_of(r["video"]), found=True, memory=self.card(first), whole=True)
        img = None
        if r["video"]:
            at = second if second is not None else r["at"] if at is None else at
            rows = self.store.moments(r["video"])
            r = min(rows, key=lambda x: abs(x["at"] - at))
            img = frame_at(self.store.dir / "videos" / r["video"], at)
        if img is None:
            img, at = cv2.imread(str(self.store.dir / "pictures" / r["picture"])), r["at"]
        if img is None:
            return dict(question=question, answer="I can't open that picture any more.", found=False, memory=None)
        # "What happens at 14 seconds?" is simply: describe this picture
        return dict(question=question, answer=self.brain.look(img, None if tell else self.TIME.sub("", question)), found=True,
                    memory=self.card(r, at), still=True)

    def where_from(self, question, r):
        """Only the position saved in the file: a guess from the picture could be badly wrong."""
        kind = "video" if r["video"] else "photo" if r["kind"] == "photo" else "camera picture"
        if r["lat"] is None:
            why = " The camera here doesn't record one." if kind == "camera picture" else " Apps such as WhatsApp remove it, so try the original file."
            text = f"This {kind} has no GPS location saved in it, so I can't tell where it was taken.{why}"
        else:
            near = r["place"] if r["place"].startswith("about") else "in or near " + r["place"]
            text = f"This {kind} was taken {near}. GPS: {origin.numbers(r['lat'], r['lon'])}."
        return dict(question=question, answer=text, found=r["lat"] is not None, memory=self.card(r), still=True)

    def when_from(self, question, r):
        kind, day = "video" if r["video"] else "photo" if r["kind"] == "photo" else "picture", datetime.fromtimestamp(r["ts"] - (r["at"] or 0))
        date = f"{day:%A} {day.day} {day:%B %Y} at {day:%H:%M}"
        text = (f"This {kind} was taken on {date}." if r["dated"] or kind == "picture" else
                f"This {kind} has no date saved inside it. The file itself is dated {date}, which may only be when it was copied.")
        return dict(question=question, answer=text, found=True, memory=self.card(r), still=True)

    def ask(self, question, about=None, at=None):
        question = question.strip()[:300]
        a = self.look_again(question, question, about, at)
        if a: return a
        q = self.brain.ask(f'Question to a camera memory: "{question}"\nenglish: the question in English. asks_where_a_thing_is: '
                           "true if someone is looking for an object. thing: the main object or person asked about, as one or two "
                           "English words, or empty. other_names: other common names for exactly that thing.", schema=self.TERMS, tokens=140)
        if not question.isascii():                       # asked in another language: try again in English
            a = self.look_again(question, q["english"], about, at)
            if a: return a
        start, end = period(question + " " + q["english"])
        if q["asks_where_a_thing_is"] and nouns(q["thing"]) - STOP - VAGUE and not re.match(r"\W*(what|who|when|how|why)\b", q["english"].lower()):
            return self.find(question, q, start, end)
        plain = [w for w in re.findall(r"[a-z]+", q["english"].lower()) if w not in STOP and w not in ("happen", "happened", "happening")]
        rows = self.store.search(plain, start, end) if plain else []
        if not rows and plain:
            rows = self.store.search(q["other_names"], start, end) if q["other_names"] else []
        if not rows and (not plain or start):
            rows = self.store.recent(10, start, end)
        if not rows:
            return dict(question=question, answer=self.nothing("that"), found=False, memory=None)
        rows = rows[:10]
        lines = "\n".join(f"id {r['id']} | {self.when(r)} | {r['camera']} | {self.story(r)}" for r in rows)
        a = self.brain.ask(
            f"It is {datetime.now():%A %d %B %Y, %H:%M}. These are memories from cameras, newest first:\n{lines}\n\n"
            f"Question: {question}\nAnswer in English, in one or two short sentences, using only these memories. "
            "If several different things fit, name them all. id: the memory that best shows the answer. found: false if the memories don't answer it; never guess.",
            schema=self.ANSWER, tokens=200)
        hit = next((r for r in rows if r["id"] == a["id"]), None)
        text = self.brain.tidy(dict(summary=a["answer"], items=[]))["summary"]
        ok = bool(a["found"] and hit)
        return dict(question=question, answer=text if ok else "I'm not sure. I couldn't find that in what I've seen.", found=ok,
                    memory=self.card(hit) if ok else None)

    def nothing(self, what):
        n = self.store.count()
        return (f"I haven't seen {what} yet. " + ("I have no memories so far. Start the camera or add a video." if not n else
                f"I have looked at {n} moment{'s' * (n != 1)} so far.") + (" I'm still looking at more." if self.jobs.unfinished_tasks else ""))

    def find(self, question, q, start, end):
        """'Where is my ...': decided by rules, not by the model, so it can't mix up two memories."""
        rows, seen, taken = self.store.recent(200000, start, end), None, None
        for names in ([q["thing"]], q["other_names"]):
            for r in rows:                               # newest first
                if any(mentions(r["gone"], n) for n in names):
                    taken = r; break
                if any(mentions(r["items"] + ". " + r["summary"], n) for n in names):
                    seen = r; break
            if seen or taken: break
        thing = q["thing"].lower()
        if not (seen or taken):
            answer = self.nothing(f"the {thing}")
        elif taken:
            answer = f"Something changed {self.when(taken)}: the {thing} disappeared from view, with no sighting since. Before that: {self.place(taken, q)}"
        else:
            answer = f"I last saw the {thing} {self.when(seen)}. {self.place(seen, q)}"
        r = taken or seen
        return dict(question=question, answer=answer, found=bool(r), memory=self.card(r) if r else None)

    @staticmethod
    def place(r, q):
        """The sentences that are about the thing, or a pointer to the picture."""
        parts = re.split(r"(?<=[.!?])\s+", r["summary"])
        parts = [p for p in parts if any(mentions(p, n) for n in [q["thing"], *q["other_names"]])]
        if not parts:
            return f"It's in this picture from {r['camera']}."
        text = re.sub(r"(?i)^(the|this) (close-up|picture|image)( \d)? (shows|is of|is)\s*", "", parts[0]).strip()
        where = re.search(r"Place: (.+?)\.?$", r["summary"])
        return text[:1].upper() + text[1:] + (f" That is {where[1]}." if where and "Place:" not in text else "")

    @staticmethod
    def story(r):
        return (f"Taken away: {r['gone']}. Before that: " if r["gone"] else "") + r["summary"] + (f" Taken in {r['place']}." if r["place"] else "")

    @staticmethod
    def when(r):
        t = datetime.fromtimestamp(r["ts"])
        if r["kind"] == "photo":
            return f"in the photo {r['camera']}"
        if r["video"]:
            return f"{int(r['at'] // 60)}:{int(r['at'] % 60):02d} into the video"
        days = (datetime.now().date() - t.date()).days
        return ("today" if days == 0 else "yesterday" if days == 1 else f"{t:%A %d %B}") + f" at {t:%H:%M}"

    def card(self, r, at=None):
        if at is not None: r = dict(r, at=at)            # a moment between two saved ones
        t = datetime.fromtimestamp(r["ts"])
        day = r["camera"] if r["video"] else "Photos" if r["kind"] == "photo" else self.when(r).split(" at ")[0].capitalize()
        return dict(id=r["id"], when=self.when(r), day=day, time=self.when(r).split(" into")[0] if r["video"] else f"{t:%H:%M}", camera=r["camera"], kind=r["kind"], summary=self.story(r), items=r["items"],
                    picture="/pictures/" + r["picture"], closeup=r["closeup"] and "/pictures/" + r["closeup"],
                    video=r["video"] and f"/videos/{r['video']}", at=r["at"],
                    lat=r["lat"], lon=r["lon"], place=r["place"], gps=origin.numbers(r["lat"], r["lon"]) if r["lat"] is not None else None)

    def status(self):
        for name, i in list(self.imports.items()):       # forget news about something that was deleted
            if i["done"] and not self.store.get(i["memory"]): self.imports.pop(name, None)
        return dict(ready=self.brain.ready(), waiting=self.jobs.unfinished_tasks, keep_days=self.keep_days,
                    cameras=list(self.watchers), imports=[dict(i, memory=self.card(self.store.get(i["memory"])) if i["done"] else None) for i in self.imports.values()],
                    memories=[self.card(r) for r in self.store.recent(24)])


def watch_stream(app, name, url):
    """Home cameras (RTSP) and webcams by number."""
    while True:
        cap = cv2.VideoCapture(int(url) if url.isdigit() else url)
        last = 0
        while cap.grab():
            if time.time() - last >= 1:
                ok, img = cap.retrieve()
                if ok: app.frame(name, img)
                last = time.time()
        cap.release()
        print(f"camera {name}: no picture, trying again in 10 seconds", file=sys.stderr)
        time.sleep(10)


# ---------------------------------------------------------------- the local web page
class Web(BaseHTTPRequestHandler):
    app, port, protocol_version = None, 0, "HTTP/1.1"
    TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".jpg": "image/jpeg",
             ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4", ".webm": "video/webm", ".png": "image/png",
             ".webmanifest": "application/manifest+json", ".crt": "application/x-x509-ca-cert"}
    phone = None

    def log_message(self, *a): pass

    def allowed(self):
        """Only this app's own page may talk to us: blocks other websites open in the same browser."""
        hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        origin = self.headers.get("Origin")
        return (self.headers.get("Host") in hosts and (origin is None or urlparse(origin).netloc in hosts)
                and self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none"))

    def reply(self, code, body=b"", kind="application/json", extra=()):
        if not isinstance(body, bytes): body = json.dumps(body).encode()
        self.send_response(code)
        for k, v in [("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy",
                      "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; frame-ancestors 'none'"), *extra]:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)

    def do_GET(self):
        if not self.allowed(): return self.reply(403, {"error": "not allowed"})
        path = urlparse(self.path).path
        if path == "/api/status": return self.reply(200, self.app.status())
        if path == "/api/phone" and self.phone: return self.reply(200, self.phone.info())
        if path == "/": path = "/index.html"
        m = re.fullmatch(r"/(pictures|videos)/([\w-]+\.\w+)", path)
        f = self.app.store.dir / m[1] / m[2] if m else HERE / "web" / path[1:] if re.fullmatch(r"/[\w-]+\.(html|js|css|png|webmanifest)", path) else None
        if not f or not f.is_file(): return self.reply(404, {"error": "not found"})
        self.send_file(f)

    def send_file(self, f):
        size, kind = f.stat().st_size, self.TYPES.get(f.suffix.lower(), "application/octet-stream")
        r = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if not r or int(r[1]) >= size:
            return self.reply(200, f.read_bytes(), kind, [("Accept-Ranges", "bytes")]) if size < 5e7 else self.part(f, 0, size, kind)
        self.part(f, int(r[1]), size, kind, int(r[2]) if r[2] else None)

    def part(self, f, a, size, kind, b=None):
        b = min(b if b is not None else size - 1, a + 4_000_000 - 1, size - 1)
        with open(f, "rb") as h:
            h.seek(a); data = h.read(b - a + 1)
        self.reply(206, data, kind, [("Accept-Ranges", "bytes"), ("Content-Range", f"bytes {a}-{b}/{size}")])

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        url = urlparse(self.path); arg = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not self.allowed() or length > (8e9 if url.path == "/api/video" else 3e7):
            self.close_connection = True
            return self.reply(403, {"error": "not allowed"})
        try:
            if url.path == "/api/video": return self.video(length, arg)
            body = self.rfile.read(length)
            if url.path == "/api/frame":
                img = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR) if body else None
                if img is None: return self.reply(400, {"error": "not a picture"})
                self.app.frame(self.camera(arg.get("camera", "Camera"))[:40], img)
                return self.reply(200, {})
            if url.path == "/api/ask":
                q = json.loads(body)
                return self.reply(200, self.app.ask(str(q["question"]), *self.focus(q)))
            if url.path == "/api/photo":
                img = read_photo(body, self.app.store.dir)
                if img is None: return self.reply(400, {"error": "Please choose a JPEG, PNG, WebP or HEIC photo."})
                self.app.add_photo(img, Path(arg.get("name", "photo")).name[:80], float(arg.get("taken", time.time() * 1000)) / 1000,
                                   origin.of_photo(body))
                return self.reply(200, {})
            if url.path == "/api/voice":
                heard = self.app.ears.hear(body)
                if arg.get("wake"):                      # hands-free: only react to "hey ..."
                    m = re.match(r"\W*(?:hey|hay|hei|हे|हेलो|hello)\b[\s,.!]*(?:app|memory|last seen)?[\s,.!]*(.+)", heard, re.I | re.S)
                    if not m: return self.reply(200, dict(ignored=True))
                    heard = m[1]
                if not heard: return self.reply(200, dict(question="", answer="Sorry, I didn't hear a question.", found=False, memory=None))
                return self.reply(200, self.app.ask(heard, *self.focus(arg)))
            if url.path == "/api/phone" and self.phone:
                q = json.loads(body); do = q["do"]
                try:
                    if do == "on": self.phone.turn_on(); self.phone.new_code()
                    elif do == "off": self.phone.turn_off()
                    elif do == "forget": self.phone.forget(str(q["id"]))
                except (OSError, subprocess.SubprocessError) as e:
                    return self.reply(503, {"error": f"I couldn't switch on phone use: {e}"})
                return self.reply(200, self.phone.info())
            if url.path == "/api/delete":
                i = json.loads(body)
                n = self.app.store.delete() if i.get("all") is True else self.app.store.delete("id=?", (int(i["id"]),))
                return self.reply(200, dict(deleted=n))
            self.reply(404, {"error": "not found"})
        except (ValueError, KeyError) as e:
            self.reply(400, {"error": str(e)})
        except EngineError as e:
            self.reply(503, {"error": str(e)})

    def camera(self, name): return name

    @staticmethod
    def focus(q):
        """The memory, and the second of its video, that the person is looking at while asking."""
        about, at = q.get("about"), q.get("at")
        return int(about) if about else None, max(0.0, float(at)) if at not in (None, "") else None

    def video(self, length, arg):
        title = Path(arg.get("name", "video.mp4")).name[:80]
        ext = Path(title).suffix.lower()
        if ext not in (".mp4", ".mov", ".m4v", ".webm") or not length:
            self.close_connection = True
            return self.reply(400, {"error": "Please choose an MP4, MOV, M4V or WebM video."})
        name = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}{ext}"
        path = self.app.store.dir / "videos" / name
        with open(path, "wb") as f:
            while length:
                chunk = self.rfile.read(min(length, 1 << 20))
                if not chunk: break
                f.write(chunk); length -= len(chunk)
        cap = cv2.VideoCapture(str(path)); ok = not length and cap.grab(); cap.release()
        if not ok:
            path.unlink()
            print(f"could not read the video {title}", file=sys.stderr)
            return self.reply(400, {"error": "That video could not be read."})
        print(f"video added: {title}", flush=True)
        self.app.add_video(name, title, float(arg.get("taken", time.time() * 1000)) / 1000)
        self.reply(200, dict(name=name))


class PhoneWeb(Web):
    """The same page for phones: encrypted, and only for paired ones. 'pairing' is the phone.Phone in use."""
    pairing = None
    OPEN = {"/pair.html", "/pair.js", "/style.css", "/icon.png", "/app.webmanifest"}      # nothing private in these

    def device(self):
        m = re.search(r"(?:^|;\s*)lastseen=([\w-]+)", self.headers.get("Cookie", ""))
        return self.pairing.device(m[1]) if m else None

    def ours(self):
        hosts, origin = self.pairing.hosts(), self.headers.get("Origin")
        return self.headers.get("Host", "").lower() in hosts and (origin is None or urlparse(origin).netloc.lower() in hosts)

    def camera(self, name): return f"{self.device()['name']} {name}"

    def do_GET(self):
        path = urlparse(self.path).path
        if not self.ours(): return self.reply(403, {"error": "not allowed"})
        if path == "/last-seen.crt": return self.send_file(self.pairing.dir / "last-seen.crt")
        if path in self.OPEN: return self.send_file(HERE / "web" / path[1:])
        if not self.device():
            return self.send_file(HERE / "web" / "pair.html") if path == "/" else self.reply(401, {"error": "Pair this phone first."})
        if path == "/": return self.send_file(HERE / "web" / "index.html")
        super().do_GET()

    def do_POST(self):
        path, length = urlparse(self.path).path, int(self.headers.get("Content-Length") or 0)
        if self.ours() and path == "/api/pair" and length < 1000:
            try: token = self.pairing.pair(json.loads(self.rfile.read(length))["code"], self.headers.get("User-Agent", ""))
            except (ValueError, KeyError, TypeError): token = None
            if not token: return self.reply(403, {"error": "That code isn't right, or it's too old. Get a new one on your Mac."})
            return self.reply(200, {}, extra=[("Set-Cookie", f"lastseen={token}; Max-Age=31536000; Path=/; Secure; HttpOnly; SameSite=Strict")])
        if not self.ours() or not self.device():
            self.close_connection = True
            return self.reply(401, {"error": "Pair this phone first."})
        super().do_POST()

    def allowed(self):
        return self.ours() and self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none") and self.device() is not None


def main():
    p = argparse.ArgumentParser(description="Last Seen: a private camera memory you can ask questions.")
    p.add_argument("--data", default=HERE / "data", help="where pictures and memories are kept")
    p.add_argument("--models", default=HERE / "models")
    p.add_argument("--engine", default=HERE / "engine", help="folder with llama-server")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--phone-port", type=int, default=8766, help="used only after you switch on phone use")
    p.add_argument("--keep-days", type=float, default=7, help="delete camera memories after this many days (0 = never)")
    p.add_argument("--camera", action="append", default=[], metavar="NAME=RTSP_URL", help="a home camera; can be repeated")
    a = p.parse_args()
    try:                                                 # first, so that a second copy stops before loading the AI
        web = ThreadingHTTPServer(("127.0.0.1", a.port), Web); web.daemon_threads = True
    except OSError:
        sys.exit(f"Last Seen is already running at http://localhost:{a.port}. Stop that one first with Ctrl+C in its window.")
    store = Store(a.data)
    brain = Brain(a.engine, a.models, store.dir / "engine.log")
    try:
        app = App(store, brain, Ears(a.models), a.keep_days)
        for c in a.camera:
            name, _, url = c.partition("=")
            threading.Thread(target=watch_stream, args=(app, name, url), daemon=True).start()
        Web.app, Web.port = app, a.port
        Web.phone = PhoneWeb.pairing = phone.Phone(store.dir, PhoneWeb, a.phone_port)
        PhoneWeb.phone, PhoneWeb.port = None, a.phone_port       # phones can't change who is paired
        if Web.phone.saved["on"]:
            try: Web.phone.turn_on(); print(f"Phones can connect at {Web.phone.info()['url']}", flush=True)
            except (OSError, subprocess.SubprocessError) as e: print(f"Phone use could not start: {e}", flush=True)
        print(f"Last Seen is running. Open http://localhost:{a.port} in Chrome. Press Ctrl+C to stop.", flush=True)
        web.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        brain.stop()


if __name__ == "__main__":
    import signal
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    main()
