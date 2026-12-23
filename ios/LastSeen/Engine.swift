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

    func ask(_ prompt: String, about image: CGImage, partial: (String) -> Void = { _ in }) throws -> Answer { try ask(prompt, images: [image], partial: partial) }

    /// Looks at the pictures, if any, and answers. `partial` receives the answer while it is being written.
    /// `grammar` limits the answer to an exact form, so that it can always be read back.
    func ask(_ prompt: String, images: [CGImage], side: Int = 960, limit: Int = 200, grammar: String? = nil, partial: (String) -> Void = { _ in }) throws -> Answer {
        let start = Date()
        var pictures: [OpaquePointer?] = []
        defer { pictures.forEach { mtmd_bitmap_free($0) } }
        for i in images {
            let (pixels, width, height) = try Engine.rgb(i, longestSide: side)
            guard let bitmap = mtmd_bitmap_init(UInt32(width), UInt32(height), pixels) else { throw EngineError("That picture could not be read.") }
            pictures.append(bitmap)
        }
        guard let chunks = mtmd_input_chunks_init() else { throw EngineError("There isn't enough memory for this picture.") }
        defer { mtmd_input_chunks_free(chunks) }

        // a question must not be able to pose as the model's own control words
        let safe = prompt.replacingOccurrences(of: "<|", with: "< |").replacingOccurrences(of: "<__", with: "< __")
        let text = "<|im_start|>user\n" + String(repeating: String(cString: mtmd_default_marker()), count: images.count) + safe + "<|im_end|>\n<|im_start|>assistant\n"
        let code = text.withCString { p -> Int32 in
            var input = mtmd_input_text(text: p, text_len: strlen(p), add_special: true, parse_special: true)
            return mtmd_tokenize(vision, chunks, &input, &pictures, pictures.count)
        }
        guard code == 0 else { throw EngineError("That picture could not be prepared.") }

        llama_memory_clear(llama_get_memory(context), true)
        var past: llama_pos = 0
        guard mtmd_helper_eval_chunks(vision, context, chunks, 0, 0, 1024, true, &past) == 0 else {
            throw EngineError("The AI ran out of memory. Close other apps and try again.")
        }
        let sampler = llama_sampler_chain_init(llama_sampler_chain_default_params())
        defer { llama_sampler_free(sampler) }
        if let grammar {
            guard let g = llama_sampler_init_grammar(vocab, grammar, "root") else { throw EngineError("The answer form is not valid.") }
            llama_sampler_chain_add(sampler, g)
        }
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
        return Answer(text: grammar != nil ? String(decoding: bytes, as: UTF8.self) : Engine.tidy(String(decoding: bytes, as: UTF8.self), cut: count >= limit), looking: first.timeIntervalSince(start),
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

/// What the AI is asked to do beyond a single question.
extension Engine {
    struct Look { var summary: String, items: [String] }

    /// A note for the memory: what is where, and a list of things. A plain form, because strict JSON confuses a small model.
    func describe(_ image: CGImage) throws -> Look {
        let form = #"""
        root ::= "Summary: " [^\n]{1,320} "\nItems: " i (", " i){0,13}
        i ::= [a-zA-Z] [a-zA-Z' -]{1,30}
        """#
        let a = try ask("""
        Describe this picture for a memory diary.
        Summary: one or two short sentences saying what is where. If there is a person, say what they are doing and name anything they hold or show.
        Items: a list of the objects you can see, first anything held in a hand, then the others, including small ones like keys or a phone if they are there. Only name things you clearly see.
        Answer in exactly two lines, one starting with "Summary:" and one starting with "Items:".
        """, images: [image], limit: 260, grammar: form)
        let lines = a.text.components(separatedBy: "\nItems: ")
        let summary = String(lines[0].dropFirst("Summary: ".count)); guard !summary.isEmpty else { throw EngineError("The picture could not be described.") }
        // "No person is visible" would later be found as a sighting of a person
        let said = summary.replacingOccurrences(of: "([.!?])\\s+", with: "$1\n", options: .regularExpression).components(separatedBy: "\n")
        let kept = said.filter { $0.range(of: "\\b(no|not|isn't|aren't)\\b.*\\b(visible|seen|present)\\b|\\b(no one|nobody|no (people|persons?))\\b", options: [.regularExpression, .caseInsensitive]) == nil }
        var once = Set<String>()
        let items = (lines.count > 1 ? lines[1] : "").components(separatedBy: ", ").map { $0.lowercased().trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty && $0.count < 31 && !["none", "n/a"].contains($0) && once.insert($0).inserted }
        return Look(summary: Engine.tidy((kept.isEmpty ? said : kept).joined(separator: " "), cut: summary.count >= 315), items: items)
    }

    /// What happens in a video, from pictures in order.
    func tell(_ frames: [CGImage]) throws -> String {
        let parts = stride(from: 0, to: frames.count, by: 10).map { Array(frames[$0..<min($0 + 10, frames.count)]) }
        let told = try parts.map { try ask("These pictures are from one video, in order. Tell what happens in the video, from start to end, in two to four short sentences. Say what people do and what changes. Only say what you clearly see.", images: $0, side: 512, limit: 220).text }
        if told.count < 2 { return told.first ?? "" }
        let notes = told.enumerated().map { "\($0.offset + 1). \($0.element)" }.joined(separator: "\n")
        return try ask("These notes describe the parts of one video, in order:\n\(notes)\n\nTell what happens in the whole video in three to five short sentences. Use only these notes.", images: [], limit: 260).text
    }

    /// Answers from written memories. nil: they don't hold the answer.
    func recall(_ question: String, notes: [String]) throws -> (Int, String)? {
        let form = #"""
        root ::= "Memory: " [0-9] [0-9]? "\nAnswer: " [^\n]{1,320}
        """#
        let lines = notes.enumerated().map { "Memory \($0.offset + 1): \($0.element)" }.joined(separator: "\n")
        let a = try ask("""
        These are memories from cameras, newest first:
        \(lines)

        Question: \(question)
        Answer in English, in one or two short sentences, using only these memories. If several different things fit, name them all. Never guess.
        Answer in exactly two lines: "Memory:" with the number of the memory that best shows the answer, or 0 if none of them answers the question, and "Answer:" with the answer.
        """, images: [], limit: 160, grammar: form)
        let two = a.text.components(separatedBy: "\nAnswer: ")
        guard two.count == 2, let n = Int(two[0].dropFirst("Memory: ".count)), notes.indices.contains(n - 1) else { return nil }
        return (n - 1, Engine.tidy(two[1], cut: two[1].count >= 315))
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
