import Foundation
import ScreenCaptureKit
import AppKit

if CommandLine.arguments.count < 6 { exit(64) }
var x = Double(CommandLine.arguments[1]) ?? 0
var y = Double(CommandLine.arguments[2]) ?? 0
var width = Double(CommandLine.arguments[3]) ?? 0
var height = Double(CommandLine.arguments[4]) ?? 0
let output = CommandLine.arguments[5]
if width <= 0 || height <= 0, let screen = NSScreen.main {
    x = screen.frame.origin.x
    y = screen.frame.origin.y
    width = screen.frame.width
    height = screen.frame.height
}
let rect = CGRect(x: x, y: y, width: width, height: height)
let config = SCScreenshotConfiguration()
config.dynamicRange = .sdr
config.showsCursor = false
config.ignoreShadows = true
config.ignoreClipping = true
let semaphore = DispatchSemaphore(value: 0)
var resultCode: Int32 = 2
SCScreenshotManager.captureScreenshot(rect: rect, configuration: config) { captureOutput, error in
    if error == nil, let image = captureOutput?.sdrImage,
       let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) {
        do {
            try data.write(to: URL(fileURLWithPath: output))
            resultCode = 0
        } catch {
            resultCode = 4
        }
    } else {
        resultCode = 3
    }
    semaphore.signal()
}
if semaphore.wait(timeout: .now() + 5) == .timedOut { exit(4) }
exit(resultCode)
