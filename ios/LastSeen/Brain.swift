import SwiftUI

/// What is on the screen: a memory, a question and its answer.
struct Shown { var memory: Memory?, question = "", answer = "", at: Double?, seconds: Double? }

/// Holds everything together. The AI works on one thread, one thing at a time.
@MainActor @Observable final class Brain {
    enum State: Equatable { case needsAI, downloading(Double), waking, ready }
    var state: State = .needsAI
    var problem: String?
    var shown: Shown?
    var focused = false                    // questions are only about what is on the screen
    var thinking = false
    var watching = false
    var memories: [Memory] = []
    var job: (title: String, part: Double)?
    var aloud = UserDefaults.standard.object(forKey: "aloud") as? Bool ?? true { didSet { UserDefaults.standard.set(aloud, forKey: "aloud"); if !aloud { voice.quiet() } } }
    let ears = Ears()
    let eyes = Eyes()
    let here = Here()
    @ObservationIgnored let library = Library(folder: URL.applicationSupportDirectory.appending(path: "memories"))
    @ObservationIgnored private let voice = Voice()
    @ObservationIgnored private let downloader = Downloader()
    @ObservationIgnored private let line = DispatchQueue(label: "ai", qos: .userInitiated)
    @ObservationIgnored private var engine: Engine?
    @ObservationIgnored private var active = true
    @ObservationIgnored private var working = false

    // MARK: the AI
    func start() async {
        memories = library.memories
        for m in memories where m.place == nil && m.lat != nil { if let p = await place(Origin(lat: m.lat, lon: m.lon)) { library.name(m.id, p) } }
        memories = library.memories
        guard state == .needsAI, ModelFile.all.allSatisfy(\.isHere) else { return }
        state = .waking
        do { try await wake(); state = .ready; Task { await work() } } catch { problem = error.localizedDescription; state = .needsAI }
    }
    private func wake() async throws { engine = try await on { try Engine(model: ModelFile.language.file, vision: ModelFile.vision.file) } }
    private func on<T>(_ f: @escaping () throws -> T) async throws -> T { try await withCheckedThrowingContinuation { k in line.async { k.resume(with: Result(catching: f)) } } }

    /// iPhones stop the AI while the app is in the background, and after that it has to be loaded again.
    private func think<T>(_ f: @escaping (Engine) throws -> T) async throws -> T {
        for again in [false, true] {
            while !active { try await Task.sleep(for: .milliseconds(300)) }
            if engine == nil { try await wake() }
            guard let e = engine else { break }
            do { return try await on { try f(e) } } catch { engine = nil; if again { throw error } }
        }
        throw EngineError("The AI is not ready yet.")
    }
    func scene(_ now: Bool) { active = now; if !now { ears.stop(); voice.quiet(); if watching { stopWatching() } } }

    func download() async {
        problem = nil; state = .downloading(0); UIApplication.shared.isIdleTimerDisabled = true; defer { UIApplication.shared.isIdleTimerDisabled = false }
        let all = ModelFile.all.reduce(0) { $0 + $1.size }; var before: Int64 = 0
        do {
            for m in ModelFile.all {
                let base = before
                if !m.isHere { try await downloader.fetch(m) { got in Task { @MainActor in if case .downloading = self.state { self.state = .downloading(Double(base + got) / Double(all)) } } } }
                before += m.size
            }
            state = .needsAI; await start()
        } catch { problem = error.localizedDescription; state = .needsAI }
    }

    // MARK: seeing
    private func place(_ o: Origin) async -> String? { guard let y = o.lat, let x = o.lon else { return nil }; return await Task.detached { Places.name(y, x) }.value }

    func add(photo: CGImage, origin: Origin, title: String) async {
        problem = nil; closeAnswer(); job = (title, 0.3); defer { if !working { job = nil } }
        do {
            let place = await place(origin), l = try await think { try $0.describe(photo) }
            let m = Memory(date: origin.date ?? Date(), kind: .photo, title: title, summary: l.summary, items: l.items, picture: try library.keep(picture: photo), lat: origin.lat, lon: origin.lon, place: place, dated: origin.date != nil)
            library.add(m); memories = library.memories; open(m)
        } catch { problem = error.localizedDescription }
    }

    func add(video: URL, origin given: Origin?, title: String) async {
        problem = nil; closeAnswer()
        do {
            var o = await Media.origin(video: video); if let given { o = Origin(date: o.date ?? given.date, lat: o.lat ?? given.lat, lon: o.lon ?? given.lon) }
            let n = await Media.length(video); guard n > 0 else { throw EngineError("That video could not be read.") }
            let name = UUID().uuidString + "." + (video.pathExtension.isEmpty ? "mov" : video.pathExtension.lowercased())
            try FileManager.default.moveItem(at: video, to: library.video(name))
            library.pend(Pending(video: name, title: title, date: o.date ?? Date(), lat: o.lat, lon: o.lon, place: await place(o), dated: o.date != nil, length: n))
            await work()
        } catch { problem = error.localizedDescription }
    }

    /// Looks through waiting videos, one 3-second piece at a time, so that questions can come in between.
    private func work() async {
        guard !working else { return }
        working = true; defer { working = false; job = nil; UIApplication.shared.isIdleTimerDisabled = watching }
        while var p = library.saved.pending.first {
            UIApplication.shared.isIdleTimerDisabled = true
            let parts = max(1, Int((p.length / Media.step).rounded(.up))), file = library.video(p.video); var last: [UInt8]?
            do {
                while p.next < parts {
                    job = (p.title, Double(p.next) / Double(parts + 1))
                    if let (t, i) = await Media.moment(file, p.next, length: p.length) {
                        let g = Media.gray(i, 64, 36)
                        if !Media.same(last, g) {
                            last = g; let l = try await think { try $0.describe(i) }
                            guard library.saved.pending.contains(where: { $0.video == p.video }) else { break }           // deleted meanwhile
                            library.add(Memory(date: p.date.addingTimeInterval(t), kind: .video, title: p.title, summary: l.summary, items: l.items, picture: try library.keep(picture: i), video: p.video, at: t, lat: p.lat, lon: p.lon, place: p.place, dated: p.dated))
                            memories = library.memories
                        }
                    }
                    p.next += 1
                    guard library.saved.pending.contains(where: { $0.video == p.video }) else { break }
                    library.pend(p)
                }
                if library.saved.pending.contains(where: { $0.video == p.video }), let first = library.moments(p.video).first {
                    let s = try await story(p.video)
                    if shown == nil && !watching { open(first, answer: s) }
                }
            } catch { problem = "\(p.title): \(error.localizedDescription)" }
            library.finish(p.video); memories = library.memories
        }
    }

    private func story(_ v: String) async throws -> String {
        if let s = library.story(v) { return s }
        var rows = library.moments(v)
        if rows.count > 40 { rows = (0..<40).map { rows[$0 * (rows.count - 1) / 39] } }             // long videos: 40 pictures spread over the whole length
        let files = rows.map(library.picture), s = try await think { e in try e.tell(files.compactMap { (try? Data(contentsOf: $0)).flatMap { Media.image($0, side: 512) } }) }
        if library.saved.pending.contains(where: { $0.video == v }) || !library.moments(v).isEmpty { library.keep(story: s, of: v) }
        return s
    }

    func watch() async {
        problem = nil; closeAnswer()
        do { try await eyes.start() } catch { problem = error.localizedDescription; return }
        watching = true; here.start(); UIApplication.shared.isIdleTimerDisabled = true
        while watching {
            try? await Task.sleep(for: .seconds(3))
            guard watching, let i = await eyes.changed() else { continue }
            do {
                let o = here.origin, place = await place(o), l = try await think { try $0.describe(i) }
                library.add(Memory(date: o.date ?? Date(), kind: .watch, title: "Watching", summary: l.summary, items: l.items, picture: try library.keep(picture: i), lat: o.lat, lon: o.lon, place: place)); memories = library.memories
            } catch { problem = error.localizedDescription }
        }
    }
    func stopWatching() { watching = false; eyes.stop(); here.stop(); UIApplication.shared.isIdleTimerDisabled = working }

    // MARK: asking
    func open(_ m: Memory, answer: String? = nil) { shown = Shown(memory: m, answer: answer ?? m.summary, at: m.at); focused = true }
    func closeAnswer() { shown = nil; focused = false; voice.quiet() }

    func ask(_ question: String, at second: Double? = nil) async {
        let q = question.trimmingCharacters(in: .whitespacesAndNewlines); guard !q.isEmpty, !thinking else { return }
        let start = Date(), focus = focused ? shown?.memory.map { ($0, second) } : nil
        thinking = true; problem = nil; voice.quiet(); defer { thinking = false }
        if focus == nil { shown = Shown(question: q) } else { shown?.question = q; shown?.answer = "" }
        let live: (String) -> Void = { t in Task { @MainActor in if self.thinking { self.shown?.answer = t } } }
        do {
            var r = Shown(question: q)
            switch Rules.route(q, focus: focus, watching: watching, in: library) {
            case .say(let t, let m): r.answer = t; r.memory = m ?? focus?.0; r.at = r.memory?.at
            case .story(let v): r.answer = try await story(v); r.memory = focus?.0 ?? library.moments(v).first; r.at = second ?? r.memory?.at
            case .live:
                guard let i = await eyes.now() else { throw EngineError("The camera isn't ready yet.") }
                r.answer = try await think { try $0.ask(Prompt.about(""), about: i, partial: live).text }
            case .look(let m, let t):
                var i: CGImage?; if let v = m.video, let t { i = await Media.frame(library.video(v), at: t) }
                if i == nil { i = (try? Data(contentsOf: library.picture(m))).flatMap { Media.image($0) } }
                guard let i else { throw EngineError("I can't open that picture any more.") }
                let ask = q.has(Rules.tell) ? "" : q.replacingOccurrences(of: "[, ]*\\b(at|around|after)? ?(\\d+ ?min\\w*( and)? ?)?(\\d+ ?(seconds?|secs?)|\\d+:\\d\\d)\\b( (in|into|of)( the)? (video|recording|clip))?", with: "", options: [.regularExpression, .caseInsensitive])
                if focus == nil { shown?.memory = m; shown?.at = t }
                r.answer = try await think { try $0.ask(Prompt.about(ask), about: i, partial: live).text }; r.memory = m; r.at = t
            case .recall(let rows):
                let notes = rows.map { "\($0.when) | \($0.summary)" + ($0.place.map { " Taken in \($0)." } ?? "") }
                if let (n, t) = try await think({ try $0.recall(q, notes: notes) }) { r.answer = t; r.memory = rows[n]; r.at = rows[n].at } else { r.answer = "I'm not sure. I couldn't find that in what I've seen." }
            }
            guard shown != nil else { return }                   // closed while thinking
            r.seconds = -start.timeIntervalSinceNow; shown = r; focused = focus != nil && r.memory != nil
            if aloud { voice.say(r.answer) }
        } catch { problem = error.localizedDescription; if focus == nil { shown = nil } else { shown?.answer = shown?.memory?.summary ?? "" } }
    }

    func askByVoice(at second: @escaping () -> Double?) async {
        if ears.listening { return ears.stop() }
        voice.quiet(); problem = nil
        do { if let q = try await ears.listen() { await ask(q, at: second()) } else { problem = "I didn't hear a question. Tap the microphone and speak." } } catch { problem = error.localizedDescription }
    }

    func delete(_ m: Memory) { if shown?.memory == m { closeAnswer() }; library.delete(m); memories = library.memories }
    func deleteAll() { closeAnswer(); library.deleteAll(); memories = [] }
}
