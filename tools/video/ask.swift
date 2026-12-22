// Asks macOS about a video: does it play, may it go into Photos, and does it give a picture?
import AVFoundation
let a = AVURLAsset(url: URL(fileURLWithPath: CommandLine.arguments[1]))
var said: [String] = []
if a.isPlayable { said.append("plays") }
if a.isCompatibleWithSavedPhotosAlbum { said.append("photos") }
if (try? AVAssetImageGenerator(asset: a).copyCGImage(at: CMTime(seconds: 1, preferredTimescale: 600), actualTime: nil)) != nil { said.append("picture") }
print(said.isEmpty ? "refused" : said.joined(separator: " "))
