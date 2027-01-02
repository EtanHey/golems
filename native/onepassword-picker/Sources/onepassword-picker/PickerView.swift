import PickerCore
import SwiftUI

/// One screen: every key is a row with a socket. The open row searches 1Password, and the picked item fills its socket.
struct PickerView: View {
    @ObservedObject var model: PickerModel
    let caller: Caller, home: String, resize: (CGSize) -> Void
    @FocusState private var searching: String? // By key: a closing row must not take the focus from the next one.
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var still
    private var dark: Bool { scheme == .dark }
    private let option: CGFloat = 38, mostOptions = 5, mostRows: CGFloat = 440

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            if let problem = model.problem { card("exclamationmark.triangle.fill", .orange, title(problem), problem.advice, problem.detail) }
            else if model.step == .loading {
                card("touchid", .pink, "Approve in 1Password", "It asks for your fingerprint so that this window can list your items.", "For " + model.names.joined(separator: ", "))
            } else { rows }
            footer
        }
        .frame(width: 600)
        .fixedSize()
        .onGeometryChange(for: CGSize.self) { $0.size } action: { resize($0) }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(dark ? Color.black.opacity(0.10) : .white.opacity(0.55))
        .onChange(of: model.highlight) { speakHighlight() }
        .onChange(of: model.step) { AccessibilityNotification.Announcement(headline).post() }
        .onChange(of: model.problem) { if let problem = model.problem { AccessibilityNotification.Announcement(title(problem) + ". " + problem.advice).post() } }
    }

    // MARK: Header, and the card for waiting and problems

    private var who: String { caller.name == caller.name.lowercased() ? caller.name.prefix(1).uppercased() + caller.name.dropFirst() : caller.name }
    private func keys(_ count: Int) -> String { count == 1 ? "1 key" : "\(count) keys" }
    private var headline: String {
        guard model.step == .ready else { return "\(who) asks for \(keys(model.names.count))" }
        if model.saving.isEmpty { return "Nothing to save for \(who)" }
        return model.canSave ? "\(keys(model.saving.count)) ready for \(who)" : "Almost ready for \(who)"
    }
    private func short(_ path: String) -> String { path == home || path.hasPrefix(home + "/") ? "~" + path.dropFirst(home.count) : path }
    private func title(_ problem: PickerModel.Problem) -> String {
        model.step == .ready ? "Not saved: \(problem.reason)" : problem.reason.prefix(1).uppercased() + problem.reason.dropFirst()
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(headline).font(.system(size: 20, weight: .bold)).lineLimit(1).truncationMode(.middle).accessibilityAddTraits(.isHeader)
            Text((caller.folder.map { "Running in \(short($0)). " } ?? "") + "The program gave this name itself; it is not checked.")
                .font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(3).fixedSize(horizontal: false, vertical: true)
        }.padding(.horizontal, 24).padding(.top, 22).padding(.bottom, 14)
    }

    private func card(_ symbol: String, _ color: Color, _ title: String, _ advice: String, _ detail: String) -> some View {
        HStack(alignment: .top, spacing: 14) {
            Image(systemName: symbol).font(.system(size: 30)).foregroundStyle(color).frame(width: 40, height: 40).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.system(size: 15, weight: .semibold))
                Text(advice).font(.system(size: 13))
                if !detail.isEmpty { Text(detail).font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(4).textSelection(.enabled).padding(.top, 2) }
            }.fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
            if model.step == .loading, model.problem == nil { ProgressView().controlSize(.small).accessibilityLabel("Waiting") }
        }
        .padding(14).background(raised).padding(.horizontal, 10)
    }

    private var raised: some View {
        RoundedRectangle(cornerRadius: 16, style: .continuous).fill(dark ? Color(red: 0.23, green: 0.25, blue: 0.31) : .white)
            .shadow(color: .black.opacity(dark ? 0.30 : 0.13), radius: 9, y: 3)
    }

    // MARK: Rows

    private var rows: some View {
        let height = model.names.map(height).reduce(0, +) + CGFloat(model.names.count - 1) * 4
        return ScrollViewReader { scroll in
            ScrollView {
                VStack(spacing: 4) { ForEach(model.names, id: \.self) { row($0).frame(height: self.height($0), alignment: .top).id($0) } }.padding(.horizontal, 10)
            }
            .scrollDisabled(height <= mostRows).scrollClipDisabled(height <= mostRows)
            .frame(height: min(height, mostRows))
            .onChange(of: openName, initial: true) { _, name in if let name { scroll.scrollTo(name) } }
        }
    }

    private var openName: String? { model.active ?? model.replaceQuestion ?? model.fieldQuestion ?? model.withoutField }

    private func height(_ name: String) -> CGFloat {
        if name == model.active { return 66 + list(model.matches.count) + 8 }
        if model.asksToReplace(name) { return name == model.fieldQuestion ? 96 + list(model.choices(name).count) + 8 : 96 }
        return name == model.fieldQuestion ? 60 + list(model.choices(name).count) + 8 : 60
    }
    private func list(_ count: Int) -> CGFloat { CGFloat(min(max(count, 1), mostOptions)) * option }

    @ViewBuilder private func row(_ name: String) -> some View {
        if name == model.active { search(name) }
        else if let item = model.picks[name] { filled(name, item) }
        else {
            Button { model.open(name) } label: {
                HStack(spacing: 14) {
                    Socket(active: false)
                    keyName(name).foregroundStyle(.secondary)
                    Spacer()
                    if model.step == .ready { Text("Left out").font(.system(size: 12)).foregroundStyle(.secondary) }
                }.padding(.horizontal, 14).frame(height: 60).contentShape(Rectangle())
            }.buttonStyle(.plain).accessibilityLabel("\(name), nothing chosen").accessibilityHint("Chooses an item for this key")
        }
    }

    private func keyName(_ name: String) -> some View {
        Text(name).font(.system(size: 13, weight: .semibold, design: .monospaced)).lineLimit(1).truncationMode(.middle).help(name)
    }

    /// A long title leaves room for the detail, which tells two items with the same title apart.
    private func names(_ item: Item, _ weight: Font.Weight, spacing: CGFloat) -> some View {
        HStack(spacing: spacing) {
            Text(item.title).font(.system(size: 13, weight: weight)).layoutPriority(1).help(item.title)
            if let detail = item.detail { Text(detail).font(.system(size: 12)).foregroundStyle(.secondary).frame(minWidth: 90, alignment: .leading).help(detail) }
            Spacer(minLength: 0)
        }.lineLimit(1)
    }

    private func search(_ name: String) -> some View {
        VStack(spacing: 0) {
            HStack(spacing: 14) {
                Socket(active: true)
                VStack(alignment: .leading, spacing: 2) {
                    keyName(name)
                    TextField("Search 1Password", text: $model.search).textFieldStyle(.plain).font(.system(size: 17)).focused($searching, equals: name)
                        .accessibilityLabel("Search 1Password for \(name)")
                }
                if !model.search.isEmpty { Text("\(model.matches.count) found").font(.system(size: 12)).foregroundStyle(.secondary).fixedSize() }
            }.padding(.horizontal, 14).frame(height: 66)
            options(model.matches, empty: model.items.isEmpty ? "This 1Password account has no items." : "No item matches. Try fewer letters.") { item in
                Tile(category: item.category, size: 24)
                names(item, .medium, spacing: 10)
                Text(item.vault.name).font(.system(size: 12)).foregroundStyle(.secondary).frame(width: 110, alignment: .trailing).help(item.vault.name)
            } label: { spoken($0) } pick: { model.pick($0) }
        }
        .background(raised)
        .accessibilityElement(children: .contain).accessibilityLabel("\(name), choosing now").accessibilityAddTraits(.isSelected)
        .onAppear { searching = name }
    }

    /// The rows under an open key. Only the highlighted one answers to Return, and it shows that.
    private func options<Choice: Identifiable, Content: View>(
        _ choices: [Choice], empty: String, @ViewBuilder content: @escaping (Choice) -> Content, label: @escaping (Choice) -> String, pick: @escaping (Choice) -> Void
    ) -> some View {
        ScrollViewReader { scroll in
            ScrollView {
                LazyVStack(spacing: 0) {
                    if choices.isEmpty { Text(empty).font(.system(size: 13)).foregroundStyle(.secondary).frame(maxWidth: .infinity, minHeight: option, alignment: .leading).padding(.leading, 10) }
                    ForEach(Array(choices.enumerated()), id: \.element.id) { index, choice in
                        let lit = index == model.highlight
                        Button { pick(choice) } label: {
                            HStack(spacing: 10) {
                                content(choice)
                                Text("↩").font(.system(size: 12, weight: .medium)).foregroundStyle(dark ? Color.white : .accentColor).opacity(lit ? 1 : 0)
                            }.lineLimit(1).padding(.horizontal, 10).frame(height: option)
                        }
                        .buttonStyle(OptionStyle(lit: lit, dark: dark))
                        .accessibilityLabel(label(choice)).accessibilityAddTraits(lit ? .isSelected : [])
                    }
                }
            }
            .scrollDisabled(choices.count <= mostOptions)
            .frame(height: list(choices.count)).padding(.leading, 58).padding(.trailing, 8).padding(.bottom, 8)
            .onChange(of: model.highlight) { _, index in if let index, choices.indices.contains(index) { scroll.scrollTo(choices[index].id) } }
        }
    }

    private func filled(_ name: String, _ item: Item) -> some View {
        let asks = model.asksToReplace(name), answer = model.answers[name]
        return VStack(spacing: 0) {
            HStack(spacing: 14) {
                Button { model.open(name) } label: {
                    HStack(spacing: 14) {
                        Tile(category: item.category, size: 40)
                            .transition(still ? .identity : .scale(scale: 0.85).combined(with: .opacity))
                        VStack(alignment: .leading, spacing: 3) {
                            keyName(name)
                            names(item, .regular, spacing: 5)
                        }
                    }.contentShape(Rectangle())
                }
                .buttonStyle(.plain).disabled(model.step == .fetching)
                .accessibilityLabel("\(name): \(spoken(item))").accessibilityHint("Chooses another item")
                if model.step == .ready, answer != false { field(name) }
            }.padding(.horizontal, 14).frame(height: 60)
            if asks {
                HStack(spacing: 10) {
                    Text(model.late.contains(name) ? "\(name) was just added. Replace it?" : "\(name) is already in this file. Replace it?")
                        .font(.system(size: 12.5)).lineLimit(1).truncationMode(.middle)
                    Spacer(minLength: 0)
                    HStack(spacing: 2) { reply("Keep old", name, false); reply("Replace", name, true) }
                        .font(.system(size: 12)).padding(2).background(.primary.opacity(0.08), in: Capsule()).fixedSize()
                }.padding(.leading, 68).padding(.trailing, 14).frame(height: 26).padding(.bottom, 10)
            }
            if name == model.fieldQuestion {
                options(model.choices(name), empty: "") { Text(model.title(of: $0, for: name)).font(.system(size: 13, weight: .medium)); Spacer(minLength: 0) }
                    label: { "Field " + model.title(of: $0, for: name) } pick: { model.pick($0, for: name) }
            }
        }
        .background {
            if asks { RoundedRectangle(cornerRadius: 16, style: .continuous).fill(.orange.opacity(answer != nil ? 0.07 : dark ? 0.16 : 0.14)) }
            else if name == model.fieldQuestion { raised }
        }
        .accessibilityElement(children: .contain)
        .animation(still ? nil : .easeOut(duration: 0.16), value: item.id)
    }

    private func reply(_ text: String, _ name: String, _ replace: Bool) -> some View {
        let chosen = model.answers[name] == replace, asked = name == model.replaceQuestion // The arrow keys answer this one.
        return Button { model.answer(name, replace: replace) } label: {
            HStack(spacing: 4) {
                if asked, !replace { Text("←").opacity(0.5) }
                Text(text).fontWeight(chosen ? .semibold : .regular)
                if asked, replace { Text("→").opacity(0.5) }
            }.padding(.horizontal, 10).frame(height: 22)
                .background { if chosen { Capsule().fill(dark ? Color(white: 0.42) : .white).shadow(color: .black.opacity(0.15), radius: 1, y: 0.5) } }
                .contentShape(Capsule())
        }
        .buttonStyle(.plain).accessibilityLabel(replace ? "Replace \(name)" : "Keep the old \(name)").accessibilityAddTraits(chosen ? .isSelected : [])
    }

    @ViewBuilder private func field(_ name: String) -> some View {
        let choices = model.choices(name), chosen = model.chosenField(name).map { model.title(of: $0, for: name) }
        if choices.isEmpty { Text("No field to copy").font(.system(size: 12)).foregroundStyle(.orange).fixedSize() }
        else {
            Menu {
                ForEach(choices) { choice in Button(model.title(of: choice, for: name)) { model.pick(choice, for: name) } }
            } label: {
                HStack(spacing: 3) {
                    Text(chosen ?? "Which field?").lineLimit(1).truncationMode(.middle).frame(maxWidth: 170).fixedSize()
                    Image(systemName: "chevron.down").font(.system(size: 8, weight: .bold)).opacity(0.6)
                }.font(.system(size: 12)).padding(.horizontal, 7).frame(height: 20).background(.primary.opacity(0.07), in: Capsule())
                    .accessibilityElement(children: .ignore).accessibilityLabel("Field for \(name): \(chosen ?? "not chosen")")
            }
            .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize()
        }
    }

    private func spoken(_ item: Item) -> String {
        [item.title, item.detail, item.vault.name + " vault", item.category?.replacingOccurrences(of: "_", with: " ").lowercased()].compactMap { $0 }.joined(separator: ", ")
    }

    /// The keyboard stays in the search field, so VoiceOver has to be told which row Return would pick.
    private func speakHighlight() {
        guard let index = model.highlight else { return }
        if model.step == .choose { AccessibilityNotification.Announcement(spoken(model.matches[index])).post() }
        else if let name = model.fieldQuestion { AccessibilityNotification.Announcement(model.title(of: model.choices(name)[index], for: name)).post() }
    }

    // MARK: Footer

    private var footer: some View {
        HStack(spacing: 14) {
            Text("Saves to \(short(model.file.path))").font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle).help(model.file.path)
            Spacer(minLength: 0)
            hints.fixedSize()
        }.padding(.horizontal, 24).frame(height: 60)
    }

    @ViewBuilder private var hints: some View {
        if model.step == .fetching {
            ProgressView().controlSize(.small)
            Text("1Password may ask again").font(.system(size: 12))
        } else if model.problem == nil {
            if model.step == .choose && !model.matches.isEmpty || model.fieldQuestion != nil { Keycap(text: "↑↓", label: "Move") }
            if model.highlight != nil { Keycap(text: "↩", label: "Pick") }
            if model.canSkipRest { Button { model.finishPicking() } label: { Keycap(text: "⌘↩", label: "Skip the rest") }.buttonStyle(.plain) }
        }
        Button { model.back() } label: { Keycap(text: "esc", label: model.escapeLabel) }.buttonStyle(.plain).accessibilityLabel(model.escapeLabel)
        if model.problem != nil { main("Try again", on: true) { model.retry() } }
        else if model.step == .ready {
            if model.withoutField != nil { main("Pick another item", on: model.replaceQuestion == nil) { model.save() } }
            else { main(model.saving.isEmpty ? "Close" : "Save \(keys(model.saving.count))", on: model.canSave) { model.save() } }
        }
    }

    private func main(_ text: String, on: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) { Text(text).fontWeight(.semibold); Text("↩").opacity(0.7).accessibilityHidden(true) }
                .font(.system(size: 13)).foregroundStyle(on ? Color.white : .secondary).padding(.horizontal, 16).frame(height: 32)
                .background(on ? Color.accentColor : .primary.opacity(0.08), in: Capsule())
        }.buttonStyle(.plain).disabled(!on)
    }
}

struct OptionStyle: ButtonStyle {
    let lit: Bool, dark: Bool
    @State private var hovered = false
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.contentShape(Rectangle())
            .background(lit ? Color.accentColor.opacity(dark ? 0.38 : 0.18) : .primary.opacity(configuration.isPressed ? 0.10 : hovered ? 0.05 : 0),
                        in: RoundedRectangle(cornerRadius: 9, style: .continuous))
            .onHover { hovered = $0 }
    }
}

struct Tile: View {
    let category: String?, size: CGFloat
    private var look: (symbol: String, color: Color) {
        switch category {
        case "API_CREDENTIAL": ("key.fill", Color(red: 0.02, green: 0.56, blue: 0.50))
        case "LOGIN": ("person.fill", Color(red: 0.36, green: 0.34, blue: 0.84))
        case "PASSWORD": ("ellipsis", Color(red: 0.16, green: 0.48, blue: 0.78))
        case "SERVER": ("server.rack", Color(red: 0.36, green: 0.40, blue: 0.48))
        case "SSH_KEY": ("terminal.fill", Color(red: 0.36, green: 0.40, blue: 0.48))
        case "DATABASE": ("cylinder.split.1x2.fill", Color(red: 0.62, green: 0.38, blue: 0.70))
        case "SECURE_NOTE": ("note.text", Color(red: 0.72, green: 0.48, blue: 0.10))
        default: ("lock.fill", Color(red: 0.36, green: 0.40, blue: 0.48))
        }
    }
    var body: some View {
        let shape = RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
        shape.fill(LinearGradient(colors: [look.color.opacity(0.88), look.color], startPoint: .top, endPoint: .bottom))
            .overlay(Image(systemName: look.symbol).font(.system(size: size * 0.44, weight: .semibold)).foregroundStyle(.white))
            .overlay(shape.strokeBorder(.white.opacity(0.18), lineWidth: 0.5))
            .frame(width: size, height: size).accessibilityHidden(true)
    }
}

struct Socket: View {
    let active: Bool
    var body: some View {
        RoundedRectangle(cornerRadius: 10.8, style: .continuous)
            .strokeBorder(active ? Color.accentColor : .primary.opacity(0.25), style: StrokeStyle(lineWidth: 1.5, dash: [4, 3]))
            .frame(width: 40, height: 40).accessibilityHidden(true)
    }
}

struct Keycap: View {
    let text: String, label: String
    var body: some View {
        HStack(spacing: 5) {
            Text(text).font(.system(size: 11, weight: .medium, design: .rounded)).padding(.horizontal, 5).frame(minWidth: 18, minHeight: 18)
                .background(.primary.opacity(0.10), in: RoundedRectangle(cornerRadius: 5, style: .continuous))
            Text(label).font(.system(size: 11))
        }.foregroundStyle(.primary.opacity(0.62)).contentShape(Rectangle()).accessibilityElement(children: .combine)
    }
}
