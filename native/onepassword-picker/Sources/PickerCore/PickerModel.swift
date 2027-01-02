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

public enum Key { case up, down, left, right, enter, commandEnter, escape }

@MainActor public final class PickerModel: ObservableObject {
    public enum Step { case loading, choose, fetching, ready }
    public struct Problem: Equatable {
        public let reason: String // Fixed text: the caller reads it. The other two are for the window only.
        public let advice: String, detail: String
    }
    public let names: [String], file: EnvFile
    @Published public private(set) var step = Step.loading
    @Published public private(set) var problem: Problem?
    @Published public private(set) var items: [Item] = []
    @Published public private(set) var picks: [String: Item] = [:]
    @Published public private(set) var fieldPicks: [String: String] = [:]
    /// Keys that already have a value: true to replace it, false to keep it, nothing until the owner answers.
    @Published public private(set) var answers: [String: Bool] = [:]
    @Published public private(set) var existing: Set<String>
    @Published public private(set) var late: Set<String> = [] // Added to the file while the window was open.
    @Published public private(set) var active: String? // The key being chosen for.
    @Published public private(set) var highlight: Int? // The only row Return can pick.
    @Published public var search = "" { didSet { highlight = words.isEmpty || matches.isEmpty ? nil : 0 } }
    private(set) var work: Task<Void, Never>?
    private var order: [String] = [] // Picked keys, oldest first, for stepping back.
    private var fields: [String: [Field]] = [:]
    private let onePassword: OnePassword
    private let finish: (Outcome) -> Void

    public init(names: [String], file: EnvFile, onePassword: OnePassword, finish: @escaping (Outcome) -> Void) throws {
        (self.names, self.file, self.onePassword, self.finish) = (names, file, onePassword, finish)
        existing = try file.existing()
        active = names.first
    }

    // MARK: What the window shows

    private var words: [Substring] { search.split(whereSeparator: \.isWhitespace) }
    public var matches: [Item] {
        items.filter { item in
            words.allSatisfy { [item.title, item.detail ?? "", item.vault.name].joined(separator: " ").localizedCaseInsensitiveContains($0) }
        }
    }
    public var picked: [String] { names.filter { picks[$0] != nil } }
    /// Everything picked except the keys that keep their old value.
    public var saving: [String] { picked.filter { answers[$0] != false } }
    public func choices(_ name: String) -> [Field] { picks[name].flatMap { fields[$0.id] } ?? [] }
    public func chosenField(_ name: String) -> Field? { choices(name).first { $0.id == fieldPicks[name] } }
    /// The label. Fields with the same label also show their section, and then their position, if that differs.
    public func title(of field: Field, for name: String) -> String {
        func label(_ field: Field) -> String { field.label ?? field.id }
        func section(_ field: Field) -> String { field.section.map { $0.label ?? $0.id } ?? "no section" }
        let same = choices(name).filter { label($0) == label(field) }, twins = same.filter { section($0) == section(field) }
        let title = (twins.count < same.count ? section(field) + ": " : "") + label(field)
        guard twins.count > 1, let index = twins.firstIndex(where: { $0.id == field.id }) else { return title }
        return "\(title), \(index + 1) of \(twins.count)"
    }

    public func asksToReplace(_ name: String) -> Bool { step == .ready && existing.contains(name) && picks[name] != nil }
    /// One question at a time for the keyboard: first Replace, then which field, then an item without fields.
    public var replaceQuestion: String? { picked.first { asksToReplace($0) && answers[$0] == nil } }
    public var fieldQuestion: String? {
        step == .ready && replaceQuestion == nil ? saving.first { chosenField($0) == nil && !choices($0).isEmpty } : nil
    }
    public var withoutField: String? {
        step == .ready && replaceQuestion == nil && fieldQuestion == nil ? saving.first { choices($0).isEmpty } : nil
    }
    public var canSave: Bool { step == .ready && problem == nil && replaceQuestion == nil && saving.allSatisfy { chosenField($0) != nil } }
    public var canSkipRest: Bool { step == .choose && problem == nil && !picks.isEmpty }
    public var escapeLabel: String {
        if step == .choose, !search.isEmpty { return "Clear" }
        return step == .loading || order.isEmpty ? "Cancel" : "Back"
    }

    // MARK: What the owner does

    /// Returns false when the key belongs to the text field. A key that is held down only moves: it never
    /// runs on into the next question, pick or save.
    public func press(_ key: Key, held: Bool = false) -> Bool {
        switch (key, step) {
        case (.left, .choose) where problem == nil, (.right, .choose) where problem == nil: return false
        case _ where held && key != .up && key != .down: break
        case (.escape, _): back()
        case (.enter, _) where problem != nil: retry()
        case (_, .loading), (_, .fetching): break
        case _ where problem != nil: break
        case (.up, _), (.down, _): move(key == .down ? 1 : -1)
        case (.left, _), (.right, _): if let name = replaceQuestion { answer(name, replace: key == .right) }
        case (.commandEnter, .choose): finishPicking()
        case (.enter, .choose): if let highlight { pick(matches[highlight]) }
        case (.enter, _), (.commandEnter, _):
            if key == .enter, let name = fieldQuestion { if let highlight { pick(choices(name)[highlight], for: name) } } else { save() }
        }
        return true
    }

    private func move(_ distance: Int) {
        let count = step == .choose ? matches.count : fieldQuestion.map { choices($0).count } ?? 0
        guard count > 0, highlight != nil || distance > 0 else { return }
        highlight = min(max((highlight ?? -1) + distance, 0), count - 1)
    }

    /// The last pick starts the one fetch.
    public func pick(_ item: Item) {
        guard step == .choose, problem == nil, let name = active else { return }
        picks[name] = item
        order.append(name)
        search = ""
        active = names.first { picks[$0] == nil }
        if active == nil { confirm() }
    }

    public func finishPicking() { if canSkipRest { confirm() } }

    public func pick(_ field: Field, for name: String) { (fieldPicks[name], highlight) = (field.id, nil) }

    public func answer(_ name: String, replace: Bool) { (answers[name], highlight) = (replace, nil) }

    /// Opens a key again. Its old choice and answers go, because they belong to the old item.
    public func open(_ name: String) {
        guard step == .choose || step == .ready else { return }
        (picks[name], fieldPicks[name], answers[name], problem) = (nil, nil, nil, nil)
        order.removeAll { $0 == name }
        (step, active, search) = (.choose, name, "")
    }

    /// Clears the search, else takes back the last step, else cancels.
    public func back() {
        if step == .fetching { work?.cancel(); step = .choose }
        if step == .choose, problem == nil, !search.isEmpty { search = ""; return }
        if step == .ready, problem != nil { problem = nil; return }
        guard step != .loading, let last = order.last else { return cancel() }
        open(last)
    }

    public func retry() {
        guard problem != nil else { return }
        problem = nil
        switch step {
        case .loading: list()
        case .ready: save()
        case .choose, .fetching: confirm()
        }
    }

    public func cancel() {
        work?.cancel()
        finish(problem.map { Outcome(failed: names, reason: $0.reason) } ?? Outcome(cancelled: names))
    }

    // MARK: 1Password and the file

    public func load() async {
        list()
        await work?.value
    }

    private func list() {
        ask { [onePassword] in try await onePassword.items() } then: { self.items = $0; self.step = .choose } failed: {
            self.fail($0, "1Password did not return the item list",
                      "Unlock 1Password and check that Settings > Developer > Integrate with 1Password CLI is on. Then try again.")
        }
    }

    /// A cancelled request changes nothing here, whatever it still returns.
    private func ask<Answer>(_ request: @escaping () async throws -> Answer, then: @escaping (Answer) -> Void, failed: @escaping (Error) -> Void) {
        work = Task {
            do {
                let answer = try await request()
                if !Task.isCancelled { then(answer) }
            } catch { if !Task.isCancelled { failed(error) } }
        }
    }

    /// On to the questions and Save, with one request for the fields that are not here yet.
    private func confirm() {
        (step, active, search) = (.fetching, nil, "")
        var wanted: [String: Item] = [:]
        for item in picks.values { wanted[item.id] = item }
        fields = fields.filter { wanted[$0.key] != nil }
        let missing = wanted.values.filter { fields[$0.id] == nil }
        guard !missing.isEmpty else { return ready() }
        ask { [onePassword] in try await onePassword.fields(of: missing) } then: { self.fields.merge($0) { $1 }; self.ready() } failed: {
            self.step = .choose
            self.fail($0, "1Password did not return the chosen items", "Your choices are kept. Try again and approve when 1Password asks.")
        }
    }

    private func ready() {
        for name in picked where chosenField(name) == nil {
            let secrets = choices(name).filter { $0.type == "CONCEALED" }
            if secrets.count == 1 { fieldPicks[name] = secrets[0].id }
        }
        step = .ready
    }

    /// Saves what was picked, or hands back when every key keeps its old value.
    public func save() {
        if let name = withoutField { return open(name) }
        guard canSave else { return }
        let names = saving
        do {
            if !names.isEmpty {
                try file.save(names.reduce(into: [:]) { $0[$1] = chosenField($1)?.value }, replacing: Set(answers.filter(\.value).keys))
            }
            finish(Outcome(saved: names, cancelled: self.names.filter { !names.contains($0) }))
        } catch PickerError.exists(let added) {
            existing.formUnion(added)
            late.formUnion(added)
        } catch {
            fail(error, "could not save", "")
        }
    }

    private func fail(_ error: Error, _ reason: String, _ advice: String) {
        var (reason, advice) = (reason, advice)
        if case PickerError.failed(let text) = error {
            reason = text
            switch text {
            case "another picker is saving to this folder": advice = "Finish or close the other picker, then try again."
            case "destination changed during the save": advice = "Nothing was saved. Try again to add your keys to the changed file."
            case "a chosen field is empty or not text": advice = "Go back and choose another field."
            default: advice = "The file was not changed. Fix it or its folder, then try again."
            }
        }
        problem = Problem(reason: reason, advice: advice, detail: (error as? OnePassword.Failure)?.detail ?? "")
    }
}
