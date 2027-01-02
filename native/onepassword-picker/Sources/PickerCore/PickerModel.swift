import Foundation

/// All the calling agent ever learns.
public struct Outcome: Equatable {
    public var saved: [String], cancelled: [String], failed: [String], reason: String?
    public init(saved: [String] = [], cancelled: [String] = [], failed: [String] = [], reason: String? = nil) {
        (self.saved, self.cancelled, self.failed, self.reason) = (saved, cancelled, failed, reason)
    }
    public var text: String {
        [("saved", saved, nil), ("cancelled", cancelled, nil), ("failed", failed, reason)].filter { !$0.1.isEmpty }
            .map { "\($0.0): \($0.1.joined(separator: ", "))" + ($0.2.map { " (\($0))" } ?? "") }.joined(separator: "\n")
    }
    public var exitCode: Int32 { !failed.isEmpty ? 2 : !cancelled.isEmpty ? 1 : 0 }
}

@MainActor public final class PickerModel: ObservableObject {
    public enum Step { case loading, choose, fetching, confirm }
    public let names: [String], file: EnvFile
    @Published public private(set) var step = Step.loading
    @Published public private(set) var items: [Item] = []
    @Published public private(set) var picks: [String: Item] = [:]
    @Published public private(set) var existing: Set<String>
    @Published public private(set) var message: String?
    @Published public var active: String?
    @Published public var search = ""
    @Published public var fieldPicks: [String: String] = [:]
    @Published public var replace: Set<String> = []
    private var fields: [String: [Field]] = [:]
    private var failure: String?
    private let onePassword: OnePassword
    private let finish: (Outcome) -> Void

    public init(names: [String], file: EnvFile, onePassword: OnePassword, finish: @escaping (Outcome) -> Void) throws {
        (self.names, self.file, self.onePassword, self.finish) = (names, file, onePassword, finish)
        existing = try file.existing()
        active = names.first
    }

    public var matches: [Item] {
        let words = search.split(separator: " ")
        return items.filter { item in words.allSatisfy { (item.title + " " + item.vault.name).localizedCaseInsensitiveContains($0) } }
    }
    public var picked: [String] { names.filter { picks[$0] != nil } }
    public func choices(_ name: String) -> [Field] { picks[name].flatMap { fields[$0.id] } ?? [] }
    public var canSave: Bool {
        step == .confirm && picked.allSatisfy { name in
            choices(name).contains { $0.id == fieldPicks[name] } && (!existing.contains(name) || replace.contains(name))
        }
    }

    public func load() async {
        (step, message, failure) = (.loading, nil, nil)
        do { items = try await onePassword.items(); step = .choose }
        catch { fail(error, "1Password did not return the item list") }
    }

    public func pick(_ item: Item) {
        guard let name = active else { return }
        picks[name] = item
        search = ""
        active = names.first { picks[$0] == nil } ?? name
    }

    public func clear(_ name: String) { picks[name] = nil; active = name }

    public func back() { (step, message, fields, fieldPicks, replace) = (.choose, nil, [:], [:], []) }

    public func fetch() async {
        guard step == .choose, !picked.isEmpty else { return }
        (step, message, failure) = (.fetching, nil, nil)
        do {
            var seen = Set<String>()
            fields = try await onePassword.fields(of: picked.compactMap { picks[$0] }.filter { seen.insert($0.id).inserted })
            for name in picked {
                let secrets = choices(name).filter { $0.type == "CONCEALED" }
                if secrets.count == 1 { fieldPicks[name] = secrets[0].id }
            }
            step = .confirm
        } catch {
            step = .choose
            fail(error, "1Password did not return the chosen items")
        }
    }

    public func save() {
        guard canSave else { return }
        let values = picked.reduce(into: [String: String]()) { values, name in
            values[name] = choices(name).first { $0.id == fieldPicks[name] }?.value
        }
        do {
            try file.save(values, replacing: replace)
            finish(Outcome(saved: picked, cancelled: names.filter { picks[$0] == nil }))
        } catch PickerError.exists(let names) {
            existing.formUnion(names)
            message = "The file changed while this window was open. Check the keys it already holds."
        } catch { fail(error, "could not save") }
    }

    public func cancel() {
        onePassword.stop()
        finish(failure.map { Outcome(failed: names, reason: $0) } ?? Outcome(cancelled: names))
    }

    private func fail(_ error: Error, _ reason: String) {
        (failure, message) = (reason, reason.prefix(1).uppercased() + reason.dropFirst() + ".")
        if case PickerError.failed(let text) = error { (failure, message) = (text, "Not saved: \(text).") }
        if let detail = (error as? OnePassword.Failure)?.detail, !detail.isEmpty { message? += " " + detail }
    }
}
