#!/usr/bin/env python3
"""Last Seen: a private camera memory you can ask questions.

  camera frame -> notice a change -> describe it (local vision model) -> save picture + words
  question (typed or spoken) -> search the memories -> answer + the picture from that moment

Everything runs on this computer. The web page is only reachable from this computer.
"""
import argparse, json, os, re, secrets, socket, sqlite3, subprocess, sys, threading, time, urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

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
          create virtual table if not exists words using fts5(summary, items, tokenize='porter');""")

    def add(self, ts, camera, kind, summary, items, picture, closeup=None, video=None, at=None, gone=()):
        stem = datetime.fromtimestamp(ts).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        names = [None, None]
        for i, img in enumerate((picture, closeup)):
            if img is not None:
                names[i] = f"{stem}{'-close' if i else ''}.jpg"
                cv2.imwrite(str(self.dir / "pictures" / names[i]), img, [cv2.IMWRITE_JPEG_QUALITY, 82])
        with self.lock, self.db:
            cur = self.db.execute("insert into memory(ts,camera,kind,summary,items,gone,picture,closeup,video,at) "
                                  "values(?,?,?,?,?,?,?,?,?,?)",
                                  (ts, camera, kind, summary, ", ".join(items), ", ".join(gone), *names, video, at))
            self.db.execute("insert into words(rowid,summary,items) values(?,?,?)", (cur.lastrowid, summary, ", ".join([*items, *gone])))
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
    ACTIVITY_GAP = 60     # seconds between pictures of ongoing activity

    def __init__(self, name, emit):
        self.name, self.emit = name, emit
        self.prev = self.ref = self.ref_full = self.age = None
        self.moving, self.last_activity = 0, 0

    def _small(self, frame):
        g = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (self.W, self.H), interpolation=cv2.INTER_AREA)
        return cv2.GaussianBlur(g, (3, 3), 0).astype(np.float32)

    def _changed(self, a, b):
        d = a - b
        return (np.abs(d - np.median(d)) > self.PIXEL)   # ignore the whole room getting brighter or darker

    def feed(self, frame, ts):
        small = self._small(frame)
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
        if self.moving >= 2 and ts - self.last_activity >= self.ACTIVITY_GAP:
            self.last_activity = ts
            self.emit(dict(kind="activity", ts=ts, camera=self.name, after=frame))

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


# ---------------------------------------------------------------- the AI models
def fit(img, side):
    k = side / max(img.shape[:2])
    return cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img


class Brain:
    """Talks to a llama.cpp server that only this computer can reach."""
    LOOK = {"type": "object", "required": ["summary", "items"], "properties": {
        "summary": {"type": "string", "maxLength": 300},
        "items": {"type": "array", "maxItems": 14, "items": {"type": "string", "maxLength": 50}}}}

    def __init__(self, engine, models):
        self.key = secrets.token_hex(16)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]
        log = open(HERE / "engine.log", "w")
        env = dict(os.environ, LLAMA_API_KEY=self.key)
        self.proc = subprocess.Popen([str(Path(engine) / "llama-server"), "-m", str(Path(models) / MODEL),
            "--mmproj", str(Path(models) / MMPROJ), "--host", "127.0.0.1", "--port", str(self.port),
            "-c", "6144", "-np", "1", "-ngl", "99"], stdout=log, stderr=log, env=env)
        self.lock = threading.Lock()

    def ready(self):
        if self.proc.poll() is not None:
            raise RuntimeError("The AI engine stopped. See engine.log.")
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
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "Authorization": "Bearer " + self.key})
        with self.lock:
            text = json.load(urllib.request.urlopen(req, timeout=180))["choices"][0]["message"]["content"]
        return json.loads(text) if schema else text.strip()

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
        return self.tidy(self.ask("Describe this picture for a memory diary. summary: one or two short sentences saying what is "
                        "where, and what any person is doing. items: every object you can see, including small ones such as "
                        "keys, phones, glasses, wallets and cups. Only name things you clearly see.", [fit(img, 960)], self.LOOK))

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


class Ears:
    """Speech to text with whisper.cpp. Other languages are translated to English."""
    def __init__(self, models):
        self.path, self.model, self.lock = str(Path(models) / WHISPER), None, threading.Lock()

    def _run(self, pcm):
        with self.lock:
            if self.model is None:
                from pywhispercpp.model import Model
                self.model = Model(self.path, print_progress=False, print_realtime=False, redirect_whispercpp_logs_to=None)
            return " ".join(s.text for s in self.model.transcribe(pcm, language="auto", translate=True))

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
        for work in (self._worker, self._cleaner, *([ears.warm_up] if ears else [])):
            threading.Thread(target=work, daemon=True).start()

    # ---- seeing
    def frame(self, camera, img, ts=None):
        with self.lock:
            w = self.watchers.setdefault(camera, Watcher(camera, self._moment))
            w.feed(img, ts or time.time())

    def _moment(self, m):
        if m["kind"] == "activity" and self.jobs.qsize() > 20:
            return                                       # falling behind: keep the changes, skip the extras
        self.jobs.put(m)

    def _worker(self):
        while True:
            m = self.jobs.get()
            try:
                while not self.brain.ready():
                    time.sleep(1)
                self.busy = m["kind"]
                self._import(m) if m["kind"] == "import" else self._remember(m)
            except Exception as e:
                print("could not process a picture:", e, file=sys.stderr)
            finally:
                self.busy = None
                self.jobs.task_done()

    def _remember(self, m):
        if m["kind"] != "change":
            d = self.brain.describe(m["after"])
            self.store.add(m["ts"], m["camera"], m["kind"], d["summary"], d["items"], m["after"])
            return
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
            self.store.add(m["ts"] + at, m["title"], "video", d["summary"], d["items"], img, video=m["name"], at=at)
            job["moments"] += 1; job["at"] = at
        job["done"] = True

    def add_video(self, name, title, taken):
        self.imports[name] = dict(title=title, moments=0, at=0, done=False)
        self.jobs.put(dict(kind="import", name=name, title=title, path=self.store.dir / "videos" / name, ts=taken))

    def _cleaner(self):
        while True:                                      # imported videos stay until you delete them
            if self.keep_days:
                self.store.delete("ts < ? and kind != 'video'", (time.time() - self.keep_days * 86400,))
            time.sleep(3600)

    # ---- answering
    def ask(self, question):
        question = question.strip()[:300]
        q = self.brain.ask(f'Question to a camera memory: "{question}"\nenglish: the question in English. asks_where_a_thing_is: '
                           "true if someone is looking for an object. thing: the main object or person asked about, as one or two "
                           "English words, or empty. other_names: other common names for exactly that thing.", schema=self.TERMS, tokens=140)
        start, end = period(question + " " + q["english"])
        if q["asks_where_a_thing_is"] and nouns(q["thing"]) - STOP:
            return self.find(question, q, start, end)
        plain = [w for w in re.findall(r"[a-z]+", q["english"].lower()) if w not in STOP and w not in ("happen", "happened", "happening")]
        rows = self.store.search(plain, start, end) if plain else []
        if not rows and plain:
            rows = self.store.search(q["other_names"], start, end) if q["other_names"] else []
        if not rows and (not plain or start):
            rows = self.store.recent(10, start, end)
        if not rows:
            return dict(question=question, answer="I haven't seen that yet.", found=False, memory=None)
        rows = rows[:10]
        lines = "\n".join(f"id {r['id']} | {self.when(r)} | {r['camera']} | {self.story(r)}" for r in rows)
        a = self.brain.ask(
            f"It is {datetime.now():%A %d %B %Y, %H:%M}. These are memories from cameras, newest first:\n{lines}\n\n"
            f"Question: {question}\nAnswer in English, in one or two short sentences, using only these memories. "
            "id: the memory that best shows the answer. found: false if the memories don't answer it; never guess.",
            schema=self.ANSWER, tokens=200)
        hit = next((r for r in rows if r["id"] == a["id"]), None)
        text = self.brain.tidy(dict(summary=a["answer"], items=[]))["summary"]
        ok = bool(a["found"] and hit)
        return dict(question=question, answer=text if ok else "I'm not sure. I couldn't find that in what I've seen.", found=ok,
                    memory=self.card(hit) if ok else None)

    def find(self, question, q, start, end):
        """'Where is my ...': decided by rules, not by the model, so it can't mix up two memories."""
        rows, seen, taken = self.store.recent(5000, start, end), None, None
        for names in ([q["thing"]], q["other_names"]):
            for r in rows:                               # newest first
                if any(mentions(r["gone"], n) for n in names):
                    taken = r; break
                if any(mentions(r["items"] + ". " + r["summary"], n) for n in names):
                    seen = r; break
            if seen or taken: break
        thing = q["thing"].lower()
        if not (seen or taken):
            answer = f"I haven't seen the {thing} yet."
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
        return (f"Taken away: {r['gone']}. Before that: " if r["gone"] else "") + r["summary"]

    @staticmethod
    def when(r):
        t = datetime.fromtimestamp(r["ts"])
        if r["video"]:
            return f"{int(r['at'] // 60)}:{int(r['at'] % 60):02d} into the video"
        days = (datetime.now().date() - t.date()).days
        return ("today" if days == 0 else "yesterday" if days == 1 else f"{t:%A %d %B}") + f" at {t:%H:%M}"

    def card(self, r):
        return dict(id=r["id"], when=self.when(r), camera=r["camera"], kind=r["kind"], summary=self.story(r), items=r["items"],
                    picture="/pictures/" + r["picture"], closeup=r["closeup"] and "/pictures/" + r["closeup"],
                    video=r["video"] and f"/videos/{r['video']}", at=r["at"])

    def status(self):
        return dict(ready=self.brain.ready(), waiting=self.jobs.qsize() + bool(self.busy), keep_days=self.keep_days,
                    cameras=list(self.watchers), imports=list(self.imports.values()),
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
             ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4", ".webm": "video/webm"}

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
        if path == "/": path = "/index.html"
        m = re.fullmatch(r"/(pictures|videos)/([\w-]+\.\w+)", path)
        f = self.app.store.dir / m[1] / m[2] if m else HERE / "web" / path[1:] if re.fullmatch(r"/[\w-]+\.(html|js|css)", path) else None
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
                self.app.frame(arg.get("camera", "Camera")[:40], img)
                return self.reply(200, {})
            if url.path == "/api/ask":
                return self.reply(200, self.app.ask(json.loads(body)["question"]))
            if url.path == "/api/voice":
                heard = self.app.ears.hear(body)
                if arg.get("wake"):                      # hands-free: only react to "hey ..."
                    m = re.match(r"\W*(?:hey|hay|hei|हे|हेलो|hello)\b[\s,.!]*(?:app|memory|last seen)?[\s,.!]*(.+)", heard, re.I | re.S)
                    if not m: return self.reply(200, dict(ignored=True))
                    heard = m[1]
                if not heard: return self.reply(200, dict(question="", answer="Sorry, I didn't hear a question.", found=False, memory=None))
                return self.reply(200, self.app.ask(heard))
            if url.path == "/api/delete":
                i = json.loads(body)
                n = self.app.store.delete() if i.get("all") is True else self.app.store.delete("id=?", (int(i["id"]),))
                return self.reply(200, dict(deleted=n))
            self.reply(404, {"error": "not found"})
        except (ValueError, KeyError) as e:
            self.reply(400, {"error": str(e)})
        except OSError as e:
            self.reply(503, {"error": f"The AI engine isn't ready: {e}"})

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
            return self.reply(400, {"error": "That video could not be read."})
        self.app.add_video(name, title, float(arg.get("taken", time.time() * 1000)) / 1000)
        self.reply(200, dict(name=name))


def main():
    p = argparse.ArgumentParser(description="Last Seen: a private camera memory you can ask questions.")
    p.add_argument("--data", default=HERE / "data", help="where pictures and memories are kept")
    p.add_argument("--models", default=HERE / "models")
    p.add_argument("--engine", default=HERE / "engine", help="folder with llama-server")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--keep-days", type=float, default=7, help="delete camera memories after this many days (0 = never)")
    p.add_argument("--camera", action="append", default=[], metavar="NAME=RTSP_URL", help="a home camera; can be repeated")
    a = p.parse_args()
    brain = Brain(a.engine, a.models)
    try:
        app = App(Store(a.data), brain, Ears(a.models), a.keep_days)
        for c in a.camera:
            name, _, url = c.partition("=")
            threading.Thread(target=watch_stream, args=(app, name, url), daemon=True).start()
        Web.app, Web.port = app, a.port
        web = ThreadingHTTPServer(("127.0.0.1", a.port), Web); web.daemon_threads = True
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
