import Foundation
import ScreenCaptureKit
import AppKit

// Usage: capturewindow x y width height output [ownerName]
// With ownerName, captures that application's first window directly
// (desktopIndependentWindow filter) so overlapping windows do not occlude it.
// Without ownerName, captures the screen region (legacy behavior).

if CommandLine.arguments.count < 6 { exit(64) }
var x = Double(CommandLine.arguments[1]) ?? 0
var y = Double(CommandLine.arguments[2]) ?? 0
var width = Double(CommandLine.arguments[3]) ?? 0
var height = Double(CommandLine.arguments[4]) ?? 0
let output = CommandLine.arguments[5]
let ownerName = CommandLine.arguments.count > 6 ? CommandLine.arguments[6] : nil
if width <= 0 || height <= 0, let screen = NSScreen.main {
    x = screen.frame.origin.x
    y = screen.frame.origin.y
    width = screen.frame.width
    height = screen.frame.height
}
let rect = CGRect(x: x, y: y, width: width, height: height)

func writeImage(_ image: CGImage) -> Int32 {
    if let data = NSBitmapImageRep(cgImage: image).representation(using: .jpeg, properties: [.compressionFactor: 0.92]) {
        do {
            try data.write(to: URL(fileURLWithPath: output))
            return 0
        } catch {
            return 4
        }
    }
    return 3
}

let semaphore = DispatchSemaphore(value: 0)
var resultCode: Int32 = 2

if let owner = ownerName {
    SCShareableContent.getWithCompletionHandler { content, error in
        guard error == nil, let content = content else {
            resultCode = 3
            semaphore.signal()
            return
        }
        guard let window = content.windows.first(where: { win in
            win.owningApplication?.applicationName == owner && win.frame.width > 40 && win.frame.height > 40 && win.isOnScreen
        }) ?? content.windows.first(where: { win in
            win.owningApplication?.applicationName == owner && win.frame.width > 40 && win.frame.height > 40
        }) else {
            resultCode = 5
            semaphore.signal()
            return
        }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let config = SCStreamConfiguration()
        config.showsCursor = false
        config.captureResolution = .best
        let scale = 1.0 // logical resolution is sufficient: frames are stored at most ~1024px wide
        config.width = Int((window.frame.width * scale).rounded())
        config.height = Int((window.frame.height * scale).rounded())
        config.sourceRect = CGRect(x: 0, y: 0, width: window.frame.width, height: window.frame.height)
        SCScreenshotManager.captureImage(contentFilter: filter, configuration: config) { image, err in
            if err == nil, let image = image {
                resultCode = writeImage(image)
            } else {
                resultCode = 3
            }
            semaphore.signal()
        }
    }
} else {
    let config = SCScreenshotConfiguration()
    config.dynamicRange = .sdr
    config.showsCursor = false
    config.ignoreShadows = true
    config.ignoreClipping = true
    // Capture at logical resolution rather than retina: frames are stored at
    // most 768px wide, so retina capture quadruples encode/decode cost for
    // no training benefit.
    // Frames are stored at most ~1024px wide after downstream resize, so
    // capturing larger only multiplies ScreenCaptureKit encode cost under
    // concurrency. Cap the capture size while preserving aspect.
    let capWidth = 1024.0
    let scale = min(1.0, capWidth / max(rect.width, 1))
    config.width = max(Int((rect.width * scale).rounded()), 1)
    config.height = max(Int((rect.height * scale).rounded()), 1)
    SCScreenshotManager.captureScreenshot(rect: rect, configuration: config) { captureOutput, error in
        if error == nil, let image = captureOutput?.sdrImage {
            resultCode = writeImage(image)
        } else {
            resultCode = 3
        }
        semaphore.signal()
    }
}
if semaphore.wait(timeout: .now() + 6) == .timedOut { exit(4) }
exit(resultCode)
