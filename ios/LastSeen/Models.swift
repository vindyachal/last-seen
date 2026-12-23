import CryptoKit
import Foundation

struct ModelFile {
    let name: String, size: Int64, sha256: String
    var address: URL { URL(string: "https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/52d6c8ffea26cc873ac5ad116f8631268d7eb503/\(name)")! }

    static let language = ModelFile(name: "Qwen3VL-2B-Instruct-Q4_K_M.gguf", size: 1_107_409_952, sha256: "089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae")
    static let vision = ModelFile(name: "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf", size: 445_053_216, sha256: "f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82")
    static let all = [language, vision]

    static var folder: URL {
        var f = URL.applicationSupportDirectory.appending(path: "models")
        try? FileManager.default.createDirectory(at: f, withIntermediateDirectories: true)
        var v = URLResourceValues(); v.isExcludedFromBackup = true; try? f.setResourceValues(v)      // it can always be downloaded again
        return f
    }
    var file: URL { Self.folder.appending(path: name) }
    var isHere: Bool { ((try? FileManager.default.attributesOfItem(atPath: file.path)[.size]) as? Int64) == size }

    func matches(_ url: URL) throws -> Bool {
        let h = try FileHandle(forReadingFrom: url); defer { try? h.close() }
        var sha = SHA256()
        while try autoreleasepool(invoking: { () -> Bool in
            guard let d = try h.read(upToCount: 8 << 20), !d.isEmpty else { return false }
            sha.update(data: d); return true
        }) {}
        return sha.finalize().map { String(format: "%02x", $0) }.joined() == sha256
    }
}

/// Fetches the AI once, over Wi-Fi. After that the app needs no internet.
final class Downloader: NSObject, URLSessionDownloadDelegate {
    private var progress: (Int64) -> Void = { _ in }, done: CheckedContinuation<URL, Error>?
    private var resume: [String: Data] = [:]

    func fetch(_ m: ModelFile, progress: @escaping (Int64) -> Void) async throws {
        self.progress = progress
        let c = URLSessionConfiguration.default; c.allowsCellularAccess = false; c.waitsForConnectivity = true
        let session = URLSession(configuration: c, delegate: self, delegateQueue: nil); defer { session.finishTasksAndInvalidate() }
        let saved = resume.removeValue(forKey: m.name)
        do {
            let got = try await withCheckedThrowingContinuation { k in
                done = k; (saved.map(session.downloadTask(withResumeData:)) ?? session.downloadTask(with: m.address)).resume()
            }
            defer { try? FileManager.default.removeItem(at: got) }
            guard try m.matches(got) else { throw EngineError("The download was damaged. Please try again.") }
            try? FileManager.default.removeItem(at: m.file)
            try FileManager.default.moveItem(at: got, to: m.file)
        } catch {
            resume[m.name] = (error as NSError).userInfo[NSURLSessionDownloadTaskResumeData] as? Data      // go on from here next time
            throw error
        }
    }
    func urlSession(_ s: URLSession, downloadTask: URLSessionDownloadTask, didWriteData: Int64, totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) { progress(totalBytesWritten) }
    func urlSession(_ s: URLSession, downloadTask t: URLSessionDownloadTask, didFinishDownloadingTo url: URL) {
        let code = (t.response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else { return finish(.failure(EngineError("The download site answered with error \(code). Try again later."))) }
        let kept = ModelFile.folder.appending(path: UUID().uuidString + ".part")
        finish(Result { try FileManager.default.moveItem(at: url, to: kept); return kept })
    }
    func urlSession(_ s: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) { if let error { finish(.failure(error)) } }
    private func finish(_ r: Result<URL, Error>) { let k = done; done = nil; k?.resume(with: r) }
}
