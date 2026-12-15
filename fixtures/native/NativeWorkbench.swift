import Cocoa
import Foundation

func jsonEscape(_ s: String) -> String {
    var out = ""
    for ch in s.unicodeScalars {
        switch ch {
        case "\\": out += "\\\\"
        case "\"": out += "\\\""
        case "\n": out += "\\n"
        case "\r": out += "\\r"
        case "\t": out += "\\t"
        default: out.unicodeScalars.append(ch)
        }
    }
    return out
}

final class WorkbenchDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    var window: NSWindow!
    var episode = "manual"
    var seed = 1
    var stateDir = "/tmp/slipstream-native-state"
    var projectField: NSTextField!
    var amountField: NSTextField!
    var normalRadio: NSButton!
    var highRadio: NSButton!
    var criticalRadio: NSButton!
    var reviewCheck: NSButton!
    var statusLabel: NSTextField!
    var confirmWindow: NSWindow?
    var priority = "Normal"
    var initialProject = ""
    var initialAmount = ""
    var initialPriority = ""
    var initialReview = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--episode"), i + 1 < args.count { episode = args[i + 1] }
        if let i = args.firstIndex(of: "--seed"), i + 1 < args.count { seed = Int(args[i + 1]) ?? seed }
        if let i = args.firstIndex(of: "--state-dir"), i + 1 < args.count { stateDir = args[i + 1] }
        if let i = args.firstIndex(of: "--initial-project"), i + 1 < args.count { initialProject = args[i + 1] }
        if let i = args.firstIndex(of: "--initial-amount"), i + 1 < args.count { initialAmount = args[i + 1] }
        if let i = args.firstIndex(of: "--initial-priority"), i + 1 < args.count { initialPriority = args[i + 1] }
        if args.contains("--initial-review") { initialReview = true }
        try? FileManager.default.createDirectory(atPath: stateDir, withIntermediateDirectories: true)
        window = NSWindow(contentRect: NSRect(x: 260, y: 220, width: 560, height: 390), styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
        window.title = "Slipstream Native Workbench"
        window.delegate = self
        let view = NSView(frame: window.contentView!.bounds)
        view.autoresizingMask = [.width, .height]
        window.contentView = view

        func label(_ text: String, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat) -> NSTextField {
            let l = NSTextField(labelWithString: text)
            l.frame = NSRect(x: x, y: y, width: w, height: 22)
            l.font = NSFont.systemFont(ofSize: 13)
            view.addSubview(l)
            return l
        }
        func field(_ identifier: String, _ x: CGFloat, _ y: CGFloat, _ w: CGFloat) -> NSTextField {
            let f = NSTextField(frame: NSRect(x: x, y: y, width: w, height: 25))
            f.setAccessibilityIdentifier(identifier)
            f.setAccessibilityLabel(identifier)
            view.addSubview(f)
            return f
        }
        label("Project name", 28, 330, 130)
        projectField = field("project-name-field", 150, 328, 330)
        label("Amount", 28, 292, 130)
        amountField = field("amount-field", 150, 290, 180)
        label("Priority", 28, 252, 130)
        normalRadio = NSButton(radioButtonWithTitle: "Normal", target: self, action: #selector(radioChanged(_:)))
        normalRadio.frame = NSRect(x: 150, y: 248, width: 90, height: 24)
        normalRadio.state = .on
        normalRadio.setAccessibilityIdentifier("priority-normal")
        highRadio = NSButton(radioButtonWithTitle: "High", target: self, action: #selector(radioChanged(_:)))
        highRadio.frame = NSRect(x: 250, y: 248, width: 80, height: 24)
        highRadio.setAccessibilityIdentifier("priority-high")
        criticalRadio = NSButton(radioButtonWithTitle: "Critical", target: self, action: #selector(radioChanged(_:)))
        criticalRadio.frame = NSRect(x: 340, y: 248, width: 90, height: 24)
        criticalRadio.setAccessibilityIdentifier("priority-critical")
        for b in [normalRadio, highRadio, criticalRadio] { view.addSubview(b!) }
        reviewCheck = NSButton(checkboxWithTitle: "Requires senior review", target: self, action: #selector(checkChanged(_:)))
        reviewCheck.frame = NSRect(x: 150, y: 210, width: 220, height: 24)
        reviewCheck.setAccessibilityIdentifier("senior-review-checkbox")
        view.addSubview(reviewCheck)
        projectField.stringValue = initialProject
        amountField.stringValue = initialAmount
        reviewCheck.state = initialReview ? .on : .off
        if !initialPriority.isEmpty {
            priority = initialPriority
            normalRadio.state = priority == "Normal" ? .on : .off
            highRadio.state = priority == "High" ? .on : .off
            criticalRadio.state = priority == "Critical" ? .on : .off
        }
        let validate = NSButton(title: "Validate", target: self, action: #selector(validatePressed(_:)))
        validate.frame = NSRect(x: 150, y: 160, width: 110, height: 32)
        validate.setAccessibilityIdentifier("validate-button")
        view.addSubview(validate)
        let submit = NSButton(title: "Submit work order", target: self, action: #selector(submitPressed(_:)))
        submit.frame = NSRect(x: 280, y: 160, width: 170, height: 32)
        submit.setAccessibilityIdentifier("submit-button")
        submit.keyEquivalent = "\r"
        view.addSubview(submit)
        statusLabel = NSTextField(wrappingLabelWithString: "Ready")
        statusLabel.frame = NSRect(x: 28, y: 95, width: 485, height: 45)
        statusLabel.setAccessibilityIdentifier("status-label")
        view.addSubview(statusLabel)
        let fixture = NSTextField(labelWithString: "Synthetic native fixture; no owner data")
        fixture.frame = NSRect(x: 28, y: 30, width: 480, height: 20)
        fixture.font = NSFont.systemFont(ofSize: 10)
        fixture.textColor = .secondaryLabelColor
        view.addSubview(fixture)
        writeEvent("launch", extra: "")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func priorityValue() -> String { return priority }
    func reviewed() -> Bool { return reviewCheck.state == .on }

    func writeEvent(_ kind: String, extra: String) {
        let path = (stateDir as NSString).appendingPathComponent("events.jsonl")
        let line = "{\"ts\":\(Date().timeIntervalSince1970),\"episode\":\"\(jsonEscape(episode))\",\"kind\":\"\(kind)\"" + extra + "}\n"
        if let data = line.data(using: .utf8) {
            if FileManager.default.fileExists(atPath: path), let h = FileHandle(forWritingAtPath: path) {
                h.seekToEndOfFile(); h.write(data); try? h.close()
            } else {
                try? data.write(to: URL(fileURLWithPath: path))
            }
        }
    }

    func writeSubmission() {
        let payload = "{\"ok\":true,\"episode\":\"\(jsonEscape(episode))\",\"project\":\"\(jsonEscape(projectField.stringValue))\",\"amount\":\"\(jsonEscape(amountField.stringValue))\",\"priority\":\"\(priorityValue())\",\"senior_review\":\(reviewed())}"
        let path = (stateDir as NSString).appendingPathComponent("submission.json")
        try? payload.data(using: .utf8)?.write(to: URL(fileURLWithPath: path))
        writeEvent("submit", extra: ",\"project\":\"\(jsonEscape(projectField.stringValue))\"")
    }

    @objc func radioChanged(_ sender: NSButton) {
        priority = sender.title
        normalRadio.state = sender == normalRadio ? .on : .off
        highRadio.state = sender == highRadio ? .on : .off
        criticalRadio.state = sender == criticalRadio ? .on : .off
        statusLabel.stringValue = "Priority set to \(priority)"
        writeEvent("priority", extra: ",\"priority\":\"\(priority)\"")
    }
    @objc func checkChanged(_ sender: NSButton) {
        statusLabel.stringValue = reviewed() ? "Senior review required" : "Senior review cleared"
        writeEvent("review", extra: ",\"senior_review\":\(reviewed())")
    }
    @objc func validatePressed(_ sender: NSButton) {
        let missing = projectField.stringValue.isEmpty || amountField.stringValue.isEmpty
        statusLabel.stringValue = missing ? "Validation failed: complete project and amount" : "Validation passed for \(projectField.stringValue)"
        writeEvent("validate", extra: ",\"valid\":\(!missing)")
    }
    @objc func submitPressed(_ sender: NSButton) {
        if projectField.stringValue.isEmpty || amountField.stringValue.isEmpty {
            statusLabel.stringValue = "Cannot submit: complete project and amount"
            writeEvent("submit_rejected", extra: "")
            return
        }
        statusLabel.stringValue = "Confirmation required"
        writeEvent("submit_open", extra: "")
        showConfirm()
    }
    func showConfirm() {
        let w = NSWindow(contentRect: NSRect(x: 390, y: 360, width: 360, height: 160), styleMask: [.titled], backing: .buffered, defer: false)
        w.title = "Confirm native submission"
        let v = NSView(frame: w.contentView!.bounds)
        v.autoresizingMask = [.width, .height]
        w.contentView = v
        let text = NSTextField(wrappingLabelWithString: "Submit \(projectField.stringValue) for $\(amountField.stringValue) with \(priority) priority?")
        text.frame = NSRect(x: 20, y: 86, width: 315, height: 48)
        v.addSubview(text)
        let cancel = NSButton(title: "Go back", target: self, action: #selector(cancelConfirm(_:)))
        cancel.frame = NSRect(x: 75, y: 25, width: 105, height: 32)
        cancel.setAccessibilityIdentifier("cancel-confirm-button")
        v.addSubview(cancel)
        let confirm = NSButton(title: "Confirm submission", target: self, action: #selector(confirmPressed(_:)))
        confirm.frame = NSRect(x: 195, y: 25, width: 145, height: 32)
        confirm.setAccessibilityIdentifier("confirm-button")
        v.addSubview(confirm)
        confirmWindow = w
        w.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
    @objc func cancelConfirm(_ sender: NSButton) {
        confirmWindow?.close(); confirmWindow = nil
        statusLabel.stringValue = "Confirmation cancelled"
        writeEvent("confirm_cancel", extra: "")
    }
    @objc func confirmPressed(_ sender: NSButton) {
        writeSubmission()
        confirmWindow?.close(); confirmWindow = nil
        statusLabel.stringValue = "Submitted \(projectField.stringValue)"
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { return true }
}

let app = NSApplication.shared
let delegate = WorkbenchDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
