import AVKit
import PhotosUI
import SwiftUI

@main struct LastSeenApp: App { var body: some Scene { WindowGroup { ContentView() } } }

extension Color {
    static let pine = Color(red: 0.07, green: 0.21, blue: 0.17), pineLight = Color(red: 0.11, green: 0.29, blue: 0.24), tag = Color(red: 1, green: 0.82, blue: 0.2), stop = Color(red: 1, green: 0.35, blue: 0.28)
}

/// A video chosen from Photos, copied so that the app can keep it.
struct Movie: Transferable {
    let url: URL
    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(importedContentType: .movie) { r in
            let to = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString + "." + r.file.pathExtension)
            try FileManager.default.copyItem(at: r.file, to: to); return Movie(url: to)
        }
    }
}

struct ContentView: View {
    @State private var brain = Brain()
    @State private var player: AVPlayer?
    @State private var playing: UUID?                       // the memory the player shows
    @State private var chosen: PhotosPickerItem?
    @State private var camera = false
    @State private var wiping = false
    @State private var question = ""
    @FocusState private var typing: Bool
    @Environment(\.scenePhase) private var phase

    private var ready: Bool { brain.state == .ready }
    private var onStage: Bool { brain.watching || brain.shown?.memory != nil }

    var body: some View {
        GeometryReader { g in
            let wide = g.size.width > 640                    // an unfolded screen: picture and answer side by side
            VStack(spacing: 0) {
                header
                if wide && onStage { HStack(spacing: 0) { stage.frame(maxWidth: .infinity, maxHeight: .infinity); ScrollView { page.padding(24) }.frame(width: g.size.width * 0.44) } }
                else { ScrollView { VStack(spacing: 0) { if onStage { stage.frame(height: g.size.height * 0.36) }; page.padding(20) }.frame(maxWidth: wide ? 760 : .infinity).frame(maxWidth: .infinity) }.scrollDismissesKeyboard(.immediately) }
                controls.frame(maxWidth: 760).padding(.horizontal, 14).padding(.bottom, 10)
            }
        }
        .background(Color.pine.ignoresSafeArea()).foregroundStyle(.white).preferredColorScheme(.dark).tint(.tag).fontDesign(.rounded)
        .task { await brain.start() }
        .onChange(of: phase) { _, p in brain.scene(p != .background); if p == .background { player?.pause() } }        // "inactive" is also a permission question on top of the app
        .onChange(of: brain.shown?.memory?.id) { _, _ in load() }
        .onChange(of: brain.shown?.at) { _, _ in load() }
        .onChange(of: brain.shown?.seconds) { _, _ in load() }
        .onChange(of: chosen) { _, item in if let item { chosen = nil; Task { await take(item) } } }
        .fullScreenCover(isPresented: $camera, onDismiss: { brain.here.stop() }) { Camera { shot($0) }.ignoresSafeArea() }
        .confirmationDialog("Delete all photos, videos and memories in this app?", isPresented: $wiping, titleVisibility: .visible) { Button("Delete everything", role: .destructive) { brain.deleteAll() } }
    }

    // MARK: parts of the screen
    private var header: some View {
        HStack {
            Label("Last Seen", systemImage: "key.fill").font(.headline)
            Spacer()
            if brain.shown != nil || brain.problem != nil { Button { brain.closeAnswer(); brain.problem = nil } label: { Image(systemName: "xmark").font(.headline).frame(width: 44, height: 44).background(.white.opacity(0.12), in: .circle) }.accessibilityLabel("Close") }
            Menu {
                Toggle("Speak answers", isOn: $brain.aloud)
                Button("Delete everything", systemImage: "trash", role: .destructive) { wiping = true }
            } label: { Image(systemName: "ellipsis").font(.headline).frame(width: 44, height: 44).background(.white.opacity(0.12), in: .circle) }.accessibilityLabel("More")
        }.padding(.horizontal, 20).padding(.vertical, 6)
    }

    @ViewBuilder private var stage: some View {
        ZStack(alignment: .topLeading) {
            Color.black.opacity(0.35)
            if brain.watching { Preview(session: brain.eyes.session); Text("Watching. Keep this app open.").font(.subheadline.bold()).padding(.horizontal, 14).padding(.vertical, 8).background(.black.opacity(0.7), in: .capsule).padding(12) }
            else if let m = brain.shown?.memory {
                if m.video != nil, let player { VideoPlayer(player: player) }
                else { Picture(url: brain.library.picture(m), side: 1600).scaledToFit().frame(maxWidth: .infinity, maxHeight: .infinity).accessibilityLabel(m.summary) }
            }
        }
    }

    private var page: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let p = brain.problem { Label(p, systemImage: "exclamationmark.triangle.fill").foregroundStyle(Color.tag) }
            if let j = brain.job { ProgressView(value: j.part) { Text("Looking at \(j.title). You can ask in between.").font(.subheadline) } }
            if let s = brain.shown { answer(s) } else if brain.watching { Text("I remember what changes in front of the camera. Ask any time.").foregroundStyle(.white.opacity(0.8)) } else { welcome }
            if brain.shown == nil { timeline }
        }.frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var welcome: some View {
        Text("Show me anything.\nThen ask.").font(.system(size: 38, weight: .bold, design: .rounded))
        Text("Take a photo, record a video, or let me watch. The AI runs on this iPhone, so nothing leaves it.").foregroundStyle(.white.opacity(0.8))
        switch brain.state {
        case .needsAI:
            Text("First, get the AI. It is a 1.6 GB download, once, over Wi-Fi. Keep the app open until it finishes.").foregroundStyle(.white.opacity(0.8))
            Button("Get the AI") { Task { await brain.download() } }.buttonStyle(Pill(main: true))
        case .downloading(let p): ProgressView(value: min(1, p)) { Text(p >= 0.999 ? "Checking the download…" : "Getting the AI: \(Int(p * 100))%") }
        case .waking: HStack(spacing: 12) { ProgressView(); Text("Waking up the AI…") }
        case .ready: EmptyView()
        }
    }

    @ViewBuilder private func answer(_ s: Shown) -> some View {
        if !s.question.isEmpty { Text("“\(s.question)”").foregroundStyle(.white.opacity(0.7)) }
        Text(s.answer.isEmpty ? "Let me look…" : s.answer).font(s.answer.count > 160 ? .title3.bold() : .title2.bold()).textSelection(.enabled)
        if let m = s.memory {
            Text((m.kind == .video ? "\(Memory.clock(s.at ?? 0)) into the video" : m.when.prefix(1).uppercased() + m.when.dropFirst())).font(.subheadline.bold()).foregroundStyle(Color.pine).padding(.horizontal, 14).padding(.vertical, 7).background(Color.tag, in: .capsule)
            if let g = m.gps, let y = m.lat, let x = m.lon { VStack(alignment: .leading, spacing: 4) { Text([m.place, g].compactMap { $0 }.joined(separator: " · ")); Link("Open in Apple Maps (online)", destination: URL(string: "https://maps.apple.com/?ll=\(y),\(x)&q=\(y),\(x)")!) }.font(.subheadline) }
            Flow {
                Button { brain.focused.toggle() } label: { Label(m.video == nil ? "Ask about this picture" : "Ask about this moment", systemImage: brain.focused ? "checkmark.circle.fill" : "circle") }.buttonStyle(Pill())
                Button(m.video == nil ? "Describe it" : "Describe this moment") { brain.focused = true; ask("Describe what is happening here.") }.buttonStyle(Pill()).disabled(!ready || brain.thinking)
                if m.video != nil { Button("Describe the whole video") { brain.focused = true; ask("Describe the whole video.") }.buttonStyle(Pill()).disabled(!ready || brain.thinking) }
                Button("Delete", systemImage: "trash") { brain.delete(m) }.buttonStyle(Pill())
            }
        }
        if let t = s.seconds { Text("Answered in \(t, format: .number.precision(.fractionLength(1))) seconds").font(.footnote).foregroundStyle(.white.opacity(0.6)) }
    }

    @ViewBuilder private var timeline: some View {
        if !brain.memories.isEmpty {
            Text("What I remember").font(.title2.bold()).padding(.top, 8)
            ForEach(days, id: \.0) { day, ms in
                Text(day).font(.subheadline.bold()).foregroundStyle(.white.opacity(0.7))
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 140), spacing: 12)], spacing: 14) {
                    ForEach(ms) { m in
                        Button { brain.open(m) } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Color.pineLight.aspectRatio(1.5, contentMode: .fit).overlay { Picture(url: brain.library.picture(m), side: 500).scaledToFill() }.clipShape(.rect(cornerRadius: 16)).overlay(alignment: .bottomLeading) { if m.kind == .video { Label(m.clock, systemImage: "play.fill").font(.caption.bold()).padding(6).background(.black.opacity(0.6), in: .capsule).padding(6) } }
                                Text(m.date.formatted(.dateTime.hour().minute())).font(.subheadline.bold())
                                Text(m.summary).font(.footnote).lineLimit(2).foregroundStyle(.white.opacity(0.7)).multilineTextAlignment(.leading)
                            }
                        }.buttonStyle(.plain).contextMenu { Button("Delete", systemImage: "trash", role: .destructive) { brain.delete(m) } }
                    }
                }
            }
        }
    }
    private var days: [(String, [Memory])] {
        var out: [(String, [Memory])] = []
        for m in brain.memories.prefix(300) { let d = Memory.day(m.date).prefix(1).uppercased() + Memory.day(m.date).dropFirst(); if out.last?.0 == d { out[out.count - 1].1.append(m) } else { out.append((d, [m])) } }
        return out
    }

    private var controls: some View {
        VStack(spacing: 10) {
            HStack(spacing: 6) {
                TextField(brain.ears.listening ? "Listening…" : brain.focused ? "Ask about this" : "Ask me anything", text: brain.ears.listening ? .constant(brain.ears.heard) : $question).focused($typing).submitLabel(.send).onSubmit { ask(question) }.font(.title3).padding(.leading, 18).frame(minHeight: 54)
                if !question.isEmpty { Button { ask(question) } label: { round("arrow.up", .white.opacity(0.18), .white) }.accessibilityLabel("Ask") }
                Button { typing = false; player?.pause(); Task { await brain.askByVoice(at: { second }) } } label: { round(brain.ears.listening ? "stop.fill" : "mic.fill", brain.ears.listening ? .stop : .tag, .pine).symbolEffect(.pulse, isActive: brain.ears.listening) }.accessibilityLabel(brain.ears.listening ? "Stop listening" : "Ask by voice")
            }.padding(.trailing, 5).background(.white.opacity(0.14), in: .capsule).disabled(!ready || brain.thinking).opacity(ready ? 1 : 0.5)
            HStack(spacing: 8) {
                if UIImagePickerController.isSourceTypeAvailable(.camera) { Button { typing = false; brain.stopWatching(); player?.pause(); brain.here.start(); camera = true } label: { Label("Camera", systemImage: "camera.fill").frame(maxWidth: .infinity) } }
                PhotosPicker(selection: $chosen, matching: .any(of: [.images, .videos]), preferredItemEncoding: .current) { Label("Add", systemImage: "photo.on.rectangle").frame(maxWidth: .infinity) }
                Button { typing = false; if brain.watching { brain.stopWatching() } else { Task { await brain.watch() } } } label: { Label(brain.watching ? "Stop" : "Watch", systemImage: brain.watching ? "stop.fill" : "eye.fill").frame(maxWidth: .infinity) }
            }.buttonStyle(Pill(side: 6)).disabled(!ready)
        }.padding(.top, 8)
    }
    private func round(_ icon: String, _ back: Color, _ front: Color) -> some View { Image(systemName: icon).font(.title3.bold()).frame(width: 46, height: 46).background(back, in: .circle).foregroundStyle(front) }

    // MARK: doing
    private var second: Double? { brain.shown?.memory?.video == nil ? nil : player.map { max(0, $0.currentTime().seconds) } }
    private func ask(_ q: String) { typing = false; player?.pause(); question = ""; let s = second; Task { await brain.ask(q, at: s) } }

    /// Shows the right second of the right video.
    private func load() {
        guard let m = brain.shown?.memory, let v = m.video else { player?.pause(); player = nil; playing = nil; return }
        let old = playing; if player == nil || old == nil || brain.memories.first(where: { $0.id == old })?.video != v { player = AVPlayer(url: brain.library.video(v)) }
        playing = m.id
        let at = brain.shown?.at ?? m.at ?? 0; if abs((player?.currentTime().seconds ?? -1) - at) > 0.05 { player?.seek(to: CMTime(seconds: at, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero) }
    }

    private func take(_ item: PhotosPickerItem) async {
        let isVideo = item.supportedContentTypes.contains { $0.conforms(to: .movie) } && !item.supportedContentTypes.contains { $0.conforms(to: .image) }
        if isVideo { if let m = try? await item.loadTransferable(type: Movie.self) { return await brain.add(video: m.url, origin: nil, title: "your video") } }
        else if let d = try? await item.loadTransferable(type: Data.self), let i = Media.image(d) { return await brain.add(photo: i, origin: Media.origin(photo: d), title: "your photo") }
        brain.problem = "That file could not be opened."
    }
    private func shot(_ i: [UIImagePickerController.InfoKey: Any]) {
        let o = brain.here.origin
        if let v = i[.mediaURL] as? URL { Task { await brain.add(video: v, origin: o, title: "your video") } }
        else if let p = (i[.originalImage] as? UIImage)?.upright() { Task { await brain.add(photo: p, origin: o, title: "your photo") } }
    }
}

extension UIImage {
    /// Camera pictures are stored sideways with a note to turn them; the AI needs them the right way up.
    func upright() -> CGImage? {
        let k = min(1, 1920 / max(size.width, size.height)), s = CGSize(width: size.width * k, height: size.height * k)
        let f = UIGraphicsImageRendererFormat(); f.scale = 1; f.opaque = true
        return UIGraphicsImageRenderer(size: s, format: f).image { _ in draw(in: CGRect(origin: .zero, size: s)) }.cgImage
    }
}

/// A saved picture, loaded small and off the main thread.
struct Picture: View {
    let url: URL, side: Int
    @State private var image: CGImage?
    var body: some View {
        Group { if let image { Image(decorative: image, scale: 1).resizable() } else { Color.clear } }
            .task(id: url) { let u = url, s = side; image = await Task.detached { (try? Data(contentsOf: u)).flatMap { Media.image($0, side: s) } }.value }
    }
}

/// Buttons that go on to the next line when they don't fit.
struct Flow: Layout {
    private func place(_ width: CGFloat, _ views: Subviews) -> ([CGPoint], CGFloat) {
        var x = 0.0, y = 0.0, row = 0.0, out: [CGPoint] = []
        for v in views { let s = v.sizeThatFits(.init(width: width, height: nil)); if x > 0, x + s.width > width { x = 0; y += row + 8; row = 0 }; out.append(CGPoint(x: x, y: y)); x += s.width + 8; row = max(row, s.height) }
        return (out, y + row)
    }
    func sizeThatFits(proposal p: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize { let w = p.width ?? 320; return CGSize(width: w, height: place(w, subviews).1) }
    func placeSubviews(in b: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) { for (v, p) in zip(subviews, place(b.width, subviews).0) { v.place(at: CGPoint(x: b.minX + p.x, y: b.minY + p.y), proposal: .init(width: b.width, height: nil)) } }
}

struct Pill: ButtonStyle {
    var main = false, side = 14.0
    @Environment(\.isEnabled) private var on
    func makeBody(configuration c: Configuration) -> some View {
        c.label.fontWeight(.semibold).lineLimit(1).minimumScaleFactor(0.8).padding(.horizontal, side).frame(minHeight: 46).background(main ? Color.tag : .pineLight, in: .capsule).foregroundStyle(main ? Color.pine : .white).opacity(!on ? 0.45 : c.isPressed ? 0.7 : 1)
    }
}

/// The iPhone's own camera screen, for photos and videos.
struct Camera: UIViewControllerRepresentable {
    var taken: ([UIImagePickerController.InfoKey: Any]) -> Void
    @Environment(\.dismiss) private var dismiss
    func makeUIViewController(context: Context) -> UIImagePickerController {
        let c = UIImagePickerController(); c.sourceType = .camera; c.mediaTypes = [UTType.image.identifier, UTType.movie.identifier]; c.videoQuality = .typeHigh; c.videoMaximumDuration = 600; c.delegate = context.coordinator; return c
    }
    func updateUIViewController(_: UIImagePickerController, context: Context) {}
    func makeCoordinator() -> Coordinator { Coordinator(self) }
    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        let camera: Camera
        init(_ c: Camera) { camera = c }
        func imagePickerController(_: UIImagePickerController, didFinishPickingMediaWithInfo i: [UIImagePickerController.InfoKey: Any]) { camera.taken(i); camera.dismiss() }
        func imagePickerControllerDidCancel(_: UIImagePickerController) { camera.dismiss() }
    }
}
