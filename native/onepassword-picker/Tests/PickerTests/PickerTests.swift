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
            XCTAssertEqual(try text(), "KEY_ONE='SENTINEL-one'\nKEY_TWO='SENTINEL {two}'\\''s $HOME'\n")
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
        XCTAssertEqual(try text(), "# mine\nexport KEY_ONE='SENTINEL-one' # note\nKEEP=x\nKEY_TWO='SENTINEL {two}'\\''s $HOME'\n")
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

    /// What an agent gets when it loads the file, in both shells, after the first save and after a replace.
    func testValuesSurviveAShellLoad() throws {
        let values = ["=ls", "~", "a'\u{301}b", "'", "''x'", "one\ntwo", "pem\r\nend", "$HOME `id` \\ \"!*", "end\\", "{a,b}", "\u{e9} #x", "-n"]
        let names = values.indices.map { "V\($0)" }
        let target = try EnvFile(file, home: home)
        for _ in 1...2 {
            try target.save(Dictionary(uniqueKeysWithValues: zip(names, values)), replacing: try target.existing())
            for shell in [["/bin/bash", "--norc"], ["/bin/zsh", "-f"]] {
                let process = Process(), output = Pipe()
                process.executableURL = URL(fileURLWithPath: shell[0])
                process.arguments = [shell[1], "-c", "set -a; . \"$1\"; printf '%s\\0' " + names.map { "\"$\($0)\"" }.joined(separator: " "), "sh", file]
                process.standardOutput = output
                try process.run()
                let loaded = output.fileHandleForReading.readDataToEndOfFile().split(separator: 0, omittingEmptySubsequences: false).dropLast()
                XCTAssertEqual(loaded.count, values.count, shell[0])
                for (value, got) in zip(values, loaded) { XCTAssertEqual(Array(value.utf8), Array(got), "\(shell[0]) \(value.debugDescription)") }
            }
        }
    }

    func testRefusesAnUnfinishedLine() throws {
        for unfinished in ["KEEP=old\\\n", "KEEP=old\\", "KEEP=old\\\nKEY_ONE=x\n"] {
            try seed(unfinished)
            XCTAssertThrowsError(try EnvFile(file, home: home).save(["KEY_TWO": "x"], replacing: []), unfinished) {
                XCTAssertEqual($0 as? PickerError, .failed("destination has a line that is not NAME=value"))
            }
            XCTAssertEqual(try text(), unfinished)
        }
    }

    func testRefusesWindowsLineEndings() throws {
        try seed("KEEP=old\r\nKEY_ONE=x\r\n")
        assertRefuses(file, "destination has Windows line endings")
    }

    func testLeavesOtherFilesAlone() throws {
        try seed("KEEP=old\n")
        let other = folder + "/.demo.env.picker-tmp"
        try "not ours".write(toFile: other, atomically: true, encoding: .utf8)
        try EnvFile(file, home: home).save(["KEY_ONE": "x"], replacing: [])
        XCTAssertEqual(try? String(contentsOfFile: other, encoding: .utf8), "not ours")
    }

    func testRefusesABareRepository() throws {
        try FileManager.default.createDirectory(atPath: folder + "/objects", withIntermediateDirectories: true)
        try "ref: refs/heads/main\n".write(toFile: folder + "/HEAD", atomically: true, encoding: .utf8)
        assertRefuses(file, "destination is inside a git repository")
    }

    /// op complains at length before it reads a request bigger than a pipe.
    func testLargeRequestWithNoisyFailureEnds() async throws {
        signal(SIGPIPE, SIG_IGN) // As the program does.
        let noisy = "head -c 200000 /dev/zero | tr '\\0' x >&2; cat > /dev/null; exit 1"
        let onePassword = OnePassword(op: try fakeOp(get: noisy), home: home, account: nil)
        let item = Item(id: "i1", title: String(repeating: "x", count: 200_000), vault: .init(id: "v", name: "Made up"))
        let ended = expectation(description: "op call ended")
        Task { _ = try? await onePassword.fields(of: [item]); ended.fulfill() }
        await fulfillment(of: [ended], timeout: 5)
        onePassword.stop()
    }

    #if DEBUG // Only debug builds read PICKER_TEST_*; a release build would call the real op.
    /// A shell that starts the real program, with its real window, the way an agent does.
    private func caller(_ shell: String, op: String, until: String? = nil, terminal: Bool) -> Process {
        let caller = Process()
        let picker = Bundle(for: Self.self).bundleURL.deletingLastPathComponent().appendingPathComponent("onepassword-picker").path
        caller.executableURL = URL(fileURLWithPath: terminal ? "/usr/bin/script" : "/bin/sh")
        caller.arguments = (terminal ? ["-q", "/dev/null", "/bin/sh"] : []) + ["-c", "ps -o tty= -p $$ > \"$0/caller-tty\"; echo $$ > \"$0/caller\"; " + shell,
                            scratch, picker, "--file", file, "KEY_ONE", "KEY_TWO"]
        caller.environment = ["PATH": "/usr/bin:/bin", "PICKER_TEST_HOME": home, "PICKER_TEST_OP": op, "OP_SERVICE_ACCOUNT_TOKEN": "made-up"]
        caller.environment?["PICKER_TEST_UNTIL"] = until
        caller.standardInput = FileHandle.nullDevice
        return caller
    }
    private func note(_ name: String) -> String {
        ((try? String(contentsOfFile: scratch + "/" + name, encoding: .utf8)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func testProgramNeverPrintsAValue() throws {
        let output = Pipe()
        let caller = caller("\"$@\"; echo \"exit=$?\"", op: try fakeOp(get: "echo SENTINEL-noise >&2; cat \"$d/get\""), until: "save", terminal: true)
        (caller.standardOutput, caller.standardError) = (output, output)
        try caller.run()
        let printed = String(decoding: output.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        XCTAssertTrue(printed.contains("saved: KEY_ONE, KEY_TWO"), printed)
        XCTAssertTrue(printed.contains("exit=0"), printed)
        XCTAssertFalse(printed.contains("SENTINEL"))
        XCTAssertTrue(try text().contains("SENTINEL-one"))
        let calls = note("calls").split(separator: "\n")
        XCTAssertEqual(calls.count, 2)
        XCTAssertFalse(calls.contains { $0.contains("SENTINEL") || !$0.contains("token=none") })
        let terminals = Set(calls.compactMap { $0.split(separator: " ").first { $0.hasPrefix("tty=") } })
        XCTAssertEqual(terminals.count, 1, "both calls share one terminal")
        XCTAssertTrue(note("caller-tty").hasPrefix("ttys"), "the caller has a terminal")
        XCTAssertTrue(terminals.allSatisfy { $0.hasPrefix("tty=ttys") && $0 != "tty=" + note("caller-tty") }, "op uses another one")
    }

    func testWindowAndPromptCloseWhenTheCallerDies() async throws {
        let caller = caller("\"$@\"; :", op: try fakeOp(list: "echo $PPID > \"$d/window\"; echo $$ > \"$d/prompt\"; exec sleep 60"), terminal: false) // With one, the kernel hangs up for us.
        caller.standardOutput = FileHandle.nullDevice
        try caller.run()
        func wait(_ done: () -> Bool) async throws { for _ in 0..<100 where !done() { try await Task.sleep(for: .milliseconds(50)) } }
        try await wait { !note("prompt").isEmpty }
        let pids = ["caller", "window", "prompt"].compactMap { pid_t(note($0)) }
        guard pids.count == 3 else { return XCTFail("the program did not start") }
        defer { for pid in pids where kill(pid, 0) == 0 { kill(pid, SIGKILL) } }
        kill(pids[0], SIGKILL)
        try await wait { kill(pids[1], 0) != 0 && kill(pids[2], 0) != 0 }
        XCTAssertNotEqual(kill(pids[1], 0), 0, "the window is still open")
        XCTAssertNotEqual(kill(pids[2], 0), 0, "the prompt is still open")
    }
    #endif
}
