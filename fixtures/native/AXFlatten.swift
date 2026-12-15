import Cocoa
import ApplicationServices

struct FlatNode: Codable {
    var key: String
    var role: String
    var subrole: String?
    var label: String?
    var value: String?
    var box: [Double]?
    var enabled: Bool?
    var focused: Bool?
    var selected: Bool?
    var collapsed: Bool?
    var parent: String?
    var depth: Int
    var actions: [String]?
    var selected_text_range: [Int]?
    var child_count: Int?
}

struct Flattened: Codable {
    var schema_version: String
    var app: String
    var pid: Int32
    var lossy: Bool
    var truncated: Bool
    var nodes: [FlatNode]
}

let indexForMarker = "AXIndexForTextMarker" as CFString
let maxNodes = 180
let maxDepth = 8
var nodes: [FlatNode] = []
var truncated = false

func copyAttribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    let err = AXUIElementCopyAttributeValue(element, name as CFString, &value)
    return err == .success ? value : nil
}

func stringAttribute(_ element: AXUIElement, _ name: String) -> String? {
    guard let value = copyAttribute(element, name) else { return nil }
    if let s = value as? String { return s }
    if let n = value as? NSNumber { return n.stringValue }
    return nil
}

func boolAttribute(_ element: AXUIElement, _ name: String) -> Bool? {
    guard let value = copyAttribute(element, name), let n = value as? NSNumber else { return nil }
    return n.boolValue
}

func pointAttribute(_ element: AXUIElement, _ name: String) -> CGPoint? {
    guard let value = copyAttribute(element, name), CFGetTypeID(value) == AXValueGetTypeID() else { return nil }
    var point = CGPoint.zero
    return AXValueGetValue(value as! AXValue, .cgPoint, &point) ? point : nil
}

func sizeAttribute(_ element: AXUIElement, _ name: String) -> CGSize? {
    guard let value = copyAttribute(element, name), CFGetTypeID(value) == AXValueGetTypeID() else { return nil }
    var size = CGSize.zero
    return AXValueGetValue(value as! AXValue, .cgSize, &size) ? size : nil
}

func childrenOf(_ element: AXUIElement) -> [AXUIElement] {
    guard let value = copyAttribute(element, "AXChildren"), let children = value as? [AXUIElement] else { return [] }
    return children
}

func actionsOf(_ element: AXUIElement) -> [String] {
    var names: CFArray?
    guard AXUIElementCopyActionNames(element, &names) == .success, let arr = names as? [String] else { return [] }
    return arr.map { $0.replacingOccurrences(of: "AX", with: "").lowercased() }
}

func normalizedRole(_ role: String) -> String {
    var out = role
    if out.hasPrefix("AX") { out.removeFirst(2) }
    var words = ""
    for ch in out {
        if ch.isUppercase && !words.isEmpty { words.append("_") }
        words.append(ch.lowercased())
    }
    return words
}

func truncateText(_ text: String, limit: Int = 500) -> String {
    if text.count <= limit { return text }
    return String(text.prefix(limit)) + "…"
}

func markerRange(_ element: AXUIElement) -> [Int]? {
    guard let rangeValue = copyAttribute(element, "AXSelectedTextMarkerRange"), CFGetTypeID(rangeValue) == AXTextMarkerRangeGetTypeID() else { return nil }
    let range = rangeValue as! AXTextMarkerRange
    let startMarker = AXTextMarkerRangeCopyStartMarker(range)
    let endMarker = AXTextMarkerRangeCopyEndMarker(range)
    func indexFor(_ marker: AXTextMarker) -> Int? {
        var value: CFTypeRef?
        guard AXUIElementCopyParameterizedAttributeValue(element, indexForMarker, marker, &value) == .success, let n = value as? NSNumber else { return nil }
        return n.intValue
    }
    guard let start = indexFor(startMarker), let end = indexFor(endMarker) else { return nil }
    return [start, max(0, end - start)]
}

func interesting(_ role: String, subrole: String?, label: String?, value: String?, actions: [String], collapsed: Bool?) -> Bool {
    if !actions.isEmpty { return true }
    if collapsed != nil { return true }
    if value != nil || label != nil {
        let semantic = ["text_field", "text_area", "button", "checkbox", "radio_button", "pop_up_button", "combo_box", "slider", "table", "row", "cell", "outline", "menu_button", "tab", "static_text", "image", "toolbar", "group", "scroll_area", "splitter", "window", "sheet", "dialog"]
        return semantic.contains(role)
    }
    return false
}

func walk(_ element: AXUIElement, depth: Int, parentGroup: String?, path: String) {
    if nodes.count >= maxNodes { truncated = true; return }
    let roleRaw = stringAttribute(element, "AXRole") ?? "AXUnknown"
    let role = normalizedRole(roleRaw)
    let subroleRaw = stringAttribute(element, "AXSubrole")
    let subrole = subroleRaw.map(normalizedRole)
    var label = stringAttribute(element, "AXTitle") ?? stringAttribute(element, "AXDescription") ?? stringAttribute(element, "AXLabel")
    if label?.isEmpty == true { label = nil }
    var value = stringAttribute(element, "AXValue")
    let secure = (subroleRaw == "AXSecureTextField") || (roleRaw == "AXSecureTextField")
    if secure {
        value = "[[sf:secure_text_field]]"
    } else if let v = value {
        value = truncateText(v)
    }
    let pos = pointAttribute(element, "AXPosition")
    let size = sizeAttribute(element, "AXSize")
    var box: [Double]?
    if let p = pos, let s = size, s.width > 0, s.height > 0 {
        box = [Double(p.x), Double(p.y), Double(p.x + s.width), Double(p.y + s.height)]
    }
    let disclosing = boolAttribute(element, "AXDisclosing")
    let expanded = boolAttribute(element, "AXExpanded")
    let collapsible = ["disclosure_triangle", "outline", "row", "group", "details"].contains(role) || subrole == "disclosure_triangle"
    let collapsed = collapsible && (disclosing == false || expanded == false) ? true : nil
    let actions = actionsOf(element)
    let childCount = childrenOf(element).count
    let isGroup = ["group", "scroll_area", "split_group", "toolbar", "window", "sheet", "dialog", "outline", "table"].contains(role)
    let groupName = label ?? parentGroup
    if interesting(role, subrole: subrole, label: label, value: value, actions: actions, collapsed: collapsed) {
        var node = FlatNode(
            key: path,
            role: role,
            subrole: subrole,
            label: label,
            value: value,
            box: box,
            enabled: boolAttribute(element, "AXEnabled"),
            focused: boolAttribute(element, "AXFocused"),
            selected: boolAttribute(element, "AXSelected"),
            collapsed: collapsed,
            parent: parentGroup,
            depth: depth,
            actions: actions.isEmpty ? nil : actions,
            selected_text_range: markerRange(element),
            child_count: childCount > 0 ? childCount : nil
        )
        if node.label == nil, let v = node.value, v.count <= 80 { node.label = v }
        nodes.append(node)
    }
    if collapsed == true { return }
    if depth >= maxDepth { truncated = true; return }
    let nextParent = isGroup ? groupName : parentGroup
    for (index, child) in childrenOf(element).enumerated() {
        if nodes.count >= maxNodes { truncated = true; return }
        walk(child, depth: depth + 1, parentGroup: nextParent, path: path + "." + String(index))
    }
}

func usage() -> Never {
    FileHandle.standardError.write("usage: AXFlatten <pid-or-app-name>\n".data(using: .utf8)!)
    exit(2)
}

let args = CommandLine.arguments
guard args.count >= 2 else { usage() }
let query = args[1]
var pid: Int32?
var appName = query
if let numeric = Int32(query) {
    pid = numeric
    appName = NSRunningApplication(processIdentifier: numeric)?.localizedName ?? query
} else {
    let matches = NSRunningApplication.runningApplications(withBundleIdentifier: query)
    if let app = matches.first {
        pid = app.processIdentifier
        appName = app.localizedName ?? query
    } else if let app = NSWorkspace.shared.runningApplications.first(where: { ($0.localizedName ?? "").lowercased() == query.lowercased() }) {
        pid = app.processIdentifier
        appName = app.localizedName ?? query
    }
}
guard let appPid = pid else {
    FileHandle.standardError.write("application not running: \(query)\n".data(using: .utf8)!)
    exit(3)
}
let app = AXUIElementCreateApplication(appPid)
walk(app, depth: 0, parentGroup: nil, path: "0")
let out = Flattened(schema_version: "slipstream.ax_flattened.v1", app: appName, pid: appPid, lossy: true, truncated: truncated, nodes: nodes)
let encoder = JSONEncoder()
encoder.outputFormatting = [.sortedKeys]
let data = try encoder.encode(out)
FileHandle.standardOutput.write(data)
FileHandle.standardOutput.write("\n".data(using: .utf8)!)
