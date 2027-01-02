import PickerCore
import SwiftUI

struct PickerView: View {
    @ObservedObject var model: PickerModel
    @FocusState private var searching: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(model.step == .confirm ? "Check before saving" : "Choose a 1Password item for each key").font(.title2.weight(.semibold))
            Text("Saves to \((model.file.path as NSString).abbreviatingWithTildeInPath)").foregroundStyle(.secondary)
            if let message = model.message {
                Label(message, systemImage: "exclamationmark.triangle.fill").fixedSize(horizontal: false, vertical: true)
            }
            switch model.step {
            case .loading where model.message != nil: Spacer()
            case .loading: waiting("Waiting for 1Password. Approve with your fingerprint.")
            case .fetching: waiting("Getting the chosen items. 1Password may ask for your fingerprint again.")
            case .choose: choose
            case .confirm:
                if !model.canSave { Text("To save, choose a field for each key and turn on Replace where it is shown.") }
                confirm
            }
            buttons
        }
        .padding(20)
        .frame(minWidth: 390, minHeight: 480)
    }

    private func waiting(_ text: String) -> some View {
        VStack(spacing: 12) { ProgressView(); Text(text).multilineTextAlignment(.center) }.frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    @ViewBuilder private var choose: some View {
        ScrollView { VStack(spacing: 2) { ForEach(model.names, id: \.self, content: keyRow) } }
            .frame(height: min(CGFloat(model.names.count) * 46, 184))
        TextField("Search items or vaults", text: $model.search)
            .textFieldStyle(.roundedBorder).focused($searching).onAppear { searching = true }
            .onSubmit { if let first = model.matches.first { model.pick(first) } }
        List(model.matches) { item in
            Button { model.pick(item) } label: {
                HStack {
                    Text(item.title).lineLimit(1).layoutPriority(1)
                    Spacer()
                    Text(item.vault.name).foregroundStyle(.secondary).lineLimit(1)
                }.padding(.vertical, 4).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .listRowBackground(!model.search.isEmpty && item == model.matches.first ? Color.accentColor.opacity(0.18) : nil)
        }
        .overlay {
            if model.matches.isEmpty {
                Text(model.items.isEmpty ? "This 1Password account has no items." : "No item matches. Try fewer letters.").foregroundStyle(.secondary)
            }
        }
    }

    private func keyRow(_ name: String) -> some View {
        HStack {
            Button { model.active = name; searching = true } label: {
                VStack(alignment: .leading, spacing: 2) {
                    Text(name).fontWeight(.medium).lineLimit(1).truncationMode(.middle)
                    Text(model.picks[name].map { "\($0.title) in \($0.vault.name)" } ?? (model.active == name ? "Pick an item below" : "Not chosen, will be skipped"))
                        .font(.callout).foregroundStyle(.secondary).lineLimit(1)
                }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
            }.buttonStyle(.plain)
            if model.picks[name] != nil { Button("Clear") { model.clear(name) }.controlSize(.small).accessibilityLabel("Clear \(name)") }
        }
        .padding(.horizontal, 10).frame(height: 44)
        .background(model.active == name ? Color.accentColor.opacity(0.18) : .clear, in: RoundedRectangle(cornerRadius: 6))
    }

    private var confirm: some View {
        Form {
            ForEach(model.picked, id: \.self) { name in
                Section(name) {
                    LabeledContent("Item", value: model.picks[name].map { "\($0.title) in \($0.vault.name)" } ?? "")
                    if model.choices(name).isEmpty {
                        Text("This item has no field to copy. Go back and pick another.")
                    } else {
                        Picker("Field", selection: $model.fieldPicks[name]) {
                            if model.fieldPicks[name] == nil { Text("Choose a field").tag(String?.none) }
                            ForEach(model.choices(name), id: \.id) { Text($0.label ?? $0.id).tag(Optional($0.id)) }
                        }
                    }
                    if model.existing.contains(name) {
                        Toggle("Replace the value already in the file", isOn: Binding(
                            get: { model.replace.contains(name) },
                            set: { if $0 { model.replace.insert(name) } else { model.replace.remove(name) } }))
                    }
                }
            }
        }.formStyle(.grouped)
    }

    private var buttons: some View {
        HStack {
            Button("Cancel") { model.cancel() }.keyboardShortcut(.cancelAction)
            Spacer()
            switch model.step {
            case .loading: if model.message != nil { Button("Try again") { Task { await model.load() } } }
            case .choose, .fetching:
                Button("Continue") { Task { await model.fetch() } }.keyboardShortcut(.return, modifiers: .command)
                    .buttonStyle(.borderedProminent).disabled(model.step == .fetching || model.picked.isEmpty)
            case .confirm:
                Button("Back") { model.back() }
                Button(model.picked.count == 1 ? "Save key" : "Save \(model.picked.count) keys") { model.save() }
                    .buttonStyle(.borderedProminent).disabled(!model.canSave)
            }
        }
    }
}
