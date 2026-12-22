// Asks macOS (AVFoundation, which QuickTime and Photos rely on) whether a video plays and gives a picture
import AVFoundation
let a = AVURLAsset(url: URL(fileURLWithPath: CommandLine.arguments[1]))
var said: [String] = []
if a.isPlayable { said.append("plays") }
if (try? AVAssetImageGenerator(asset: a).copyCGImage(at: CMTime(seconds: 1, preferredTimescale: 600), actualTime: nil)) != nil { said.append("picture") }
print(said.isEmpty ? "refused" : said.joined(separator: " "))
