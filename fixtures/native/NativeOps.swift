import Cocoa

struct FieldSpec: Decodable {
    let key: String
    let label: String
    let type: String
    let options: [String]?
    let initial: String?
    let initial_bool: Bool?
}

struct FixtureSpec: Decodable {
    let title: String
    let episode: String
    let state_dir: String
    let submit_label: String
    let validate_label: String
    let fields: [FieldSpec]
}

final class NativeOpsApp: NSObject, NSApplicationDelegate, NSTextFieldDelegate {
    var spec: FixtureSpec!
    var window: NSWindow!
    var confirmWindow: NSWindow?
    var values: [String: Any] = [:]
    var focusedKey = ""
    var radioButtons: [String: [NSButton]] = [:]
    var stateUrl: URL!
    var eventsUrl: URL!
    var submissionUrl: URL!

    func applicationDidFinishLaunching(_ notification: Notification) {
        parseArgs()
        stateUrl = URL(fileURLWithPath: spec.state_dir).appendingPathComponent("state.json")
        eventsUrl = URL(fileURLWithPath: spec.state_dir).appendingPathComponent("events.jsonl")
        submissionUrl = URL(fileURLWithPath: spec.state_dir).appendingPathComponent("submission.json")
        try? FileManager.default.removeItem(at: stateUrl)
        try? FileManager.default.removeItem(at: eventsUrl)
        try? FileManager.default.removeItem(at: submissionUrl)
        buildWindow()
        writeEvent("launch", extra: [:])
        writeState()
    }

    func parseArgs() {
        var specPath = ""
        var args = Array(CommandLine.arguments.dropFirst())
        while !args.isEmpty {
            let arg = args.removeFirst()
            if arg == "--spec" && !args.isEmpty { specPath = args.removeFirst() }
        }
        guard !specPath.isEmpty, let data = try? Data(contentsOf: URL(fileURLWithPath: specPath)), let decoded = try? JSONDecoder().decode(FixtureSpec.self, from: data) else {
            fatalError("missing or invalid --spec")
        }
        spec = decoded
    }

    func radioOptionWidth(_ option: String) -> CGFloat {
        return max(CGFloat(78), CGFloat(22 + option.count * 8))
    }

    func radioRowCount(_ field: FieldSpec) -> Int {
        var x: CGFloat = 205
        var rows = 1
        for option in field.options ?? [] {
            let width = radioOptionWidth(option)
            if x > 205 && x + width > 620 {
                rows += 1
                x = 205
            }
            x += width + 8
        }
        return rows
    }

    func buildWindow() {
        var layoutHeight: CGFloat = 0
        for field in spec.fields {
            layoutHeight += 42
            if field.type == "radio" {
                layoutHeight += CGFloat(radioRowCount(field) - 1) * 34
            }
        }
        let height = CGFloat(max(300, 150 + Int(layoutHeight)))
        window = NSWindow(contentRect: NSRect(x: 260, y: 220, width: 650, height: height), styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.title = spec.title
        window.isReleasedWhenClosed = false
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 650, height: height))
        window.contentView = content
        let title = NSTextField(labelWithString: spec.title)
        title.font = NSFont.boldSystemFont(ofSize: 17)
        title.frame = NSRect(x: 24, y: height - 38, width: 560, height: 24)
        content.addSubview(title)
        var y = height - 78
        var firstTextInput: NSTextField?
        var textInputs: [NSTextField] = []
        for field in spec.fields {
            let label = NSTextField(labelWithString: field.label)
            label.frame = NSRect(x: 24, y: y + 5, width: 165, height: 20)
            label.alignment = .right
            content.addSubview(label)
            if field.type == "text" {
                let input = NSTextField(frame: NSRect(x: 205, y: y, width: 250, height: 24))
                input.identifier = NSUserInterfaceItemIdentifier(field.key)
                input.stringValue = field.initial ?? ""
                input.delegate = self
                if firstTextInput == nil { firstTextInput = input }
                textInputs.append(input)
                content.addSubview(input)
                values[field.key] = field.initial ?? ""
            } else if field.type == "radio" {
                var x: CGFloat = 205
                var buttons: [NSButton] = []
                var radioY = y
                for option in field.options ?? [] {
                    let width = radioOptionWidth(option)
                    if x > 205 && x + width > 620 {
                        radioY -= 34
                        x = 205
                    }
                    let button = NSButton(radioButtonWithTitle: option, target: self, action: #selector(radioChanged(_:)))
                    button.identifier = NSUserInterfaceItemIdentifier(field.key + ":" + option)
                    button.frame = NSRect(x: x, y: radioY, width: width, height: 24)
                    button.state = (field.initial == option) ? .on : .off
                    content.addSubview(button)
                    buttons.append(button)
                    x += width + 8
                }
                radioButtons[field.key] = buttons
                values[field.key] = field.initial ?? ""
            } else if field.type == "checkbox" {
                let button = NSButton(checkboxWithTitle: field.label, target: self, action: #selector(checkChanged(_:)))
                button.identifier = NSUserInterfaceItemIdentifier(field.key)
                button.frame = NSRect(x: 205, y: y, width: 300, height: 24)
                button.state = (field.initial_bool ?? false) ? .on : .off
                content.addSubview(button)
                values[field.key] = field.initial_bool ?? false
            }
            y -= 42
            if field.type == "radio" {
                y -= CGFloat(radioRowCount(field) - 1) * 34
            }
        }
        for index in 0..<textInputs.count {
            textInputs[index].nextKeyView = textInputs[(index + 1) % textInputs.count]
        }
        let validate = NSButton(title: spec.validate_label, target: self, action: #selector(validatePressed))
        validate.frame = NSRect(x: 255, y: 24, width: 110, height: 30)
        validate.identifier = NSUserInterfaceItemIdentifier("validate-button")
        content.addSubview(validate)
        let submit = NSButton(title: spec.submit_label, target: self, action: #selector(submitPressed))
        submit.frame = NSRect(x: 375, y: 24, width: 170, height: 30)
        submit.identifier = NSUserInterfaceItemIdentifier("submit-button")
        submit.bezelStyle = .rounded
        content.addSubview(submit)
        if let first = spec.fields.first(where: { $0.type == "text" }) {
            focusedKey = first.key
        }
        Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { _ in
            self.refreshFocusedState()
        }
        window.makeKeyAndOrderFront(nil)
        if !CommandLine.arguments.contains("--no-activate") {
            NSApp.activate(ignoringOtherApps: true)
        }
        if let input = firstTextInput {
            window.makeFirstResponder(input)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                self.window.makeFirstResponder(input)
                self.writeState()
            }
        }
    }

    func currentFocusedKey() -> String {
        if let editor = window.firstResponder as? NSTextView,
           let field = editor.delegate as? NSTextField,
           let id = field.identifier?.rawValue {
            return id
        }
        if let field = window.firstResponder as? NSTextField,
           let id = field.identifier?.rawValue {
            return id
        }
        return focusedKey
    }

    @objc func refreshFocusedState() {
        let current = currentFocusedKey()
        if current != focusedKey {
            focusedKey = current
            writeState()
        }
    }

    func controlTextDidBeginEditing(_ obj: Notification) {
        if let field = obj.object as? NSTextField, let id = field.identifier?.rawValue {
            focusedKey = id
            writeState()
        }
    }

    func controlTextDidChange(_ obj: Notification) {
        if let field = obj.object as? NSTextField, let id = field.identifier?.rawValue {
            values[id] = field.stringValue
            writeEvent("field", extra: ["key": id, "value": field.stringValue])
            writeState()
        }
    }

    @objc func radioChanged(_ sender: NSButton) {
        guard let ident = sender.identifier?.rawValue else { return }
        let parts = ident.split(separator: ":", maxSplits: 1).map(String.init)
        if parts.count == 2 {
            for button in radioButtons[parts[0]] ?? [] where button !== sender {
                button.state = .off
            }
            values[parts[0]] = parts[1]
            writeEvent("radio", extra: ["key": parts[0], "value": parts[1]])
            writeState()
        }
    }

    @objc func checkChanged(_ sender: NSButton) {
        guard let id = sender.identifier?.rawValue else { return }
        values[id] = sender.state == .on
        writeEvent("checkbox", extra: ["key": id, "value": sender.state == .on])
        writeState()
    }

    func validSubmission() -> Bool {
        for field in spec.fields {
            if field.type == "text" {
                if (values[field.key] as? String ?? "").isEmpty { return false }
            } else if field.type == "radio" {
                if (values[field.key] as? String ?? "").isEmpty { return false }
            }
        }
        return true
    }

    @objc func validatePressed() {
        let ok = validSubmission()
        writeEvent("validate", extra: ["valid": ok])
        writeState()
    }

    @objc func submitPressed() {
        guard validSubmission() else {
            writeEvent("submit_rejected", extra: [:])
            return
        }
        writeEvent("submit_open", extra: [:])
        showConfirm()
        writeState()
    }

    func showConfirm() {
        if confirmWindow == nil {
            let panel = NSWindow(contentRect: NSRect(x: 390, y: 360, width: 380, height: 145), styleMask: [.titled], backing: .buffered, defer: false)
            panel.title = "Confirm native submission"
            panel.isReleasedWhenClosed = false
            let view = NSView(frame: NSRect(x: 0, y: 0, width: 380, height: 145))
            panel.contentView = view
            let text = NSTextField(labelWithString: "Confirm episode \(String(spec.episode.suffix(8))): \(spec.title)")
            text.frame = NSRect(x: 22, y: 88, width: 335, height: 35)
            view.addSubview(text)
            let back = NSButton(title: "Go back", target: self, action: #selector(closeConfirm))
            back.frame = NSRect(x: 105, y: 22, width: 100, height: 30)
            view.addSubview(back)
            let confirm = NSButton(title: "Confirm submission", target: self, action: #selector(confirmPressed))
            confirm.frame = NSRect(x: 215, y: 22, width: 145, height: 30)
            view.addSubview(confirm)
            confirmWindow = panel
        }
        confirmWindow?.makeKeyAndOrderFront(nil)
    }

    @objc func closeConfirm() {
        confirmWindow?.orderOut(nil)
        writeState()
    }

    @objc func confirmPressed() {
        var payload: [String: Any] = ["ok": true, "episode": spec.episode, "values": values]
        payload["workflow"] = spec.title
        writeJSON(payload, to: submissionUrl)
        writeEvent("submit", extra: ["ok": true])
        confirmWindow?.orderOut(nil)
        writeState()
    }

    func writeState() {
        let obj: [String: Any] = ["episode": spec.episode, "values": values, "focused": currentFocusedKey(), "confirm_open": confirmWindow?.isVisible ?? false]
        writeJSON(obj, to: stateUrl)
    }

    func writeJSON(_ obj: [String: Any], to url: URL) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) else { return }
        try? data.write(to: url, options: .atomic)
    }

    func writeEvent(_ kind: String, extra: [String: Any]) {
        var obj: [String: Any] = ["ts": Date().timeIntervalSince1970, "episode": spec.episode, "kind": kind]
        for (k, v) in extra { obj[k] = v }
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]), var line = String(data: data, encoding: .utf8) else { return }
        line += "\n"
        if let handle = try? FileHandle(forWritingTo: eventsUrl) {
            handle.seekToEndOfFile(); handle.write(line.data(using: .utf8)!); try? handle.close()
        } else {
            try? line.write(to: eventsUrl, atomically: true, encoding: .utf8)
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
}

let app = NSApplication.shared
let delegate = NativeOpsApp()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
