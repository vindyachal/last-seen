// Runs the iPhone app's own AI code on the Mac: tests/run.sh
import Foundation
import ImageIO
for (a, b) in [("Hey, where did I put my glasses?", "Where are the glasses?"), ("where have I kept my phone", "Where is the phone?"), ("What is on my table?", "What is on the table?")] { precondition(Prompt.plainly(a) == b, a) }
precondition(Prompt.about("Describe it").hasPrefix("Describe this picture")); precondition(Prompt.about("Is there a cup?").hasPrefix("Question"))
precondition(Engine.tidy("One. Two. Thr", cut: true) == "One. Two."); precondition(Engine.tidy("No", cut: false) == "No")
print("wording ok")
func answers() throws {                         // a function, so that the AI is let go before the program ends
    let a = CommandLine.arguments, models = URL(fileURLWithPath: a[1]), t = Date()
    for m in ModelFile.all where !(try m.matches(models.appending(path: m.name))) { fatalError("damaged: \(m.name)") }
    let checked = Date(), e = try Engine(model: models.appending(path: ModelFile.language.name), vision: models.appending(path: ModelFile.vision.name))
    print(String(format: "files checked in %.1f s, loaded in %.1f s", checked.timeIntervalSince(t), -checked.timeIntervalSinceNow))
    var file = ""
    for x in a[2...] {
        if x.hasSuffix(".jpg") { file = x; continue }
        let image = CGImageSourceCreateImageAtIndex(CGImageSourceCreateWithURL(URL(fileURLWithPath: file) as CFURL, nil)!, 0, nil)!
        var parts = 0; let r = try e.ask(Prompt.about(x), about: image) { _ in parts += 1 }
        print("Q \(x)\n  A \(r.text)", String(format: "[%.1f s, looking %.1f, %.0f/s, %d parts]", r.total, r.looking, r.wordsPerSecond, parts))
    }
}
try answers()
