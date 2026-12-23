"""Fast tests that need no AI model.  Run: PYTHONPATH=libs python3 -m unittest discover tests"""
import sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server as s, origin, struct, phone, ssl, json, http.client, socket

PIC = np.zeros((72, 128, 3), np.uint8)

class FakeBrain:
    thing, other, where = "key", [], True
    def ready(self): return True
    def ask(self, prompt, images=(), schema=None, tokens=0):
        return dict(english="", asks_where_a_thing_is=self.where, thing=self.thing, other_names=self.other)

def room(*boxes):
    f = np.full((720, 1280, 3), 120, np.uint8)
    for x, y, c in boxes: f[y:y + 60, x:x + 60] = c
    return f

class Watching(unittest.TestCase):
    def run_frames(self, frames):
        seen = []; w = s.Watcher("cam", seen.append)
        for i, f in enumerate(frames): w.feed(f, 1000 + i)
        return seen
    def test_still_room_is_remembered_once(self):
        rng = np.random.default_rng(0)
        noisy = [np.clip(room().astype(int) + rng.integers(-6, 7, (720, 1280, 1)), 0, 255).astype(np.uint8) for _ in range(20)]
        self.assertEqual([e["kind"] for e in self.run_frames(noisy)], ["start"])
    def test_small_object_placed_then_taken(self):
        key = room((600, 400, 250))
        ev = self.run_frames([room()] * 5 + [key] * 8 + [room()] * 8)
        self.assertEqual([e["kind"] for e in ev], ["start", "change", "change"])
        x, y, w, h = ev[1]["boxes"][0]
        self.assertTrue(x <= 600 and y <= 400 and x + w >= 660 and y + h >= 460)
        self.assertEqual(ev[2]["before"][430, 630, 0], 250)      # the earlier view still shows it
    def test_passing_hand_is_not_a_change(self):
        ev = self.run_frames([room()] * 5 + [room((1200 - 90 * i, 300, 20)) for i in range(12)] + [room()] * 6)
        self.assertNotIn("change", [e["kind"] for e in ev])
    def test_constant_movement_is_looked_at_often(self):
        ev = self.run_frames([room()] + [room((100 + 80 * (i % 8), 300, 20)) for i in range(30)])
        self.assertGreaterEqual([e["kind"] for e in ev].count("activity"), 5)
    def test_waits_when_the_computer_is_behind(self):
        seen, load = [], [9]; w = s.Watcher("cam", seen.append, lambda: load[0]); key = room((600, 400, 250))
        for i, f in enumerate([room()] * 3 + [key] * 8): w.feed(f, 1000 + i)
        self.assertEqual([e["kind"] for e in seen], ["start"])
        load[0] = 0; w.feed(key, 1020); self.assertIn("change", [e["kind"] for e in seen])     # nothing was lost
    def test_lights_dimming_is_not_a_change(self):
        ev = self.run_frames([np.full((720, 1280, 3), 160 - 5 * min(i, 16), np.uint8) for i in range(25)])
        self.assertEqual([e["kind"] for e in ev], ["start"])

class Remembering(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.store = s.Store(self.tmp.name)
        self.brain = FakeBrain(); self.app = s.App(self.store, self.brain, None, 0); self.now = time.time()
    def tearDown(self): self.tmp.cleanup()
    def add(self, ago, text, items, gone=(), kind="change"):
        return self.store.add(self.now - ago, "Hall", kind, text, items, PIC, PIC, gone=gone)
    def test_newest_sighting_wins(self):
        self.add(900, "A key on the sofa.", ["key"]); new = self.add(60, "A key on the table.", ["key"]); self.add(10, "A cup.", ["cup"])
        a = self.app.ask("where is my key"); self.assertEqual(a["memory"]["id"], new); self.assertIn("table", a["answer"])
    def test_taken_away_is_reported(self):
        self.add(900, "A key on the table.", ["key"]); g = self.add(60, "A key on the table.", ["key"], ["yellow key"], "gone")
        a = self.app.ask("where is my key"); self.assertEqual(a["memory"]["id"], g); self.assertIn("disappeared", a["answer"])
    def test_seen_again_after_taken(self):
        self.add(900, "A key on the table.", ["key"], ["key"], "gone"); n = self.add(60, "A key on the shelf.", ["key"])
        self.assertEqual(self.app.ask("key?")["memory"]["id"], n)
    def test_never_seen(self):
        self.add(60, "A monkey toy.", ["monkey"]); a = self.app.ask("where is my key"); self.assertFalse(a["found"]); self.assertIsNone(a["memory"])
    def test_what_questions_are_not_treated_as_where(self):
        self.add(60, "A person holding a key.", ["key"]); self.brain.thing = "object"; calls = []
        real = self.brain.ask; self.brain.ask = lambda p, *a, **k: calls.append(p) or (real(p) if len(calls) == 1 else dict(found=True, id=1, answer="A key."))
        self.brain.tidy = s.Brain.tidy
        self.assertEqual(self.app.ask("What was the person holding?")["answer"], "A key.")
    def test_word_matching(self):
        for text, name, want in [("a smartphone", "phone", True), ("monkey", "key", False), ("two keys", "key", True), ("reading glasses", "glasses", True), ("a glass of water", "glasses", False), ("a box", "boxes", True), ("", "key", False)]:
            self.assertEqual(s.mentions(text, name), want, (text, name))
    def test_times_in_a_question(self):
        for text, want in [("what happens at 14 seconds", (14, True)), ("at 1 minute and 5 seconds", (65, True)), ("what is at 1:05 in the video", (65, True)), ("what happened at 15:35", (935, False)),
                           ("at 3:35 pm", (None, False)), ("the last 30 seconds", (None, False)), ("20 seconds ago", (None, False)), ("where are my keys", (None, False))]:
            self.assertEqual(s.asked_time(text), want, text)
    def test_simple_wording(self):
        for a, b in [("Hey, where did I put my glasses?", "Where are the glasses?"), ("where have I kept my phone", "Where is the phone?"), ("What is on my table?", "What is on the table?")]: self.assertEqual(s.plainly(a), b)
    def look(self, question, about=None, at=None):
        self.brain.look = lambda img, q: "looked"; self.brain.tell = lambda frames: f"story of {len(frames)}"
        return self.app.look_again(question, question, about, at)
    def test_questions_about_a_photo_a_moment_or_a_whole_video(self):
        self.assertIn("don't have a video", self.look("Describe the video")["answer"])
        cam = self.add(50, "A cup.", ["cup"])
        photo = self.store.add(self.now, "a.jpg", "photo", "A dog.", ["dog"], PIC)
        for at in (2, 5, 8): self.store.add(self.now + at, "v.mp4", "video", "A room.", ["room"], PIC, video="v.mp4", at=at)
        self.assertEqual(self.look("Describe the video")["answer"], "story of 3")
        self.assertEqual(self.look("What is in the photo?")["memory"]["id"], photo)
        self.assertEqual(self.look("Is it red?", cam)["memory"]["id"], cam)
        self.assertEqual(self.look("What is happening at 6 seconds?")["memory"]["at"], 5)      # no video file: nearest picture
        real, s.frame_at = s.frame_at, lambda path, t: PIC; self.addCleanup(setattr, s, "frame_at", real)
        a = self.look("What is happening at 6 seconds?"); self.assertEqual((a["answer"], a["memory"]["at"]), ("looked", 6))
        self.assertEqual(self.look("What is this?", 4, 7.5)["memory"]["at"], 7.5)
        for q in ("Where are my keys?", "Where are my keys now?", "What happened today?", "What happened at 15:35?", "What was I holding in the video?", "What happened to my keys in the video?"): self.assertIsNone(self.look(q), q)
    def test_what_do_you_see_now(self):
        self.assertIsNone(self.look("What do you see?")); self.app.frame("cam", room())
        self.assertEqual(self.look("What is happening around me right now?")["answer"], "looked")
    def test_photos_stay_and_stories_go_with_their_video(self):
        i = self.store.add(self.now, "v", "video", "A.", [], PIC, video="v.mp4", at=1); (self.store.dir / "videos" / "v.mp4").write_bytes(b"x")
        self.store.story("v.mp4", "Told."); self.assertEqual(self.store.story("v.mp4"), "Told."); self.store.delete("id=?", (i,)); self.assertIsNone(self.store.story("v.mp4"))
    def test_where_and_when_a_photo_was_taken(self):
        self.assertIn("Add a photo", self.look("Where was the photo taken?")["answer"])
        plain = self.store.add(self.now, "a.jpg", "photo", "A dog.", ["dog"], PIC); self.assertIn("no GPS", self.look("Where was this photo taken?")["answer"])
        self.assertIn("no date", self.look("When was this photo taken?")["answer"])
        ts, info = self.app.origin((48.8584, 2.2945, 1715934600), 5); self.assertEqual(ts, 1715934600)
        self.store.add(ts, "b.jpg", "photo", "A tower.", ["tower"], PIC, taken_at=info)
        for q in ("Where was the photo taken?", "where is photo from", "What is the latitude and longitude?", "Which city was this photo taken in?", "gps location of the picture"):
            a = self.look(q)["answer"]; self.assertIn("Paris", a, q); self.assertIn("48.85840° N, 2.29450° E", a)
        self.assertIn("17 May 2024", self.look("When was the photo taken?")["answer"]); self.assertIn("no GPS", self.look("Where is this?", plain)["answer"])
        for q in ("Where is my picture frame?", "Where are my keys?", "When did I take my medicine?"): self.assertIsNone(self.look(q), q)
        self.assertEqual(len(self.store.search(["paris"])), 1)
    def test_older_memories_still_open(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            db = sqlite3.connect(d + "/memory.db"); db.execute("create table memory(id integer primary key autoincrement, ts real, camera text, kind text, summary text, items text, gone text, picture text, closeup text, video text, at real)")
            db.execute("insert into memory values(1,5,'Hall','start','A key.','key','','x.jpg',null,null,null)"); db.commit(); db.close()
            self.assertIsNone(self.app.card(s.Store(d).get(1))["gps"])
    def test_photo_formats(self):
        for ext in (".jpg", ".png", ".webp"): self.assertEqual(s.read_photo(s.cv2.imencode(ext, room())[1].tobytes(), self.tmp.name).shape, (720, 1280, 3))
        self.assertIsNone(s.read_photo(b"not a photo", self.tmp.name)); self.assertIsNone(s.read_photo(b"", self.tmp.name))
    def test_delete_removes_pictures(self):
        i = self.add(1, "A key.", ["key"]); self.assertEqual(len(list((self.store.dir / "pictures").glob("[!.]*"))), 2)
        self.store.delete("id=?", (i,)); self.assertEqual(list((self.store.dir / "pictures").glob("[!.]*")), []); self.assertEqual(self.store.search(["key"]), [])
    def test_periods(self):
        now = datetime(2026, 12, 23, 15, 0); h = lambda t: tuple(datetime.fromtimestamp(x).strftime("%d %H") for x in s.period(t, now))
        self.assertEqual(h("what happened yesterday evening"), ("22 17", "22 22")); self.assertEqual(h("last 2 hours"), ("23 13", "23 15"))
        self.assertEqual(s.period("where are my keys", now), (None, None))

def exif(lat, lon, ns="N", ew="E", e="<", date=b"2024:05:17 09:30:00"):
    """The information part of a photo, as a phone writes it."""
    P = lambda f, *a: struct.pack(e + f, *a)
    dms = lambda v: P("6I", int(v), 1, int(v * 60 % 60), 1, round(v * 3600 % 60 * 1000), 1000)
    top = P("H", 2) + P("HHII", 0x8769, 4, 1, 38) + P("HHII", 0x8825, 4, 1, 56 + len(date) + 1) + P("I", 0)
    sub = P("H", 1) + P("HHII", 0x9003, 2, len(date) + 1, 56) + P("I", 0) + date + b"\0"
    g = 56 + len(date) + 1; d = g + 2 + 48 + 4
    gps = P("H", 4) + P("HHI", 1, 2, 2) + ns.encode() + b"\0\0\0" + P("HHII", 2, 5, 3, d) + P("HHI", 3, 2, 2) + ew.encode() + b"\0\0\0" + P("HHII", 4, 5, 3, d + 24) + P("I", 0)
    return b"Exif\0\0" + (b"II*\0" if e == "<" else b"MM\0*") + P("I", 8) + top + sub + gps + dms(lat) + dms(lon)

class Origin(unittest.TestCase):
    def test_gps_and_date_in_a_photo(self):
        for ns, ew, e, sy, sx in (("N", "E", "<", 1, 1), ("S", "W", ">", -1, -1)):
            lat, lon, taken = origin.of_photo(b"\xff\xd8junk" + exif(33.8568, 151.2153, ns, ew, e) + b"rest")
            self.assertAlmostEqual(lat, sy * 33.8568, 5); self.assertAlmostEqual(lon, sx * 151.2153, 5); self.assertEqual(datetime.fromtimestamp(taken), datetime(2024, 5, 17, 9, 30))
        self.assertEqual(origin.of_photo(exif(0, 0))[:2], (None, None))
        for bad in (b"", b"no info", exif(1, 2)[:60], b"Exif\0\0II*\0\xff\xff\xff\xff"): self.assertEqual(origin.of_photo(bad)[:2], (None, None))
    def test_gps_in_a_video(self):
        box = lambda kind, body: struct.pack(">I4s", len(body) + 8, kind) + body
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "v.mov"
            for tag in (b"\xa9xyz\0\x12\x15\xc7+27.9881+086.9250/", b"com.apple.quicktime.location.ISO6709 +27.9881+086.9250+8848.000/ 2024-05-17T09:30:00+0545"):
                f.write_bytes(box(b"ftyp", b"qt  ") + box(b"mdat", b"+11.1111+022.2222" * 9) + box(b"moov", tag)); self.assertEqual(origin.of_video(f)[:2], (27.9881, 86.925))
            self.assertEqual(origin.of_video(f)[2], 1715917500); f.write_bytes(box(b"mdat", b"x")); self.assertEqual(origin.of_video(f), (None, None, None))
    def test_place_names(self):
        for lat, lon, want in ((48.8584, 2.2945, "Paris"), (28.6129, 77.2295, "Delhi"), (-33.8568, 151.2153, "Sydney"), (12.9716, 77.5946, "Bengaluru"), (40.6892, -74.0445, "New York|Jersey City"), (35.6586, 139.7454, "Tokyo")):
            self.assertRegex(origin.place(lat, lon), want)
        self.assertIn("km from", origin.place(0, -30))

class Listening(unittest.TestCase):
    def test_broken_speech_model_is_replaced_and_never_reported_as_silence(self):
        class Fake:
            def __init__(self, ok): self.ok = ok
            def transcribe(self, *a, **k):
                if not self.ok: raise s.EngineError("couldn't listen")
                return [type("S", (), dict(text="hello"))]
        real, s.time.sleep = s.time.sleep, lambda n: None; self.addCleanup(setattr, s.time, "sleep", real)
        ears = s.Ears("."); made = [Fake(False), Fake(True)]; ears._load = lambda: made.pop(0)
        self.assertEqual(ears._run(None), "hello"); self.assertEqual(ears._run(None), "hello")
        ears = s.Ears("."); ears._load = lambda: Fake(False)
        with self.assertRaises(s.EngineError): ears._run(None)

class Privacy(unittest.TestCase):
    def test_only_our_own_page_is_answered(self):
        with tempfile.TemporaryDirectory() as d:
            s.Web.app = s.App(s.Store(d), FakeBrain(), None, 0)
            web = ThreadingHTTPServer(("127.0.0.1", 0), s.Web); s.Web.port = web.server_port
            threading.Thread(target=web.serve_forever, daemon=True).start()
            def code(path="/api/status", **h):
                try: return urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{web.server_port}{path}", headers={k.replace("_", "-"): v for k, v in h.items()})).status
                except urllib.error.HTTPError as e: return e.code
            self.assertEqual(code(), 200); self.assertEqual(code(Origin="https://evil.example"), 403)
            self.assertEqual(code(Host="evil.example"), 403); self.assertEqual(code(Sec_Fetch_Site="cross-site"), 403)
            self.assertEqual(code("/pictures/..%2fmemory.db"), 404); self.assertEqual(code("/../server.py"), 404)
            web.shutdown(); web.server_close()

class OnAPhone(unittest.TestCase):
    @classmethod
    def setUpClass(c):
        c.tmp = tempfile.TemporaryDirectory(); c.app = s.App(s.Store(c.tmp.name), FakeBrain(), None, 0)
        with socket.socket() as k: k.bind(("127.0.0.1", 0)); port = k.getsockname()[1]
        s.Web.app = c.app; c.phone = s.PhoneWeb.pairing = phone.Phone(c.tmp.name, s.PhoneWeb, port); s.PhoneWeb.phone, s.PhoneWeb.port = None, port
        c.phone.turn_on()
    @classmethod
    def tearDownClass(c): c.phone.turn_off(); c.tmp.cleanup()
    def call(self, path, body=None, cookie=None, host="localhost", **h):
        x = ssl.create_default_context(cafile=str(self.phone.dir / "last-seen.crt"))          # checks our certificate for real
        k = http.client.HTTPSConnection("localhost", self.phone.port, context=x, timeout=10)
        h = {a.replace("_", "-"): b for a, b in h.items()}; h["Host"] = f"{host}:{self.phone.port}"
        if cookie: h["Cookie"] = cookie
        k.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), h); r = k.getresponse(); data = r.read(); k.close(); return r.status, data, r.headers
    def join(self):
        self.phone.new_code(); r = self.call("/api/pair", dict(code=self.phone.code), User_Agent="iPhone"); self.assertEqual(r[0], 200); return r[2]["Set-Cookie"].split(";")[0], r[2]["Set-Cookie"]
    def test_strangers_see_only_the_pairing_page(self):
        self.app.store.add(time.time(), "Hall", "start", "A key.", ["key"], PIC); pic = self.app.store.recent(1)[0]["picture"]
        self.assertIn(b"Connect this phone", self.call("/")[1])
        for p in ("/api/status", f"/pictures/{pic}", "/index.html", "/app.js", "/api/phone", "/server.py", "/key.pem", "/phone.json"): self.assertEqual(self.call(p)[0], 401, p)
        for p in ("/api/ask", "/api/delete", "/api/frame", "/api/video", "/api/photo", "/api/voice", "/api/phone"): self.assertEqual(self.call(p, dict(all=True))[0], 401, p)
        self.assertEqual(self.call("/api/status", cookie="lastseen=guess")[0], 401); self.assertEqual(self.call("/api/status", cookie="lastseen=")[0], 401); self.assertGreater(self.app.store.count(), 0)
    def test_paired_phone_can_use_it_until_removed(self):
        cookie, full = self.join()
        for part in ("Secure", "HttpOnly", "SameSite=Strict"): self.assertIn(part, full)
        self.assertEqual(self.call("/api/status", cookie=cookie)[0], 200); self.assertIn(b"What I remember", self.call("/", cookie=cookie)[1])
        self.assertEqual(self.call("/api/phone", cookie=cookie)[0], 404); self.assertEqual(self.call("/api/phone", dict(do="off"), cookie)[0], 404)       # only the Mac decides who is paired
        self.assertEqual(self.call("/api/status", cookie=cookie, Origin="https://evil.example")[0], 403); self.assertEqual(self.call("/api/status", cookie=cookie, host="evil.example")[0], 403)
        self.assertEqual(self.call("/api/status", cookie=cookie, Sec_Fetch_Site="cross-site")[0], 403)
        self.assertNotIn(cookie.split("=")[1], self.phone.file.read_text())                      # only a fingerprint is stored
        self.phone.forget(self.phone.info()["devices"][-1]["id"]); self.assertEqual(self.call("/api/status", cookie=cookie)[0], 401)
    def test_codes(self):
        self.phone.new_code(); right = self.phone.code; wrong = "000000" if right != "000000" else "111111"
        self.assertEqual(self.call("/api/pair", dict(code=wrong))[0], 403); self.assertIsNotNone(self.phone.pair(right[:3] + " " + right[3:], "Android"))
        self.assertIsNone(self.phone.pair(right, ""))                                               # works once
        self.phone.new_code(); right = self.phone.code
        for _ in range(phone.TRIES): self.phone.pair("x", "")
        self.assertIsNone(self.phone.pair(right, "")); self.assertIsNone(self.phone.pair("", ""))
        self.phone.new_code(); self.phone.until = time.time() - 1; self.assertIsNone(self.phone.pair(self.phone.code, ""))
    def test_a_silent_visitor_does_not_block_others(self):
        with socket.create_connection(("127.0.0.1", self.phone.port)): t = time.time(); self.assertEqual(self.call("/")[0], 200); self.assertLess(time.time() - t, 3)
    def test_paired_phones_are_remembered_and_off_means_off(self):
        cookie = self.join()[0]; self.phone.turn_off()
        with self.assertRaises(OSError): self.call("/")
        again = phone.Phone(self.tmp.name, s.PhoneWeb, self.phone.port); self.assertFalse(again.saved["on"]); self.assertIsNotNone(again.device(cookie.split("=")[1]))
        self.phone.turn_on(); self.assertEqual(self.call("/api/status", cookie=cookie)[0], 200)
    def test_qr_code_opens_the_right_page(self):
        import base64; self.phone.new_code(); i = self.phone.info(); img = s.cv2.imdecode(np.frombuffer(base64.b64decode(i["qr"].split(",")[1]), np.uint8), 0)
        self.assertEqual(s.cv2.QRCodeDetector().detectAndDecode(img)[0], f"{i['url']}/#{i['code']}")
        if phone.addresses(): self.assertIn(phone.addresses()[0], i["url"])
        self.assertIsNone(i["knock"]); self.phone.server.knock = ("192.168.1.50", time.time()); self.assertEqual(self.phone.info()["knock"], "192.168.1.50"); self.phone.server.knock = None

if __name__ == "__main__": unittest.main()
