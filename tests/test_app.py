"""Fast tests that need no AI model.  Run: PYTHONPATH=libs python3 -m unittest discover tests"""
import sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server as s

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
    def test_word_matching(self):
        for text, name, want in [("a smartphone", "phone", True), ("monkey", "key", False), ("two keys", "key", True), ("reading glasses", "glasses", True), ("a glass of water", "glasses", False), ("a box", "boxes", True), ("", "key", False)]:
            self.assertEqual(s.mentions(text, name), want, (text, name))
    def test_delete_removes_pictures(self):
        i = self.add(1, "A key.", ["key"]); self.assertEqual(len(list((self.store.dir / "pictures").glob("[!.]*"))), 2)
        self.store.delete("id=?", (i,)); self.assertEqual(list((self.store.dir / "pictures").glob("[!.]*")), []); self.assertEqual(self.store.search(["key"]), [])
    def test_periods(self):
        now = datetime(2026, 12, 23, 15, 0); h = lambda t: tuple(datetime.fromtimestamp(x).strftime("%d %H") for x in s.period(t, now))
        self.assertEqual(h("what happened yesterday evening"), ("22 17", "22 22")); self.assertEqual(h("last 2 hours"), ("23 13", "23 15"))
        self.assertEqual(s.period("where are my keys", now), (None, None))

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

if __name__ == "__main__": unittest.main()
