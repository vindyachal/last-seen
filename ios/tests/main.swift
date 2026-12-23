// Runs the iPhone app's own code on the Mac, see run.sh
import Foundation
import ImageIO
func check(_ ok: Bool, _ what: String) { if !ok { print("FAILED: \(what)"); exit(1) } }
func rules() async throws {
    for (a, b) in [("Hey, where did I put my glasses?", "Where are the glasses?"), ("where have I kept my phone", "Where is the phone?"), ("What is on my table?", "What is on the table?")] { check(Prompt.plainly(a) == b, a) }
    check(Engine.tidy("One. Two. Thr", cut: true) == "One. Two.", "tidy"); check(Engine.tidy("no", cut: false) == "No", "tidy 2")
    for (t, n, want) in [("a smartphone", "phone", true), ("monkey", "key", false), ("two keys", "key", true), ("reading glasses", "glasses", true), ("a glass of water", "glasses", false), ("a box", "boxes", true), ("", "key", false)] { check(Rules.mentions(t, n) == want, "\(t)/\(n)") }
    for (q, want) in [("Where are my keys?", "keys"), ("Hey, where did I last see my car keys", "car keys"), ("where is the remote now", "remote"), ("have you seen my wallet?", "wallet"), ("Where is it?", nil), ("What was I holding?", nil), ("where did I keep my passport yesterday?", "passport")] as [(String, String?)] { check(Rules.thing(q) == want, "\(q) -> \(Rules.thing(q) ?? "nil")") }
    for (q, s, sure) in [("what happens at 14 seconds", 14, true), ("at 1 minute and 5 seconds", 65, true), ("what is at 1:05 in the video", 65, true), ("what happened at 15:35", 935, false)] as [(String, Double, Bool)] { let r = Rules.second(q); check(r?.0 == s && r?.1 == sure, q) }
    for q in ["at 3:35 pm", "the last 30 seconds", "20 seconds ago", "where are my keys"] { check(Rules.second(q) == nil, q) }

    let dir = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString), l = Library(folder: dir), now = Date(); defer { try? FileManager.default.removeItem(at: dir) }
    func R(_ q: String, _ f: (Memory, Double?)? = nil, live: Bool = false) -> Route { Rules.route(q, focus: f, watching: live, in: l) }
    func add(_ ago: Double, _ k: Memory.Kind, _ s: String, _ i: [String], video: String? = nil, at: Double? = nil) -> Memory { let m = Memory(date: now.addingTimeInterval(-ago), kind: k, title: "t", summary: s, items: i, picture: UUID().uuidString, video: video, at: at); l.add(m); return m }
    guard case .say(let none, nil) = R("Describe the video"), none.contains("don't have a video") else { return check(false, "no video") }
    _ = add(900, .photo, "A key on the sofa.", ["key"]); let key = add(60, .photo, "A room. A key is on the table.", ["key", "table"]); let cup = add(10, .photo, "A monkey toy and a smartphone.", ["monkey", "smartphone"])
    guard case .say(let a, let m) = R("Where are my keys?"), m == key, a.contains("table"), a.contains("photo from today") || a.contains("yesterday") else { return check(false, "newest key") }
    guard case .say(_, let p) = R("where is my mobile"), p == cup else { return check(false, "other names") }
    guard case .say(let u, nil) = R("Where is my umbrella?"), u.contains("haven't seen the umbrella") else { return check(false, "never seen") }
    let v = [2, 5, 8].map { add(500 - $0, .video, "A person holds a cup.", ["cup"], video: "v.mov", at: $0) }
    check(R("Describe the video") == .story("v.mov"), "story"); check(R("What is happening at 6 seconds?") == .look(v[1], 6), "moment"); check(R("What is this?", (v[0], 3.5)) == .look(v[0], 3.5), "paused")
    check(R("Describe the whole video", (v[0], 3.5)) == .story("v.mov"), "whole"); check(R("Describe the photo") == .look(cup, nil), "photo"); check(R("What do you see?", live: true) == .live, "live"); check(R("Where are my keys?", (cup, nil)) == .look(cup, nil), "focus")
    guard case .recall(let r) = R("What was I holding?"), r.count == 6 else { return check(false, "holding") }
    guard case .say(let w, _) = R("Where was the photo taken?"), w.contains("no GPS") else { return check(false, "gps") }
    if case .look = R("What happened at 15:35?") { check(false, "clock time") }
    l.name(key.id, "Paris"); check(Library(folder: dir).memories.first { $0.id == key.id }?.place == "Paris", "town filled in")
    check(Library(folder: dir).memories.count == 6, "kept on disk"); v.forEach(l.delete); check(l.story("v.mov") == nil && l.memories.count == 3, "delete"); l.deleteAll(); check(Library(folder: dir).memories.isEmpty, "delete all")
    check(Memory.day(Date(timeIntervalSince1970: 1224685680)).contains("2008") && Memory.day(now) == "today", "old photos show their year")
    for (y, x, n) in [(48.8584, 2.2945, "Paris"), (28.6129, 77.2295, "Delhi"), (-33.8568, 151.2153, "Sydney"), (12.9716, 77.5946, "Bengaluru")] { check(Places.name(y, x)?.contains(n) == true, n) }
    check(Places.name(0, -30)?.contains("km from") == true, "sea"); print("rules ok")
}
func answers() async throws {
    let a = CommandLine.arguments, models = URL(fileURLWithPath: a[1])
    let e = try Engine(model: models.appending(path: ModelFile.language.name), vision: models.appending(path: ModelFile.vision.name))
    func timed<T>(_ f: () throws -> T) rethrows -> (T, String) { let t = Date(); let r = try f(); return (r, String(format: "[%.1f s]", -t.timeIntervalSinceNow)) }
    var file = URL(fileURLWithPath: "/"), image: CGImage?
    for x in a[2...] {
        if x.hasSuffix(".jpg") || x.hasSuffix(".heic") {
            file = URL(fileURLWithPath: x); let d = try Data(contentsOf: file); image = Media.image(d); let o = Media.origin(photo: d); print("\n== \(file.lastPathComponent)", o.lat ?? "-", o.lon ?? "-", o.lat.flatMap { Places.name($0, o.lon!) } ?? "no place", o.date.map { "\($0)" } ?? "no date")
            let (l, t) = try timed { try e.describe(image!) }; print("note \(t): \(l.summary) | \(l.items)")
        } else if x.hasSuffix(".mp4") || x.hasSuffix(".mov") {
            file = URL(fileURLWithPath: x); let n = await Media.length(file), start = Date(); var last: [UInt8]?, frames: [CGImage] = [], notes: [String] = []
            print("\n== \(file.lastPathComponent)", n, "s", await Media.origin(video: file))
            for k in 0..<max(1, Int((n / Media.step).rounded(.up))) {
                guard let (t, i) = await Media.moment(file, k, length: n) else { print("no picture", k); continue }
                let g = Media.gray(i, 64, 36); if Media.same(last, g) { print("  same", k); continue }; last = g; frames.append(i)
                let l = try e.describe(i); notes.append("\(Memory.clock(t)) into the video | \(l.summary)"); print("  \(Memory.clock(t)) \(l.summary) | \(l.items.prefix(6))")
            }
            print("story:", try e.tell(frames)); image = await Media.frame(file, at: n + 5); check(image != nil, "past the end")
            for q in ["What was the person holding?", "Is there a dragon?"] { print("Q \(q) ->", try e.recall(q, notes: Array(notes.reversed().prefix(10))).map { "\($0.1) (\(notes.count - $0.0))" } ?? "not found") }
            print(String(format: "took %.0f s for %.0f s", -start.timeIntervalSinceNow, n))
        } else { let (r, t) = try timed { try e.ask(Prompt.about(x), about: image!) }; print("Q \(x) -> \(r.text) \(t)") }
    }
}
try await rules()
if CommandLine.arguments.count > 2 { try await answers() }
