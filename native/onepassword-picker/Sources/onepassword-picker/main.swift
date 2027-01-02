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

/// A floating panel that takes the keyboard without bringing a whole app forward, and grows downwards.
final class Panel: NSPanel {
    var press: (PickerCore.Key) -> Bool = { _ in false }
    private let radius: CGFloat = 26
    override var canBecomeKey: Bool { true }

    init() {
        super.init(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        (isOpaque, backgroundColor, hasShadow, hidesOnDeactivate, isMovableByWindowBackground) = (false, .clear, true, false, true)
        (title, level, collectionBehavior) = ("1Password picker", .floating, [.canJoinAllSpaces, .fullScreenAuxiliary])
        let material = NSVisualEffectView()
        (material.material, material.state) = (.menu, .active)
        let mask = NSImage(size: NSSize(width: radius * 2 + 1, height: radius * 2 + 1), flipped: false) { [radius] in
            NSBezierPath(roundedRect: $0, xRadius: radius, yRadius: radius).fill()
            return true
        }
        (mask.capInsets, mask.resizingMode) = (NSEdgeInsets(top: radius, left: radius, bottom: radius, right: radius), .stretch)
        material.maskImage = mask
        contentView = material
    }

    func show(_ view: some View) {
        let host = NSHostingView(rootView: view.overlay(RoundedRectangle(cornerRadius: radius, style: .continuous).strokeBorder(.primary.opacity(0.13))))
        host.sizingOptions = []
        host.autoresizingMask = [.width, .height]
        contentView?.addSubview(host)
    }

    func fit(_ size: CGSize) {
        let screen = (screen ?? .main)?.visibleFrame ?? .zero
        let first = frame.isEmpty // Placed so that the tallest window is in the middle.
        let left = first ? screen.midX - size.width / 2 : frame.minX, top = first ? min(screen.midY + 290, screen.maxY - 20) : frame.maxY
        setFrame(NSRect(x: left, y: top - size.height, width: size.width, height: size.height), display: true)
        invalidateShadow()
    }

    override func sendEvent(_ event: NSEvent) {
        // While an input method composes text, Return and the arrows are its keys.
        guard event.type == .keyDown, (firstResponder as? NSTextView)?.hasMarkedText() != true else { return super.sendEvent(event) }
        let key: PickerCore.Key? = switch event.keyCode {
        case 36, 76: event.modifierFlags.contains(.command) ? .commandEnter : .enter
        case 53: .escape
        case 123: .left
        case 124: .right
        case 125: .down
        case 126: .up
        default: nil
        }
        guard let key else { return super.sendEvent(event) }
        // A held Return must not run on from the last pick into Save.
        if event.isARepeat, key != .up, key != .down, key != .left, key != .right { return }
        if !press(key) { super.sendEvent(event) }
    }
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
    app.setActivationPolicy(.accessory)
    let panel = Panel(), realHome = realpath(home, nil).map { String(cString: $0) } ?? home
    panel.press = model.press
    #if DEBUG
    panel.appearance = test["PICKER_TEST_LOOK"].flatMap { NSAppearance(named: $0 == "dark" ? .darkAqua : .aqua) }
    #endif
    panel.show(PickerView(model: model, caller: Caller(), home: realHome, resize: panel.fit))
    // While 1Password may be asking, this window must not stay on top of it.
    let level = model.$step.sink { panel.level = $0 == .loading || $0 == .fetching ? .normal : .floating }
    panel.orderFrontRegardless() // In front even though another app is active.
    panel.makeKey()
    Task { @MainActor in
        await model.load()
        #if DEBUG // Test run: press these keys in the open window, as a person would. "⌘" stands for Command-Return.
        let codes: [Character: UInt16] = ["↩": 36, "⌘": 36, "⎋": 53, "←": 123, "→": 124, "↓": 125, "↑": 126]
        for key in test["PICKER_TEST_KEYS"] ?? "" {
            repeat { try? await Task.sleep(for: .milliseconds(30)) } while model.step == .fetching // The window redraws between two keys.
            guard let event = NSEvent.keyEvent(
                with: .keyDown, location: .zero, modifierFlags: key == "⌘" ? .command : [], timestamp: 0, windowNumber: panel.windowNumber, context: nil,
                characters: String(key), charactersIgnoringModifiers: String(key), isARepeat: false, keyCode: codes[key] ?? 0) else { continue }
            panel.sendEvent(event)
        }
        #endif
    }
    withExtendedLifetime((level, caller)) { app.run() }
}

do { try MainActor.assumeIsolated { try showWindow(op, file) } } catch PickerError.failed(let reason) {
    end(Outcome(failed: names, reason: reason))
}
