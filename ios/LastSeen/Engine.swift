import CoreGraphics
import Foundation
import llama

struct Answer {
    var text: String
    var looking: Double        // seconds until the first word
    var total: Double
    var wordsPerSecond: Double // word pieces ("tokens") written per second
}

struct EngineError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

/// The vision model, running on this device. Use it from one thread at a time (see Brain).
final class Engine {
    private let model: OpaquePointer, context: OpaquePointer, vision: OpaquePointer, vocab: OpaquePointer

    init(model modelFile: URL, vision visionFile: URL) throws {
        llama_backend_init()
        llama_log_set({ _, _, _ in }, nil); mtmd_log_set({ _, _, _ in }, nil); mtmd_helper_log_set({ _, _, _ in }, nil)
        var m = llama_model_default_params(); m.n_gpu_layers = 99
        guard let model = llama_model_load_from_file(modelFile.path, m) else { throw EngineError("The AI could not be loaded.") }
        var c = llama_context_default_params()
        c.n_ctx = 4096; c.n_batch = 1024; c.n_ubatch = 512
        guard let context = llama_init_from_model(model, c) else {
            llama_model_free(model); throw EngineError("There isn't enough memory for the AI. Close other apps and try again.")
        }
        var v = mtmd_context_params_default(); v.use_gpu = true; v.print_timings = false; v.warmup = false
        guard let vision = mtmd_init_from_file(visionFile.path, model, v) else {
            llama_free(context); llama_model_free(model); throw EngineError("The part of the AI that sees could not be loaded.")
        }
        self.model = model; self.context = context; self.vision = vision; vocab = llama_model_get_vocab(model)
    }

    deinit { mtmd_free(vision); llama_free(context); llama_model_free(model) }

    /// Looks at a picture and answers. `partial` receives the answer while it is being written.
    func ask(_ prompt: String, about image: CGImage, limit: Int = 200, partial: (String) -> Void = { _ in }) throws -> Answer {
        let start = Date()
        let (pixels, width, height) = try Engine.rgb(image, longestSide: 960)
        guard let bitmap = mtmd_bitmap_init(UInt32(width), UInt32(height), pixels) else { throw EngineError("That picture could not be read.") }
        defer { mtmd_bitmap_free(bitmap) }
        guard let chunks = mtmd_input_chunks_init() else { throw EngineError("There isn't enough memory for this picture.") }
        defer { mtmd_input_chunks_free(chunks) }

        // a question must not be able to pose as the model's own control words
        let safe = prompt.replacingOccurrences(of: "<|", with: "< |").replacingOccurrences(of: "<__", with: "< __")
        let text = "<|im_start|>user\n" + String(cString: mtmd_default_marker()) + safe + "<|im_end|>\n<|im_start|>assistant\n"
        let code = text.withCString { p -> Int32 in
            var input = mtmd_input_text(text: p, text_len: strlen(p), add_special: true, parse_special: true)
            var pictures: [OpaquePointer?] = [bitmap]
            return mtmd_tokenize(vision, chunks, &input, &pictures, 1)
        }
        guard code == 0 else { throw EngineError("That picture could not be prepared.") }

        llama_memory_clear(llama_get_memory(context), true)
        var past: llama_pos = 0
        guard mtmd_helper_eval_chunks(vision, context, chunks, 0, 0, 1024, true, &past) == 0 else {
            throw EngineError("The AI ran out of memory. Close other apps and try again.")
        }
        let sampler = llama_sampler_chain_init(llama_sampler_chain_default_params())
        defer { llama_sampler_free(sampler) }
        llama_sampler_chain_add(sampler, llama_sampler_init_penalties(llama_vocab_n_tokens(vocab), 64, 1.05, 0, 0))
        llama_sampler_chain_add(sampler, llama_sampler_init_greedy())

        let first = Date()
        var bytes = [UInt8](), count = 0
        while count < limit {
            var token = llama_sampler_sample(sampler, context, -1)
            if llama_vocab_is_eog(vocab, token) { break }
            var piece = [CChar](repeating: 0, count: 256)
            let n = llama_token_to_piece(vocab, token, &piece, 256, 0, false)
            if n > 0 { bytes += piece[..<Int(n)].map { UInt8(bitPattern: $0) } }
            count += 1
            if let soFar = String(bytes: bytes, encoding: .utf8) { partial(soFar) }      // nil in the middle of a letter such as é
            if llama_decode(context, llama_batch_get_one(&token, 1)) != 0 { throw EngineError("The AI stopped halfway. Please try again.") }
        }
        let end = Date(), writing = end.timeIntervalSince(first)
        return Answer(text: Engine.tidy(String(decoding: bytes, as: UTF8.self), cut: count >= limit), looking: first.timeIntervalSince(start),
                      total: end.timeIntervalSince(start), wordsPerSecond: writing > 0 ? Double(count) / writing : 0)
    }

    /// Whole sentences only, if the answer was cut off.
    static func tidy(_ text: String, cut: Bool) -> String {
        var t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        t = t.prefix(1).uppercased() + t.dropFirst()
        guard cut, let whole = t.range(of: "^[\\s\\S]*[.!?](?=\\s)", options: .regularExpression) else { return t }
        return String(t[whole])
    }

    static func rgb(_ image: CGImage, longestSide: Int) throws -> ([UInt8], Int, Int) {
        let k = min(1, Double(longestSide) / Double(max(image.width, image.height)))
        let w = max(32, Int(Double(image.width) * k)), h = max(32, Int(Double(image.height) * k))
        var rgba = [UInt8](repeating: 255, count: w * h * 4)
        let drawn = rgba.withUnsafeMutableBytes { p -> Bool in
            guard let c = CGContext(data: p.baseAddress, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                    bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return false }
            c.interpolationQuality = .high
            c.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
            return true
        }
        guard drawn else { throw EngineError("That picture could not be read.") }
        var out = [UInt8](repeating: 0, count: w * h * 3)
        for i in 0..<(w * h) { out[i * 3] = rgba[i * 4]; out[i * 3 + 1] = rgba[i * 4 + 1]; out[i * 3 + 2] = rgba[i * 4 + 2] }
        return (out, w, h)
    }
}

/// The same instructions as on the Mac.
enum Prompt {
    static func about(_ question: String) -> String {
        let q = plainly(question)
        if q.isEmpty || q.range(of: "^(please )?describe( it| this| the| what)?\\b.{0,30}$", options: [.regularExpression, .caseInsensitive]) != nil {
            return "Describe this picture in two or three short, simple English sentences: the place, what people are doing, and the main things. Only say what you clearly see."
        }
        return "Question about this picture: \(q)\nAnswer in English with one or two short, complete sentences. Only say what you clearly see. If the thing asked about isn't there, say that you don't see it here."
    }

    /// "Hey, where did I put my glasses?" becomes "Where are the glasses?": a small model finds more with simple words.
    static func plainly(_ question: String) -> String {
        func swap(_ s: String, _ pattern: String, _ new: String) -> String {
            s.replacingOccurrences(of: pattern, with: new, options: [.regularExpression, .caseInsensitive])
        }
        let q = swap(question.trimmingCharacters(in: .whitespacesAndNewlines), "^\\W*(hey|hi|hello|ok|please)\\b[\\s,.!]*", "")
        let pattern = "^where (did|have|had) (i|we|you) (put|leave|left|keep|kept|place|placed|drop|dropped|see|seen) (my|our|the) ([\\w ]+?)\\W*$"
        if q.range(of: pattern, options: [.regularExpression, .caseInsensitive]) != nil {
            let thing = swap(q, pattern, "$5")
            return "Where \(thing.hasSuffix("s") ? "are" : "is") the \(thing)?"
        }
        return swap(q, "\\b(my|our)\\b", "the")
    }
}
