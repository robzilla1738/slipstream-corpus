import CoreGraphics
import Foundation

let owner = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ""
guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] else { exit(1) }
for window in list {
    let ownerName = window[kCGWindowOwnerName as String] as? String ?? ""
    let layer = window[kCGWindowLayer as String] as? Int ?? 999
    if ownerName == owner && layer == 0, let number = window[kCGWindowNumber as String] as? Int {
        let bounds = window[kCGWindowBounds as String] as? [String: Any] ?? [:]
        print("\(number) \(bounds["X"] ?? 0) \(bounds["Y"] ?? 0) \(bounds["Width"] ?? 0) \(bounds["Height"] ?? 0)")
        exit(0)
    }
}
exit(2)
