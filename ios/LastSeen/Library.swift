import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

struct Origin: Codable, Equatable { var date: Date?, lat: Double?, lon: Double? }

struct Memory: Codable, Identifiable, Equatable {
    enum Kind: String, Codable { case photo, video, watch }
    var id = UUID()
    var date: Date
    var kind: Kind
    var title: String
    var summary: String
    var items: [String]
    var picture: String
    var video: String?
    var at: Double?
    var lat: Double?
    var lon: Double?
    var place: String?
    var dated = true                       // false: the date is only when the file was copied

    var clock: String { Memory.clock(at ?? 0) }
    static func clock(_ s: Double) -> String { String(format: "%d:%02d", Int(s) / 60, Int(s) % 60) }
    static func day(_ d: Date) -> String {
        let c = Calendar.current
        return c.isDateInToday(d) ? "today" : c.isDateInYesterday(d) ? "yesterday" : c.isDate(d, equalTo: Date(), toGranularity: .year) ? d.formatted(.dateTime.weekday(.wide).day().month(.wide)) : d.formatted(.dateTime.day().month(.wide).year())
    }
    var when: String {
        let start = date.addingTimeInterval(-(at ?? 0)), t = "\(Memory.day(start)) at \(start.formatted(.dateTime.hour().minute()))"
        switch kind {
        case .photo: return "in a photo from \(t)"
        case .video: return "\(clock) into the video from \(t)"
        case .watch: return t
        }
    }
    var gps: String? {
        guard let lat, let lon else { return nil }
        return String(format: "%.5f° %@, %.5f° %@", abs(lat), lat >= 0 ? "N" : "S", abs(lon), lon >= 0 ? "E" : "W")
    }
}

/// A video that is still being looked at. Kept on disk, so the work goes on after the app was closed.
struct Pending: Codable, Equatable {
    var video: String
    var title: String
    var date: Date
    var lat: Double?
    var lon: Double?
    var place: String?
    var dated: Bool
    var next = 0                           // the next 3-second piece to look at
    var length = 0.0
}

/// Everything the app remembers: a list, pictures and videos, only on this device and not in iCloud backups.
final class Library {
    struct Saved: Codable { var memories: [Memory] = [], stories: [String: String] = [:], pending: [Pending] = [] }
    let folder: URL
    private(set) var saved: Saved
    var memories: [Memory] { saved.memories }                   // newest first

    init(folder: URL) {
        self.folder = folder
        for f in ["pictures", "videos"] { try? FileManager.default.createDirectory(at: folder.appending(path: f), withIntermediateDirectories: true) }
        var f = folder, v = URLResourceValues(); v.isExcludedFromBackup = true; try? f.setResourceValues(v)
        let file = folder.appending(path: "memories.json")
        if let d = try? Data(contentsOf: file) {
            if let s = try? JSONDecoder().decode(Saved.self, from: d) { saved = s }
            else { saved = Saved(); try? FileManager.default.moveItem(at: file, to: folder.appending(path: "unreadable-\(Int(Date().timeIntervalSince1970)).json")) }
        } else { saved = Saved() }
    }
    private func save() { if let d = try? JSONEncoder().encode(saved) { try? d.write(to: folder.appending(path: "memories.json"), options: .atomic) } }

    func picture(_ m: Memory) -> URL { folder.appending(path: "pictures").appending(path: m.picture) }
    func video(_ name: String) -> URL { folder.appending(path: "videos").appending(path: name) }
    func moments(_ video: String) -> [Memory] { memories.filter { $0.video == video }.sorted { ($0.at ?? 0) < ($1.at ?? 0) } }
    func story(_ video: String) -> String? { saved.stories[video] }
    func keep(story: String, of video: String) { saved.stories[video] = story; save() }

    func keep(picture: CGImage) throws -> String {
        let name = UUID().uuidString + ".jpg"
        guard let d = CGImageDestinationCreateWithURL(folder.appending(path: "pictures").appending(path: name) as CFURL, UTType.jpeg.identifier as CFString, 1, nil) else { throw EngineError("The picture could not be saved.") }
        CGImageDestinationAddImage(d, picture, [kCGImageDestinationLossyCompressionQuality: 0.82] as CFDictionary)
        guard CGImageDestinationFinalize(d) else { throw EngineError("The picture could not be saved. Is this iPhone full?") }
        return name
    }
    func add(_ m: Memory) { saved.memories.insert(m, at: saved.memories.firstIndex { $0.date <= m.date } ?? saved.memories.count); save() }
    func pend(_ p: Pending) { if let i = saved.pending.firstIndex(where: { $0.video == p.video }) { saved.pending[i] = p } else { saved.pending.append(p) }; save() }
    func finish(_ video: String) {
        saved.pending.removeAll { $0.video == video }
        if moments(video).isEmpty { try? FileManager.default.removeItem(at: self.video(video)) }
        save()
    }
    /// Fills in a town for memories that have GPS but were saved without a name.
    func name(_ id: UUID, _ place: String) { if let i = saved.memories.firstIndex(where: { $0.id == id }) { saved.memories[i].place = place; save() } }
    func delete(_ m: Memory) {
        saved.memories.removeAll { $0.id == m.id }; try? FileManager.default.removeItem(at: picture(m))
        if let v = m.video, moments(v).isEmpty, !saved.pending.contains(where: { $0.video == v }) { saved.stories[v] = nil; try? FileManager.default.removeItem(at: video(v)) }
        save()
    }
    func deleteAll() {
        saved = Saved(); save()
        for f in ["pictures", "videos"] { let u = folder.appending(path: f); try? FileManager.default.removeItem(at: u); try? FileManager.default.createDirectory(at: u, withIntermediateDirectories: true) }
    }
}

// MARK: - Understanding questions, by the same fixed rules as on the Mac

enum Route: Equatable {
    case say(String, Memory?)              // decided by rules, without the AI
    case look(Memory, Double?)             // look again at this picture, or at this second of its video
    case story(String)                     // tell a whole video
    case live                              // what the camera sees now
    case recall([Memory])                  // let the AI read these memories
}

extension String {
    func has(_ pattern: String) -> Bool { range(of: pattern, options: [.regularExpression, .caseInsensitive]) != nil }
    func groups(_ pattern: String) -> [String?]? {
        guard let r = try? NSRegularExpression(pattern: pattern, options: .caseInsensitive), let m = r.firstMatch(in: self, range: NSRange(startIndex..., in: self)) else { return nil }
        return (0..<m.numberOfRanges).map { Range(m.range(at: $0), in: self).map { String(self[$0]) } }
    }
}

enum Rules {
    static let file = "(photos?|pictures?|images?|snapshots?|videos?|recordings?|clips?|film|footage)"
    static let made = "(from|taken|shot|recorded|filmed|captured|clicked|made)"
    static let tell = "\\b(describe|summar\\w+|explain|tell me about|happen\\w*(?! to\\b)|going on|what('s| is| was) (in|on)|what (do|can|did) (you|i) see)\\b|\\babout\\W*$"
    static let clip = "\\b(videos?|recordings?|clips?|film|footage)\\b", photo = "\\b(photos?|pictures?|images?|snapshots?)\\b"
    static let now = "\\bwhat (do|can) you see( right)?( now)?\\W*$|\\bwhat('s| is) (happening|going on)( around\\w*| here| there)?( me| us)?( right)?( now)?\\W*$"
    static let place = "\\b(latitude|longitude|gps|coordinates?|geo ?location|location)\\b|\\bwhere\\b.*\\b\(file)\\b.*\\b\(made)\\b|\\b(which|what) (place|city|town|country|state|area)\\b.*\\b(\(file)|this|taken|shot|recorded|filmed)\\b"
    static let placeThis = "\\bwhere (is|was|are|were) (this|it|that|these)( \(file))?( from| taken| shot| recorded| filmed| place)?\\W*$|\\b(which|what) (place|city|town|country|state|area) is (this|it)\\b"
    static let when = "\\bwhen\\b.*\\b(taken|shot|recorded|filmed|captured|clicked)\\b|\\bwhat (date|day|time)\\b.*\\b(taken|shot|recorded|filmed|captured|clicked)\\b"
    static let others: [String: [String]] = ["key": ["keychain", "keyring"], "phone": ["mobile", "iphone"], "mobile": ["phone", "iphone"], "glasses": ["spectacles", "eyeglasses", "sunglasses"], "spectacles": ["glasses", "eyeglasses"],
        "specs": ["glasses", "spectacles"], "wallet": ["purse"], "purse": ["wallet", "handbag"], "bag": ["backpack", "handbag"], "remote": ["remote control", "controller"], "earphones": ["earbuds", "headphones"], "airpods": ["earbuds", "earphones"],
        "charger": ["cable", "adapter"], "laptop": ["computer", "macbook"], "cup": ["mug"], "mug": ["cup"], "medicine": ["pills", "tablets", "medicine box"], "watch": ["wristwatch"], "bottle": ["flask"]]
    static let stop = Set("a an the of on in at is are was were my your his her our i we you it to and or do did does have has had where what when who which how last see saw seen time today yesterday please hey hi hello ok put keep kept leave left place placed find show me there any anyone someone this that with for from been be can could tell about he she they them their picture video happen happened happening morning afternoon evening tonight night".split(separator: " ").map(String.init))

    /// Whole words, also at the end of a longer one: "phone" finds "smartphone", "key" doesn't find "monkey".
    static func mentions(_ text: String, _ name: String) -> Bool {
        guard var last = name.lowercased().split(whereSeparator: { !$0.isLetter }).last.map(String.init) else { return false }
        if last.has("(x|ch|sh)es$") { last.removeLast(2) } else if last.has("[^s]s$") { last.removeLast() }
        return text.has("\\b(?:[a-z]{4,})?\(last)(?:s|es)?\\b")
    }

    /// The thing someone is looking for, or nil if it isn't a "where is ..." question.
    static func thing(_ q: String) -> String? {
        let end = "(?: (?:right )?now| today| yesterday| please| this (?:morning|afternoon|evening)| tonight)?\\W*$", own = "(?:(?:my|our|the|your|a|an) )?"
        let g = q.groups("\\bwhere(?:'s| is| are| was| were) \(own)([\\w ]+?)\(end)") ?? q.groups("\\bwhere (?:did|have|had|do) (?:i|we|you) (?:last |just )?(?:put|leave|left|keep|kept|place|placed|drop|dropped|see|seen) \(own)([\\w ]+?)\(end)")
            ?? q.groups("\\b(?:have you seen|did you see|can you find|find|looking for|can't find|cannot find|lost) \(own)([\\w ]+?)\(end)")
        guard let t = g?[1]?.lowercased(), !stop.contains(t), !t.has("^(it|this|that|everything|everyone|thing|things|something|object|person|people)$") else { return nil }
        return t
    }

    /// (seconds, sure): "14 seconds" or "1:05". Not sure: 15:35 may also be a time of day.
    static func second(_ q: String) -> (Double, Bool)? {
        if !q.has("\\b(last|past|for) \\d|\\bago\\b"), let g = q.groups("\\b(?:(\\d+) ?(?:minutes?|mins?|m)\\b(?: and)? ?)?(\\d+) ?(?:seconds?|secs?|s)\\b|\\b(\\d+)(?:st|nd|rd|th) second\\b") {
            return ((Double(g[1] ?? "") ?? 0) * 60 + (Double(g[2] ?? g[3] ?? "") ?? 0), true)
        }
        if let g = q.groups("\\b(\\d{1,3}):(\\d\\d)\\b(?! ?[ap]\\.?m)"), let m = Double(g[1] ?? ""), let s = Double(g[2] ?? "") { return (m * 60 + s, q.has(clip)) }
        return nil
    }

    /// The time a question is about: "yesterday evening", "last 2 hours".
    static func period(_ q: String, now: Date = Date()) -> ClosedRange<Date>? {
        if let g = q.groups("\\blast (\\d+)? ?(minute|hour|day|week)s?\\b"), let u = g[2]?.lowercased() {
            return now.addingTimeInterval(-(Double(g[1] ?? "") ?? 1) * ["minute": 60, "hour": 3600, "day": 86400, "week": 604800][u]!)...now
        }
        let parts: [(String, Double, Double)] = [("morning", 4, 12), ("afternoon", 12, 17), ("evening", 17, 22), ("tonight", 18, 24), ("night", 20, 24)]
        let part = parts.first { q.has("\\b\($0.0)\\b") }
        guard q.has("\\b(today|yesterday)\\b") || part != nil else { return nil }
        var day = Calendar.current.startOfDay(for: now); if q.has("\\byesterday\\b") { day = Calendar.current.date(byAdding: .day, value: -1, to: day)! }
        return day.addingTimeInterval((part?.1 ?? 0) * 3600)...day.addingTimeInterval((part?.2 ?? 24) * 3600)
    }

    /// `focus`: the memory, and the second of its video, that is on the screen and being asked about.
    static func route(_ q: String, focus: (Memory, Double?)?, watching: Bool, in l: Library) -> Route {
        let isClip = q.has(clip), isPhoto = q.has(photo), isTell = q.has(tell), newest = l.memories.max { $0.date < $1.date }
        let lastVideo = l.memories.first { $0.kind == .video }?.video.flatMap { l.moments($0).first }, lastPhoto = l.memories.first { $0.kind == .photo }
        let whereMade = q.has(place) || focus != nil && q.has(placeThis)
        if whereMade || q.has(when) {
            guard let m = focus?.0 ?? (isClip ? lastVideo : isPhoto ? lastPhoto : newest) else { return .say("Add a photo or video first, then I can check.", nil) }
            return .say(whereMade ? made(m) : dated(m), m)
        }
        if let (m, at) = focus {
            if let v = m.video, isTell, isClip, second(q) == nil { return .story(v) }
            return .look(m, m.video == nil ? nil : second(q)?.0 ?? at ?? m.at)
        }
        let time = period(q)
        if time == nil {
            if q.has(now), watching { return .live }
            if let (s, sure) = second(q), let v = lastVideo?.video {
                let all = l.moments(v)
                if sure || s <= (all.last?.at ?? 0) + 5, let m = all.min(by: { abs(($0.at ?? 0) - s) < abs(($1.at ?? 0) - s) }) { return .look(m, s) }
            }
            if isTell, isClip { return lastVideo?.video.map { .story($0) } ?? .say("I don't have a video yet. Record or add one first.", nil) }
            if isTell, isPhoto { return lastPhoto.map { .look($0, nil) } ?? .say("I don't have a photo yet. Take or add one first.", nil) }
        }
        let rows = l.memories.filter { time?.contains($0.date) ?? true }
        if let t = thing(q) { return find(t, in: rows, all: l) }
        let words = q.lowercased().split(whereSeparator: { !$0.isLetter }).map(String.init).filter { $0.count > 2 && !stop.contains($0) }
        let hits = rows.filter { m in words.contains { mentions(m.items.joined(separator: ", ") + ". " + m.summary + " " + (m.place ?? ""), $0) } }
        let use = hits.isEmpty && (words.isEmpty || time != nil || q.has("\\b(hold|holding|held|wear|wearing|doing)\\b")) ? rows : hits
        return use.isEmpty ? .say(nothing("that", l), nil) : .recall(Array(use.prefix(10)))
    }

    /// The newest real sighting. Rules, not the AI, so that two memories can't be mixed up.
    static func find(_ thing: String, in rows: [Memory], all l: Library) -> Route {
        let last = thing.split(separator: " ").last.map(String.init) ?? thing, one = last.has("[^s]s$") ? String(last.dropLast()) : last
        for names in [[thing], others[last] ?? others[one] ?? []] {
            if let m = rows.first(where: { m in names.contains { mentions(m.items.joined(separator: ", ") + ". " + m.summary, $0) } }) {
                let said = m.summary.components(separatedBy: ". ").first { s in names.contains { mentions(s, $0) } }
                return .say("I last saw the \(thing) \(m.when). " + (said.map { $0.hasSuffix(".") ? $0 : $0 + "." } ?? "It's in this picture."), m)
            }
        }
        return .say(nothing("the \(thing)", l), nil)
    }
    static func nothing(_ what: String, _ l: Library) -> String {
        let n = l.memories.count
        return "I haven't seen \(what) yet. " + (n == 0 ? "I have no memories so far. Take a photo or record a video." : "I have looked at \(n) moment\(n == 1 ? "" : "s") so far.") + (l.saved.pending.isEmpty ? "" : " I'm still looking at more.")
    }
    static func made(_ m: Memory) -> String {
        let kind = m.kind == .video ? "video" : "photo"
        guard let g = m.gps, let p = m.place else { return "This \(kind) has no GPS location saved in it, so I can't tell where it was taken. Apps such as WhatsApp remove it, so try the original." }
        return "This \(kind) was taken \(p.hasPrefix("about") ? p : "in or near " + p). GPS: \(g)."
    }
    static func dated(_ m: Memory) -> String {
        let kind = m.kind == .video ? "video" : "photo", d = m.date.addingTimeInterval(-(m.at ?? 0)).formatted(.dateTime.weekday(.wide).day().month(.wide).year().hour().minute())
        return m.dated ? "This \(kind) was taken on \(d)." : "This \(kind) has no date saved inside it. I got it on \(d)."
    }
}
