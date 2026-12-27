import AppKit
import Foundation

/// Menu bar for the Mac daemon. The daemon still runs if this app is not open.
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var item: NSStatusItem?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.title = "airlie"
        self.item = item
        rebuild()
    }

    private func rebuild() {
        let menu = NSMenu()
        let status = run(["status"])
        let paused = status.contains("\"paused\": true")
        menu.addItem(withTitle: paused ? "Paused" : "Running", action: nil, keyEquivalent: "")
        menu.addItem(withTitle: paused ? "Resume" : "Pause", action: #selector(togglePause), keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(withTitle: "Repositories", action: nil, keyEquivalent: "")
        for line in repos(from: status) {
            menu.addItem(withTitle: line, action: nil, keyEquivalent: "")
        }
        menu.addItem(.separator())
        menu.addItem(withTitle: "Standing rules", action: nil, keyEquivalent: "")
        for line in rules() {
            menu.addItem(withTitle: line, action: nil, keyEquivalent: "")
        }
        menu.addItem(.separator())
        menu.addItem(withTitle: "Waiting pushes", action: nil, keyEquivalent: "")
        for id in pushes() {
            let entry = NSMenuItem(title: "Approve \(id)", action: #selector(approvePush(_:)), keyEquivalent: "")
            entry.representedObject = id
            menu.addItem(entry)
        }
        menu.addItem(.separator())
        menu.addItem(withTitle: "Recent activity", action: nil, keyEquivalent: "")
        for line in activity() {
            menu.addItem(withTitle: line, action: nil, keyEquivalent: "")
        }
        menu.addItem(.separator())
        menu.addItem(withTitle: "Refresh", action: #selector(refresh), keyEquivalent: "r")
        menu.addItem(withTitle: "Quit", action: #selector(quit), keyEquivalent: "q")
        item?.menu = menu
        item?.button?.title = paused ? "airlie paused" : "airlie"
    }

    @objc private func togglePause() {
        let paused = run(["status"]).contains("\"paused\": true")
        _ = run([paused ? "resume" : "pause"])
        rebuild()
    }

    @objc private func approvePush(_ sender: NSMenuItem) {
        guard let id = sender.representedObject as? String else { return }
        _ = run(["approve-push", id])
        rebuild()
    }

    @objc private func refresh() { rebuild() }

    @objc private func quit() { NSApp.terminate(nil) }

    private func repos(from status: String) -> [String] {
        guard let data = status.data(using: .utf8),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let repos = json["repos"] as? [String]
        else { return ["none"] }
        return repos.isEmpty ? ["none"] : repos
    }

    private func rules() -> [String] {
        let home = deviceHome()
        let path = home.appendingPathComponent("rules.json")
        guard let data = try? Data(contentsOf: path),
              let rows = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]]
        else { return ["none"] }
        let lines = rows.map { row in
            let program = row["program"] as? String ?? ""
            let args = (row["args"] as? [String] ?? []).joined(separator: " ")
            let repo = row["repo"] as? String ?? ""
            return "\(program) \(args) · \(repo)"
        }
        return lines.isEmpty ? ["none"] : lines
    }

    private func pushes() -> [String] {
        let text = run(["pushes"])
        guard let data = text.data(using: .utf8),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return [] }
        return json.keys.sorted()
    }

    private func activity() -> [String] {
        let lines = run(["activity"]).split(separator: "\n").map(String.init)
        return lines.isEmpty ? ["none"] : Array(lines.prefix(8))
    }

    private func deviceHome() -> URL {
        if let custom = ProcessInfo.processInfo.environment["AIRLIE_DEVICE_HOME"] {
            return URL(fileURLWithPath: custom)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/state/airlie/device")
    }

    private func run(_ args: [String]) -> String {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        task.arguments = ["airlie", "device"] + args
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = pipe
        do {
            try task.run()
            task.waitUntilExit()
        } catch {
            return ""
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        return String(data: data, encoding: .utf8) ?? ""
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
