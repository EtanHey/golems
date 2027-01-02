@testable import PickerCore
import XCTest

/// Every test runs against a made-up `op` script and a scratch home. All names and values are invented.
@MainActor final class PickerTests: XCTestCase {
    private var scratch = "", outcome: Outcome?
    private var home: String { scratch + "/home" }
    private var folder: String { home + "/.config/demo" }
    private var file: String { folder + "/demo.env" }
    private let objects = #"{"id":"i1","fields":[{"id":"u","type":"STRING","label":"username","value":"nobody"},{"id":"c","type":"CONCEALED","label":"credential","value":"SENTINEL-one"}]}"#
        + "\n" + #"{"id":"i2","fields":[{"id":"o","type":"OTP","value":"SENTINEL-otp"},{"id":"c","type":"CONCEALED","label":"credential","value":"SENTINEL {two}'s $HOME"}]}"#

    override func setUp() async throws {
        scratch = NSTemporaryDirectory() + "picker-" + UUID().uuidString
        try FileManager.default.createDirectory(atPath: home, withIntermediateDirectories: true)
    }
    override func tearDown() async throws {
        chflags(file, 0)
        try FileManager.default.removeItem(atPath: scratch)
    }

    private func fakeOp(list: String = "cat \"$d/list\"", get: String = "cat \"$d/get\"", items: String? = nil) throws -> String {
        try #"[{"id":"i2","title":"Fake KEY_TWO","vault":{"id":"v","name":"Made up"}},{"id":"i1","title":"Fake KEY_ONE","vault":{"id":"v","name":"Made up"}}]"#
            .write(toFile: scratch + "/list", atomically: true, encoding: .utf8)
        try (items ?? objects).write(toFile: scratch + "/get", atomically: true, encoding: .utf8)
        let script = "#!/bin/sh\nd=\"\(scratch)\"\necho \"$* tty=$(ps -o tty= -p $$) token=${OP_SERVICE_ACCOUNT_TOKEN:-none}\" >> \"$d/calls\"\ncase \"$2\" in list) \(list) ;; get) \(get) ;; esac\n"
        try script.write(toFile: scratch + "/op", atomically: true, encoding: .utf8)
        chmod(scratch + "/op", 0o700)
        return scratch + "/op"
    }
    private func model(_ op: String) throws -> PickerModel {
        try PickerModel(names: ["KEY_ONE", "KEY_TWO"], file: EnvFile("~/.config/demo/demo.env", home: home),
                        onePassword: OnePassword(op: op, home: home, account: nil)) { self.outcome = $0 }
    }
    private func pickBoth(_ model: PickerModel) async {
        await model.load()
        for item in model.items { model.pick(item) } // Sorted by title, so KEY_ONE first.
        await model.fetch()
    }
    private func seed(_ text: String) throws {
        try FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true)
        try text.write(toFile: file, atomically: true, encoding: .utf8)
    }
    private func text() throws -> String { try String(contentsOfFile: file, encoding: .utf8) }
    private func mode(_ path: String) throws -> Int? { try FileManager.default.attributesOfItem(atPath: path)[.posixPermissions] as? Int }
    private func assertRefuses(_ path: String, _ reason: String, line: UInt = #line) {
        XCTAssertThrowsError(try EnvFile(path, home: home).existing(), line: line) { XCTAssertEqual($0 as? PickerError, .failed(reason), line: line) }
    }

    func testSavesSeveralKeysFromEitherOutputShape() async throws {
        for items in [objects, "[" + objects.replacingOccurrences(of: "\n", with: ",") + "]"] {
            try? FileManager.default.removeItem(atPath: folder)
            let model = try model(fakeOp(items: items))
            await pickBoth(model)
            XCTAssertEqual(model.choices("KEY_TWO").map(\.id), ["c"], "one-time passwords are not offered")
            model.save()
            XCTAssertEqual(outcome, Outcome(saved: ["KEY_ONE", "KEY_TWO"]))
            XCTAssertEqual(try text(), "KEY_ONE=SENTINEL-one\nKEY_TWO='SENTINEL {two}'\\''s $HOME'\n")
            XCTAssertEqual(try mode(file), 0o600)
            XCTAssertEqual(try mode(folder), 0o700)
        }
    }

    func testCancelLeavesTheFileAlone() async throws {
        try seed("KEEP=old\n")
        let picked = try model(fakeOp())
        await pickBoth(picked)
        picked.cancel()
        XCTAssertEqual(outcome, Outcome(cancelled: ["KEY_ONE", "KEY_TWO"]))

        outcome = nil
        let prompting = try model(fakeOp(list: "touch \"$d/prompting\"; exec sleep 30"))
        let loading = Task { await prompting.load() }
        while access(scratch + "/prompting", F_OK) != 0 { try await Task.sleep(for: .milliseconds(20)) }
        let start = Date()
        prompting.cancel()
        await loading.value
        XCTAssertLessThan(Date().timeIntervalSince(start), 10, "op is stopped, not waited for")
        XCTAssertEqual(outcome, Outcome(cancelled: ["KEY_ONE", "KEY_TWO"]))
        XCTAssertEqual(try text(), "KEEP=old\n")
    }

    func testDeniedApprovalFailsWithAFixedReason() async throws {
        // More than one pipe of error text: op would hang here if stderr were read after stdout.
        let noisy = "head -c 200000 /dev/zero | tr '\\0' x >&2; echo 'SENTINEL denied' >&2; exit 1"
        let list = try model(fakeOp(list: noisy))
        await list.load()
        XCTAssertEqual(list.message?.hasSuffix("SENTINEL denied"), true, "the window shows op's own words")
        list.cancel()
        XCTAssertEqual(outcome?.text, "failed: KEY_ONE, KEY_TWO (1Password did not return the item list)")
        let get = try model(fakeOp(get: noisy))
        await pickBoth(get)
        get.cancel()
        XCTAssertEqual(outcome?.text, "failed: KEY_ONE, KEY_TWO (1Password did not return the chosen items)")
    }

    func testExistingKeyNeedsAYes() async throws {
        let old = "# mine\nexport KEY_ONE=\"old # one\" # note\nKEEP=x"
        try seed(old)
        let model = try model(fakeOp())
        await pickBoth(model)
        XCTAssertFalse(model.canSave)
        model.save()
        XCTAssertNil(outcome)
        XCTAssertEqual(try text(), old)
        model.replace = ["KEY_ONE"]
        try seed(old + "\nKEY_TWO=late\n") // Appears while the window is open.
        model.save()
        XCTAssertNil(outcome, "the late key is caught under the lock")
        XCTAssertEqual(model.existing, ["KEY_ONE", "KEY_TWO", "KEEP"])
        try seed(old)
        model.replace = ["KEY_ONE", "KEY_TWO"]
        model.save()
        XCTAssertEqual(outcome, Outcome(saved: ["KEY_ONE", "KEY_TWO"]))
        XCTAssertEqual(try text(), "# mine\nexport KEY_ONE=SENTINEL-one # note\nKEEP=x\nKEY_TWO='SENTINEL {two}'\\''s $HOME'\n")
    }

    func testRefusesUnsafeDestinations() throws {
        let shape = "destination must be ~/.config/<tool>/<name>.env", ordinary = "destination is not an ordinary file of yours"
        for path in ["~/.config/demo.env", "~/.config/../demo/a.env", "~/.config/demo/a.txt", "/etc/demo/a.env"] { assertRefuses(path, shape) }
        for line in ["if true; then", "A=1 B=2", "A=$(date)", "A='open", "A=1; rm x"] {
            try seed(line + "\n")
            assertRefuses(file, "destination has a line that is not NAME=value")
        }
        unlink(file)
        mkfifo(file, 0o600)
        assertRefuses(file, ordinary)
        unlink(file)
        symlink(scratch + "/elsewhere", file)
        assertRefuses(file, ordinary)
        symlink(folder, home + "/.config/linked")
        assertRefuses("~/.config/linked/a.env", "destination folder is a link or belongs to someone else")
        mkdir(home + "/.git", 0o700)
        assertRefuses(file, "destination is inside a git repository")
    }

    func testFailedWriteKeepsTheOldFile() throws {
        try seed("KEEP=old\n")
        let target = try EnvFile(file, home: home), failed = PickerError.failed("could not write the destination file")
        let save = { try target.save(["KEY_ONE": String(repeating: "x", count: 5000)], replacing: []) }
        func check() throws {
            XCTAssertThrowsError(try save()) { XCTAssertEqual($0 as? PickerError, failed) }
            XCTAssertEqual(try text(), "KEEP=old\n")
            XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: folder), ["demo.env"])
        }
        chflags(file, UInt32(UF_IMMUTABLE)) // The rename fails.
        try check()
        chflags(file, 0)
        var limit = rlimit()
        getrlimit(RLIMIT_FSIZE, &limit)
        signal(SIGXFSZ, SIG_IGN)
        var small = rlimit(rlim_cur: 1000, rlim_max: limit.rlim_max)
        setrlimit(RLIMIT_FSIZE, &small) // The disk takes only part of the temp file.
        defer { setrlimit(RLIMIT_FSIZE, &limit) }
        try check()
    }

    func testLockedFolderRefuses() throws {
        try seed("KEEP=old\n")
        let other = open(folder, O_RDONLY)
        defer { close(other) }
        flock(other, LOCK_EX)
        XCTAssertThrowsError(try EnvFile(file, home: home).save(["KEY_ONE": "x"], replacing: [])) {
            XCTAssertEqual($0 as? PickerError, .failed("another picker is saving to this folder"))
        }
    }

    /// The real program, with its real window, started the way an agent starts it.
    func testProgramNeverPrintsAValue() throws {
        let program = Process(), output = Pipe()
        program.executableURL = Bundle(for: Self.self).bundleURL.deletingLastPathComponent().appendingPathComponent("onepassword-picker")
        program.arguments = ["--file", file, "KEY_ONE", "KEY_TWO"]
        program.environment = ["PICKER_TEST_HOME": home, "PICKER_TEST_OP": try fakeOp(get: "echo SENTINEL-noise >&2; cat \"$d/get\""),
                               "PICKER_TEST_UNTIL": "save", "OP_SERVICE_ACCOUNT_TOKEN": "made-up"]
        (program.standardOutput, program.standardError) = (output, output)
        try program.run()
        let printed = String(decoding: output.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        program.waitUntilExit()
        XCTAssertEqual(program.terminationStatus, 0)
        XCTAssertTrue(printed.contains("saved: KEY_ONE, KEY_TWO\n"), printed)
        XCTAssertFalse(printed.contains("SENTINEL"))
        XCTAssertTrue(try text().contains("SENTINEL-one"))
        let calls = try String(contentsOfFile: scratch + "/calls", encoding: .utf8).split(separator: "\n")
        XCTAssertEqual(calls.count, 2)
        XCTAssertFalse(calls.contains { $0.contains("SENTINEL") || !$0.contains("token=none") })
        let terminals = Set(calls.compactMap { $0.split(separator: " ").first { $0.hasPrefix("tty=") } })
        XCTAssertEqual(terminals.count, 1, "both calls share one terminal")
        XCTAssertFalse(terminals.contains("tty=??"), "and it is a real one")
    }
}
