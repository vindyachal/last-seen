import SwiftUI

/// What the screen shows, and the one thread the AI works on.
@MainActor @Observable final class Brain {
    enum State: Equatable { case needsAI, downloading(Double), waking, ready, thinking }
    var state: State = .needsAI
    var problem: String?
    var answer = ""
    var asked = ""
    var speed: Answer?
    @ObservationIgnored private var engine: Engine?
    @ObservationIgnored private let line = DispatchQueue(label: "ai", qos: .userInitiated)
    @ObservationIgnored private let downloader = Downloader()

    func start() async {
        guard engine == nil, state == .needsAI, ModelFile.all.allSatisfy(\.isHere) else { return }
        state = .waking
        do { engine = try await run { try Engine(model: ModelFile.language.file, vision: ModelFile.vision.file) }; state = .ready }
        catch { problem = error.localizedDescription; state = .needsAI }
    }

    func download() async {
        problem = nil; state = .downloading(0)
        UIApplication.shared.isIdleTimerDisabled = true; defer { UIApplication.shared.isIdleTimerDisabled = false }
        let all = ModelFile.all.reduce(0) { $0 + $1.size }
        var before: Int64 = 0
        do {
            for m in ModelFile.all {
                let base = before
                if !m.isHere { try await downloader.fetch(m) { got in Task { @MainActor in
                    if case .downloading = self.state { self.state = .downloading(Double(base + got) / Double(all)) } } } }
                before += m.size
            }
            state = .needsAI; await start()
        } catch { problem = error.localizedDescription; state = .needsAI }
    }

    func ask(_ question: String, about picture: UIImage) async {
        guard state == .ready, let engine, let image = picture.upright() else { return }
        state = .thinking; answer = ""; asked = question; speed = nil; problem = nil
        do {
            let a = try await run { try engine.ask(Prompt.about(question), about: image) { t in Task { @MainActor in if self.state == .thinking { self.answer = t } } } }
            state = .ready; answer = a.text; speed = a
        } catch { problem = error.localizedDescription; state = .ready }
    }

    private func run<T>(_ work: @escaping () throws -> T) async throws -> T {
        try await withCheckedThrowingContinuation { k in line.async { k.resume(with: Result(catching: work)) } }
    }
}

extension UIImage {
    /// Camera pictures are stored sideways with a note to turn them; the AI needs them the right way up.
    func upright() -> CGImage? {
        let k = min(1, 1600 / max(size.width, size.height)), s = CGSize(width: size.width * k, height: size.height * k)
        let f = UIGraphicsImageRendererFormat(); f.scale = 1; f.opaque = true
        return UIGraphicsImageRenderer(size: s, format: f).image { _ in draw(in: CGRect(origin: .zero, size: s)) }.cgImage
    }
}
