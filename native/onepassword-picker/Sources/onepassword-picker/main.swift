import AppKit
import PickerCore
import SwiftUI

func end(_ outcome: Outcome) -> Never { print(outcome.text); exit(outcome.exitCode) }

var names: [String] = [], file: String?, account: String?
var arguments = CommandLine.arguments.dropFirst()
while let argument = arguments.popFirst() {
    switch argument {
    case "--file": file = arguments.popFirst()
    case "--account": account = arguments.popFirst()
    default: names.append(argument)
    }
}
guard let file, !names.isEmpty, Set(names).count == names.count, names.allSatisfy(EnvFile.isName) else {
    print("usage: onepassword-picker --file ~/.config/<tool>/<name>.env [--account <1Password account>] NAME [NAME ...]")
    exit(2)
}
guard PrivateTerminal.enter() else { end(Outcome(failed: names, reason: "could not open a private terminal")) }
signal(SIGPIPE, SIG_IGN)

var home = NSHomeDirectory()
var op = ["/opt/homebrew/bin/op", "/usr/local/bin/op"].first(where: FileManager.default.isExecutableFile)
#if DEBUG // The fake 1Password used by the tests. Release builds do not read these.
let test = ProcessInfo.processInfo.environment
home = test["PICKER_TEST_HOME"] ?? home
op = test["PICKER_TEST_OP"] ?? op
#endif
guard let op else { end(Outcome(failed: names, reason: "1Password CLI (op) is not installed")) }

final class Delegate: NSObject, NSWindowDelegate {
    let model: PickerModel
    init(_ model: PickerModel) { self.model = model }
    func windowShouldClose(_ sender: NSWindow) -> Bool { MainActor.assumeIsolated { model.cancel() }; return false }
}

@MainActor func showWindow(_ op: String, _ file: String) throws {
    let onePassword = OnePassword(op: op, home: home, account: account)
    let model = try PickerModel(names: names, file: EnvFile(file, home: home), onePassword: onePassword) { end($0) }
    // If the caller goes away, so does the window. Our parent is the caller, or the copy of us that watches it.
    let parent = getppid()
    let caller = DispatchSource.makeProcessSource(identifier: parent, eventMask: .exit, queue: .main)
    caller.setEventHandler { MainActor.assumeIsolated { model.cancel() } }
    caller.resume()
    if getppid() != parent { model.cancel() }

    let app = NSApplication.shared
    app.setActivationPolicy(.regular)
    let window = NSWindow(contentRect: .zero, styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
    window.title = "1Password picker"
    window.contentViewController = NSHostingController(rootView: PickerView(model: model))
    let delegate = Delegate(model)
    window.delegate = delegate
    #if DEBUG
    window.appearance = test["PICKER_TEST_LOOK"].flatMap { NSAppearance(named: $0 == "dark" ? .darkAqua : .aqua) }
    #endif
    window.setContentSize(NSSize(width: 560, height: 640))
    window.center()
    window.makeKeyAndOrderFront(nil)
    app.activate(ignoringOtherApps: true)
    Task { @MainActor in
        await model.load()
        #if DEBUG // Test run: pick "Fake <NAME>" for each key in the open window, then stop there or go on.
        guard let until = test["PICKER_TEST_UNTIL"], !model.items.isEmpty else { return }
        for name in names {
            model.active = name
            if let item = model.items.first(where: { $0.title == "Fake \(name)" }) { model.pick(item) }
        }
        if until == "pick" { return }
        await model.fetch()
        if until == "check" { return }
        model.save()
        model.cancel()
        #endif
    }
    withExtendedLifetime((delegate, caller)) { app.run() }
}

do { try MainActor.assumeIsolated { try showWindow(op, file) } } catch PickerError.failed(let reason) {
    end(Outcome(failed: names, reason: reason))
}
