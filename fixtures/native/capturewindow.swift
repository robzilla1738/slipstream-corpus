import AppKit
import CoreGraphics
import Foundation

if CommandLine.arguments.count < 3 { exit(64) }
guard let rawID = UInt32(CommandLine.arguments[1]) else { exit(64) }
let windowID = CGWindowID(rawID)
let output = CommandLine.arguments[2]
guard let image = CGWindowListCreateImage(.null, .optionIncludingWindow, windowID, [.boundsIgnoreFraming, .bestResolution]) else { exit(2) }
guard let rep = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else { exit(3) }
do { try rep.write(to: URL(fileURLWithPath: output)) } catch { exit(4) }
