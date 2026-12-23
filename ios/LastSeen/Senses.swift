import AVFoundation
import CoreLocation
import Speech
import SwiftUI

/// Speech to text, only on this iPhone. Listens after a tap and stops when you stop speaking.
@MainActor @Observable final class Ears {
    var listening = false
    var heard = ""
    @ObservationIgnored private var engine = AVAudioEngine()
    @ObservationIgnored private var starting = false
    @ObservationIgnored private var task: SFSpeechRecognitionTask?
    @ObservationIgnored private var request: SFSpeechAudioBufferRecognitionRequest?

    /// The words, or nil if nothing was said.
    func listen() async throws -> String? {
        guard !listening, !starting else { return nil }
        starting = true; defer { starting = false }
        guard await AVAudioApplication.requestRecordPermission() else { throw EngineError("I need the microphone. Allow it in Settings › Apps › Last Seen.") }
        let allowed = await withCheckedContinuation { k in SFSpeechRecognizer.requestAuthorization { @Sendable in k.resume(returning: $0 == .authorized) } }
        guard allowed else { throw EngineError("I need Speech Recognition. Allow it in Settings › Apps › Last Seen.") }
        let english = Locale.current.language.languageCode?.identifier == "en" ? Locale.current : Locale(identifier: "en-US")
        guard let r = [SFSpeechRecognizer(locale: english), SFSpeechRecognizer(locale: Locale(identifier: "en-US"))].compactMap({ $0 }).first(where: { $0.supportsOnDeviceRecognition }) else {
            throw EngineError("This iPhone can't turn speech into text by itself yet. Switch on Dictation in Settings › General › Keyboard, then try again.")
        }
        let q = SFSpeechAudioBufferRecognitionRequest(); q.requiresOnDeviceRecognition = true; q.shouldReportPartialResults = true; q.contextualStrings = ["Where are my keys", "Where is my phone", "glasses", "wallet", "passport"]
        try AVAudioSession.sharedInstance().setCategory(.playAndRecord, mode: .measurement, options: [.duckOthers, .defaultToSpeaker])
        try AVAudioSession.sharedInstance().setActive(true)
        engine = AVAudioEngine()                              // a used one remembers the sound format from before an answer was spoken
        let node = engine.inputNode, format = node.outputFormat(forBus: 0)
        guard format.sampleRate > 0 else { throw EngineError("The microphone is busy. Try again in a moment.") }
        node.installTap(onBus: 0, bufferSize: 1024, format: format, block: Ears.feed(q))
        engine.prepare(); try engine.start()
        request = q; heard = ""; listening = true
        task = r.recognitionTask(with: q) { @Sendable [weak self] result, _ in
            guard let t = result?.bestTranscription.formattedString else { return }
            Task { @MainActor in if self?.request === q { self?.heard = t } }
        }
        var last = "", quiet = 0.0, total = 0.0
        while listening, total < 20, !(heard.isEmpty ? quiet > 6 : quiet > 1.4) {
            try? await Task.sleep(for: .milliseconds(200)); total += 0.2
            if heard == last { quiet += 0.2 } else { last = heard; quiet = 0 }
        }
        stop()
        return heard.isEmpty ? nil : heard
    }
    nonisolated private static func feed(_ q: SFSpeechAudioBufferRecognitionRequest) -> AVAudioNodeTapBlock { { b, _ in q.append(b) } }     // runs on the sound thread
    func stop() {
        guard listening else { return }
        listening = false; engine.stop(); engine.inputNode.removeTap(onBus: 0); request?.endAudio(); task?.finish(); task = nil; request = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }
}

final class Voice: NSObject, AVSpeechSynthesizerDelegate {
    private let mouth = AVSpeechSynthesizer()
    override init() { super.init(); mouth.delegate = self }
    /// Music from other apps gets its volume back.
    func speechSynthesizer(_: AVSpeechSynthesizer, didFinish _: AVSpeechUtterance) { try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation) }
    func say(_ text: String) {
        mouth.stopSpeaking(at: .immediate)
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio, options: .duckOthers)
        let u = AVSpeechUtterance(string: text); u.voice = AVSpeechSynthesisVoice(language: Locale.current.language.languageCode?.identifier == "en" ? Locale.current.identifier(.bcp47) : "en-US") ?? AVSpeechSynthesisVoice(language: "en-US")
        mouth.speak(u)
    }
    func quiet() { mouth.stopSpeaking(at: .immediate) }
}

/// Where this iPhone is, for photos and videos taken in the app. Only while the camera is in use.
final class Here: NSObject, CLLocationManagerDelegate {
    private let m = CLLocationManager(); private var last: CLLocation?, wanted = false
    override init() { super.init(); m.delegate = self; m.desiredAccuracy = kCLLocationAccuracyNearestTenMeters }
    func start() { wanted = true; if m.authorizationStatus == .notDetermined { m.requestWhenInUseAuthorization() }; m.startUpdatingLocation() }
    func stop() { wanted = false; m.stopUpdatingLocation() }
    var origin: Origin {
        guard let l = last, -l.timestamp.timeIntervalSinceNow < 300, l.horizontalAccuracy >= 0, l.horizontalAccuracy < 500 else { return Origin(date: Date()) }
        return Origin(date: Date(), lat: l.coordinate.latitude, lon: l.coordinate.longitude)
    }
    func locationManager(_: CLLocationManager, didUpdateLocations l: [CLLocation]) { last = l.last }
    func locationManager(_: CLLocationManager, didFailWithError _: Error) {}
    func locationManagerDidChangeAuthorization(_ m: CLLocationManager) { if wanted, [.authorizedWhenInUse, .authorizedAlways].contains(m.authorizationStatus) { m.startUpdatingLocation() } }
}

/// The live camera: hands over the sharpest picture of the last seconds, if something changed.
final class Eyes: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let session = AVCaptureSession()
    private let line = DispatchQueue(label: "camera"), context = CIContext(), output = AVCaptureVideoDataOutput(); private var turn: AVCaptureDevice.RotationCoordinator?
    private var last = Date.distantPast, best: (Double, CGImage)?, kept: [UInt8]?, newest: CGImage?

    func start() async throws {
        guard await AVCaptureDevice.requestAccess(for: .video) else { throw EngineError("I need the camera. Allow it in Settings › Apps › Last Seen.") }
        guard let d = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back), let i = try? AVCaptureDeviceInput(device: d) else { throw EngineError("The camera could not be opened.") }
        await withCheckedContinuation { k in line.async { [self] in
            if session.inputs.isEmpty {
                session.beginConfiguration(); session.sessionPreset = .hd1280x720
                if session.canAddInput(i) { session.addInput(i) }
                output.alwaysDiscardsLateVideoFrames = true; output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]; output.setSampleBufferDelegate(self, queue: line)
                if session.canAddOutput(output) { session.addOutput(output) }
                session.commitConfiguration(); turn = AVCaptureDevice.RotationCoordinator(device: d, previewLayer: nil)
            }
            best = nil; kept = nil; newest = nil; session.startRunning(); k.resume()
        } }
    }
    func stop() { line.async { [self] in session.stopRunning(); best = nil; newest = nil } }
    /// nil: nothing new to look at.
    func changed() async -> CGImage? {
        await withCheckedContinuation { k in line.async { [self] in
            guard let b = best?.1 else { return k.resume(returning: nil) }
            best = nil; let g = Media.gray(b, 64, 36)
            if Media.same(kept, g) { return k.resume(returning: nil) }
            kept = g; k.resume(returning: b)
        } }
    }
    func now() async -> CGImage? { await withCheckedContinuation { k in line.async { [self] in k.resume(returning: newest) } } }

    func captureOutput(_: AVCaptureOutput, didOutput b: CMSampleBuffer, from c: AVCaptureConnection) {
        guard -last.timeIntervalSinceNow > 0.5, let p = CMSampleBufferGetImageBuffer(b) else { return }
        last = Date()
        if let a = turn?.videoRotationAngleForHorizonLevelCapture, c.isVideoRotationAngleSupported(a), c.videoRotationAngle != a { c.videoRotationAngle = a; return }
        let i = CIImage(cvPixelBuffer: p); guard let g = context.createCGImage(i, from: i.extent) else { return }
        newest = g; let s = Media.sharpness(g); if s > best?.0 ?? -1 { best = (s, g) }
    }
}

struct Preview: UIViewRepresentable {
    let session: AVCaptureSession
    final class V: UIView {
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var preview: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }
        var turn: AVCaptureDevice.RotationCoordinator?
        override func layoutSubviews() {
            super.layoutSubviews()
            if turn == nil, let d = (preview.session?.inputs.first as? AVCaptureDeviceInput)?.device { turn = .init(device: d, previewLayer: preview) }
            if let a = turn?.videoRotationAngleForHorizonLevelPreview, let c = preview.connection, c.isVideoRotationAngleSupported(a) { c.videoRotationAngle = a }
        }
    }
    func makeUIView(context: Context) -> V { let v = V(); v.preview.session = session; v.preview.videoGravity = .resizeAspect; return v }
    func updateUIView(_ v: V, context: Context) { v.setNeedsLayout() }
}
