import Foundation

public struct Item: Codable, Identifiable, Equatable {
    public struct Vault: Codable, Equatable { public let id: String, name: String }
    public let id: String, title: String, vault: Vault
    public var category: String?, detail: String?
    enum CodingKeys: String, CodingKey { case id, title, vault, category, detail = "additional_information" }
}

public struct Field: Decodable, Identifiable {
    public struct Section: Decodable { public let id: String, label: String? }
    public let id: String, type: String
    public let label: String?, value: String?, section: Section?
}

/// Two `op` calls: the list, then the chosen items. Values stay in this process's memory.
public final class OnePassword: Sendable {
    struct Failure: Error { let detail: String } // Shown in the window only.
    struct Details: Decodable { let id: String; let fields: [Field]? }
    private let op: String, home: String, account: String?

    /// One `op` process. Cancelling its task ends it, or keeps it from starting.
    private final class Call: @unchecked Sendable {
        private let lock = NSLock()
        private var process: Process?, ended = false
        func start(_ process: Process) throws {
            try lock.withLock {
                guard !ended else { throw CancellationError() }
                try process.run()
                self.process = process
            }
        }
        func end() { lock.withLock { ended = true; process?.terminate() } }
    }

    public init(op: String, home: String, account: String?) { (self.op, self.home, self.account) = (op, home, account) }

    func items() async throws -> [Item] {
        try Self.decode(Item.self, try await run(["item", "list", "--format", "json"]))
            .sorted { $0.title.localizedStandardCompare($1.title) == .orderedAscending }
    }

    /// Usable fields per item id, secrets first. One-time passwords are left out.
    func fields(of items: [Item]) async throws -> [String: [Field]] {
        let output = try await run(["item", "get", "-", "--format", "json", "--reveal"], input: JSONEncoder().encode(items))
        return try Self.decode(Details.self, output).reduce(into: [:]) { result, item in
            let usable = (item.fields ?? []).filter { $0.type != "OTP" && $0.value?.isEmpty == false }
            result[item.id] = usable.filter { $0.type == "CONCEALED" } + usable.filter { $0.type != "CONCEALED" }
        }
    }

    private func run(_ arguments: [String], input: Data = Data()) async throws -> Data {
        let call = Call()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { done in
                DispatchQueue.global().async { done.resume(with: Result { try self.run(arguments, input, call) }) }
            }
        } onCancel: { call.end() }
    }

    private func run(_ arguments: [String], _ input: Data, _ call: Call) throws -> Data {
        let process = Process(), stdin = Pipe(), stdout = Pipe(), stderr = Pipe()
        process.executableURL = URL(fileURLWithPath: op)
        process.arguments = arguments + (account.map { ["--account", $0] } ?? [])
        // Nothing inherited: no service-account token, session or OP_DEBUG from the calling agent.
        process.environment = ["HOME": home, "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "TMPDIR": NSTemporaryDirectory()]
        (process.standardInput, process.standardOutput, process.standardError) = (stdin, stdout, stderr)
        do { try call.start(process) } catch { throw Failure(detail: "1Password CLI (op) did not start.") }
        // Read both before writing: op stops when a pipe is full and nobody reads it.
        var output = Data(), errors = Data()
        let reading = DispatchGroup()
        DispatchQueue.global().async(group: reading) { output = stdout.fileHandleForReading.readDataToEndOfFile() }
        DispatchQueue.global().async(group: reading) { errors = stderr.fileHandleForReading.readDataToEndOfFile() }
        try? stdin.fileHandleForWriting.write(contentsOf: input)
        try? stdin.fileHandleForWriting.close()
        reading.wait()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw Failure(detail: String(decoding: errors.suffix(300), as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines))
        }
        return output
    }

    /// `op` prints a list as one array, but several fetched items as objects one after another.
    static func decode<T: Decodable>(_ type: T.Type, _ data: Data) throws -> [T] {
        let bytes = [UInt8](data)
        var result: [T] = []
        var depth = 0, start = 0, quoted = false, escaped = false
        for (i, byte) in bytes.enumerated() {
            if escaped { escaped = false; continue }
            if quoted {
                if byte == UInt8(ascii: "\\") { escaped = true } else if byte == UInt8(ascii: "\"") { quoted = false }
                continue
            }
            switch byte {
            case UInt8(ascii: "\""): quoted = true
            case UInt8(ascii: "{"), UInt8(ascii: "["):
                if depth == 0 { start = i }
                depth += 1
            case UInt8(ascii: "}"), UInt8(ascii: "]"):
                depth -= 1
                guard depth == 0 else { continue }
                let chunk = Data(bytes[start...i]), decoder = JSONDecoder()
                do {
                    if bytes[start] == UInt8(ascii: "[") { result += try decoder.decode([T].self, from: chunk) }
                    else { result.append(try decoder.decode(T.self, from: chunk)) }
                } catch { throw Failure(detail: "1Password answered in a form this picker does not know.") }
            default: break
            }
        }
        return result
    }
}
