import PhotosUI
import SwiftUI

@main struct LastSeenApp: App { var body: some Scene { WindowGroup { ContentView() } } }

extension Color {
    static let pine = Color(red: 0.07, green: 0.21, blue: 0.17), pineLight = Color(red: 0.11, green: 0.29, blue: 0.24), tag = Color(red: 1, green: 0.82, blue: 0.2)
}

struct ContentView: View {
    @State private var brain = Brain()
    @State private var picture: UIImage?
    @State private var chosen: PhotosPickerItem?
    @State private var camera = false
    @State private var question = ""
    @FocusState private var typing: Bool

    var body: some View {
        GeometryReader { g in
            let wide = g.size.width > 640                        // an unfolded screen: picture and answer side by side
            VStack(spacing: 0) {
                if wide && picture != nil { HStack(spacing: 0) { photo.frame(maxWidth: .infinity, maxHeight: .infinity); ScrollView { words.padding(28) }.frame(width: g.size.width * 0.42) } }
                else { ScrollView { VStack(spacing: 0) { if picture != nil { photo.frame(height: g.size.height * 0.42) }; words.padding(24) }.frame(maxWidth: 620).frame(maxWidth: .infinity) } }
                controls.frame(maxWidth: 720).padding(.horizontal, 16).padding(.bottom, 12)
            }
        }
        .background(Color.pine.ignoresSafeArea()).foregroundStyle(.white).preferredColorScheme(.dark).tint(.tag).fontDesign(.rounded)
        .task { await brain.start() }
        .fullScreenCover(isPresented: $camera) { Camera { show($0) }.ignoresSafeArea() }
        .onChange(of: chosen) { _, item in
            Task { if let d = try? await item?.loadTransferable(type: Data.self), let i = UIImage(data: d) { show(i) } else if item != nil { brain.problem = "That photo could not be opened." }; chosen = nil }
        }
    }

    private func show(_ i: UIImage) { picture = i; brain.answer = ""; brain.asked = ""; brain.speed = nil; brain.problem = nil }

    private var photo: some View {
        Image(uiImage: picture ?? UIImage()).resizable().scaledToFit().frame(maxWidth: .infinity, maxHeight: .infinity).background(.black.opacity(0.35)).accessibilityLabel("Your photo")
    }

    private var words: some View {
        VStack(alignment: .leading, spacing: 16) {
            if picture == nil {
                Text("Show me anything.\nThen ask.").font(.system(size: 40, weight: .bold, design: .rounded)).padding(.top, 24)
                Text("Take a photo and ask about it. The AI runs on this iPhone, so your photos never leave it.").font(.title3).foregroundStyle(.white.opacity(0.8))
            } else if !brain.asked.isEmpty {
                Text("“\(brain.asked)”").foregroundStyle(.white.opacity(0.7))
                Text(brain.answer.isEmpty && brain.state == .thinking ? "Looking…" : brain.answer).font(.title2.bold()).textSelection(.enabled)
                if let s = brain.speed {
                    Text("Answered in \(s.total, format: .number.precision(.fractionLength(1))) seconds").font(.subheadline.bold()).foregroundStyle(Color.pine).padding(.horizontal, 14).padding(.vertical, 7).background(Color.tag, in: .capsule)
                    Text("Looking \(s.looking, format: .number.precision(.fractionLength(1))) s, writing \(Int(s.wordsPerSecond)) word pieces a second").font(.footnote).foregroundStyle(.white.opacity(0.6))
                }
            }
            switch brain.state {
            case .needsAI:
                Text("First, get the AI. It is a 1.6 GB download, once, over Wi-Fi. Keep the app open until it finishes.").foregroundStyle(.white.opacity(0.8))
                Button("Get the AI") { Task { await brain.download() } }.buttonStyle(Pill(main: true))
            case .downloading(let p):
                ProgressView(value: min(1, p)) { Text(p >= 0.999 ? "Checking the download…" : "Getting the AI: \(Int(p * 100))%") }
            case .waking: HStack(spacing: 12) { ProgressView(); Text("Waking up the AI…") }
            case .ready, .thinking: EmptyView()
            }
            if let p = brain.problem { Label(p, systemImage: "exclamationmark.triangle.fill").foregroundStyle(Color.tag) }
        }.frame(maxWidth: .infinity, alignment: .leading)
    }

    private var controls: some View {
        VStack(spacing: 12) {
            if picture != nil {
                ScrollView(.horizontal, showsIndicators: false) { HStack { ForEach(["Describe it", "Where are my keys?", "What is on the table?"], id: \.self) { q in Button(q) { ask(q) }.buttonStyle(Pill()) } } }.disabled(brain.state != .ready)
                HStack {
                    TextField("Ask about this photo", text: $question).focused($typing).submitLabel(.send).onSubmit { ask(question) }.font(.title3).padding(.leading, 18).frame(minHeight: 54)
                    Button { ask(question) } label: { Image(systemName: "arrow.up").font(.title3.bold()).frame(width: 46, height: 46).background(Color.tag, in: .circle).foregroundStyle(Color.pine) }
                        .accessibilityLabel("Ask").padding(.trailing, 5).disabled(brain.state != .ready)
                }.background(.white.opacity(0.14), in: .capsule)
            }
            HStack(spacing: 12) {
                if UIImagePickerController.isSourceTypeAvailable(.camera) { Button { typing = false; camera = true } label: { Label("Take a photo", systemImage: "camera.fill").frame(maxWidth: .infinity) }.buttonStyle(Pill(main: picture == nil && brain.state == .ready)) }
                PhotosPicker(selection: $chosen, matching: .images) { Label("My photos", systemImage: "photo").frame(maxWidth: .infinity) }.buttonStyle(Pill())
            }.disabled(brain.state == .thinking)
        }.padding(.top, 8)
    }

    private func ask(_ q: String) {
        let q = q.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, let picture else { return }
        typing = false; question = ""; Task { await brain.ask(q, about: picture) }
    }
}

struct Pill: ButtonStyle {
    var main = false
    @Environment(\.isEnabled) private var on
    func makeBody(configuration c: Configuration) -> some View {
        c.label.fontWeight(.semibold).lineLimit(1).minimumScaleFactor(0.8).padding(.horizontal, 16).frame(minHeight: 48).background(main ? Color.tag : .pineLight, in: .capsule).foregroundStyle(main ? Color.pine : .white)
            .opacity(!on ? 0.45 : c.isPressed ? 0.7 : 1)
    }
}

struct Camera: UIViewControllerRepresentable {
    var taken: (UIImage) -> Void
    @Environment(\.dismiss) private var dismiss
    func makeUIViewController(context: Context) -> UIImagePickerController { let c = UIImagePickerController(); c.sourceType = .camera; c.delegate = context.coordinator; return c }
    func updateUIViewController(_: UIImagePickerController, context: Context) {}
    func makeCoordinator() -> Coordinator { Coordinator(self) }
    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        let camera: Camera
        init(_ c: Camera) { camera = c }
        func imagePickerController(_: UIImagePickerController, didFinishPickingMediaWithInfo i: [UIImagePickerController.InfoKey: Any]) { if let p = i[.originalImage] as? UIImage { camera.taken(p) }; camera.dismiss() }
        func imagePickerControllerDidCancel(_: UIImagePickerController) { camera.dismiss() }
    }
}
