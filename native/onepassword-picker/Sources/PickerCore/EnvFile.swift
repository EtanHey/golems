import Foundation

public enum PickerError: Error, Equatable {
    case failed(String) // Fixed text only: the caller reads it. Never a value or an item name.
    case exists(Set<String>)
}

/// One `~/.config/<tool>/<name>.env` file that agents load with `set -a; . file`.
public struct EnvFile {
    public let path: String
    let config: String, folder: String, name: String
    var beforeRename: () -> Void = {} // For tests: what another program does in that moment.

    public init(_ requested: String, home: String) throws {
        guard let real = realpath(home, nil) else { throw PickerError.failed("home folder not found") }
        defer { free(real) }
        config = String(cString: real) + "/.config"
        let prefix = [home + "/.config/", config + "/", "~/.config/"].first { requested.hasPrefix($0) }
        let parts = requested.dropFirst(prefix?.count ?? 0).split(separator: "/", omittingEmptySubsequences: false).map(String.init)
        guard prefix != nil, parts.count == 2, parts[1].hasSuffix(".env"),
              parts.allSatisfy({ $0.range(of: "^[A-Za-z0-9._-]+\\z", options: .regularExpression) != nil && $0 != "." && $0 != ".." })
        else { throw PickerError.failed("destination must be ~/.config/<tool>/<name>.env") }
        (folder, name) = (config + "/" + parts[0], parts[1])
        path = folder + "/" + name
        try checkFolder()
    }

    public func existing() throws -> Set<String> {
        try checkFolder()
        return Set(try Self.assignments(try contents()).map(\.name))
    }

    /// Replaces the file in one step, so a crash leaves the old file or the new one. The lock is on the
    /// folder, because the file itself is a different one after each rename.
    public func save(_ values: [String: String], replacing: Set<String>) throws {
        guard values.values.allSatisfy({ !$0.isEmpty && !$0.utf8.contains(0) }) else {
            throw PickerError.failed("a chosen field is empty or not text")
        }
        try checkFolder()
        for directory in [config, folder] where mkdir(directory, 0o700) != 0 && errno != EEXIST {
            throw PickerError.failed("could not create the destination folder")
        }
        let directory = open(folder, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard directory >= 0 else { throw PickerError.failed("could not open the destination folder") }
        defer { close(directory) }
        guard flock(directory, LOCK_EX | LOCK_NB) == 0 else { throw PickerError.failed("another picker is saving to this folder") }
        let before = try contents()
        func approved(_ bytes: [UInt8]) throws -> [(name: String, value: Range<Int>)] {
            let found = try Self.assignments(bytes)
            let unapproved = Set(found.map(\.name)).intersection(values.keys).subtracting(replacing)
            guard unapproved.isEmpty else { throw PickerError.exists(unapproved) }
            return found
        }
        let found = try approved(before)
        var after = before
        for old in found.reversed() {
            if let value = values[old.name] { after.replaceSubrange(old.value, with: Self.quote(value)) }
        }
        if let last = after.last, last != 10 { after.append(10) }
        for (key, value) in values.sorted(by: { $0.key < $1.key }) where !found.contains(where: { $0.name == key }) {
            after += Array("\(key)=".utf8) + Self.quote(value) + [10]
        }
        guard fchmod(directory, 0o700) == 0 else { throw PickerError.failed("could not make the destination private") }
        let temporary = ".\(name).\(UUID().uuidString)"
        let fd = openat(directory, temporary, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw PickerError.failed("could not write the destination file") }
        defer { close(fd) }
        do {
            let unwritten = PickerError.failed("could not write the destination file")
            guard fchmod(fd, 0o600) == 0, write(fd, after), fsync(fd) == 0 else { throw unwritten }
            beforeRename()
            // Editors do not take our lock. Only the moment between this look and the rename is left.
            let now = try contents()
            if now != before {
                _ = try approved(now)
                throw PickerError.failed("destination changed during the save")
            }
            guard renameat(directory, temporary, directory, name) == 0 else { throw unwritten }
        } catch {
            unlinkat(directory, temporary, 0)
            throw error
        }
        _ = fsync(directory)
    }

    private func checkFolder() throws {
        var info = stat()
        for directory in [config, folder] {
            guard lstat(directory, &info) == 0 else {
                if errno == ENOENT { continue }
                throw PickerError.failed("could not check the destination folder")
            }
            guard info.st_mode & S_IFMT == S_IFDIR, info.st_uid == getuid() else {
                throw PickerError.failed("destination folder is a link or belongs to someone else")
            }
        }
        var directory = folder
        while !directory.isEmpty {
            let bare = lstat(directory + "/HEAD", &info) == 0 && lstat(directory + "/objects", &info) == 0
            if bare || lstat(directory + "/.git", &info) == 0 { throw PickerError.failed("destination is inside a git repository") }
            directory = String(directory[..<(directory.lastIndex(of: "/") ?? directory.startIndex)])
        }
    }

    private func contents() throws -> [UInt8] {
        // Look before opening: a 1Password-mounted .env is a pipe, and opening one prompts.
        var info = stat()
        guard lstat(path, &info) == 0 else {
            if errno == ENOENT { return [] }
            throw PickerError.failed("could not check the destination file")
        }
        guard info.st_mode & S_IFMT == S_IFREG, info.st_nlink == 1, info.st_uid == getuid() else {
            throw PickerError.failed("destination is not an ordinary file of yours")
        }
        let fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { throw PickerError.failed("could not open the destination file") }
        do { return [UInt8](try FileHandle(fileDescriptor: fd, closeOnDealloc: true).readToEnd() ?? Data()) }
        catch { throw PickerError.failed("could not read the destination file") }
    }

    private func write(_ fd: Int32, _ bytes: [UInt8]) -> Bool {
        var done = 0
        while done < bytes.count {
            let count = bytes.withUnsafeBytes { Darwin.write(fd, $0.baseAddress?.advanced(by: done), bytes.count - done) }
            if count <= 0 { return false }
            done += count
        }
        return true
    }

    /// Always quoted, and byte by byte: to Swift, an apostrophe and a combining accent are one character.
    static func quote(_ value: String) -> [UInt8] {
        let apostrophe = UInt8(ascii: "'")
        return [apostrophe] + value.utf8.flatMap { $0 == apostrophe ? Array("'\\''".utf8) : [$0] } + [apostrophe]
    }

    /// Accepts only comments and `[export ]NAME=word` lines; anything else refuses, so an edit never guesses.
    static func assignments(_ bytes: [UInt8]) throws -> [(name: String, value: Range<Int>)] {
        let unclear = PickerError.failed("destination has a line that is not NAME=value")
        let blank: Set<UInt8> = [9, 32], newline: UInt8 = 10, hash = UInt8(ascii: "#")
        var result: [(name: String, value: Range<Int>)] = []
        var i = 0
        // Outside quotes a shell makes the carriage return part of the value.
        func checkReturn() throws {
            if i < bytes.count, bytes[i] == 13 { throw PickerError.failed("destination has Windows line endings") }
        }
        func skipBlanks() { while i < bytes.count, blank.contains(bytes[i]) { i += 1 } }
        while i < bytes.count {
            skipBlanks()
            try checkReturn()
            if i < bytes.count, bytes[i] != newline, bytes[i] != hash {
                if bytes[i...].starts(with: Array("export ".utf8)) { i += 7; skipBlanks() }
                guard let equals = bytes[i...].firstIndex(of: UInt8(ascii: "=")) else { throw unclear }
                let name = String(decoding: bytes[i..<equals], as: UTF8.self)
                guard isName(name) else { throw unclear }
                i = equals + 1
                let start = i
                var open: UInt8?
                while i < bytes.count {
                    let byte = bytes[i]
                    if byte == UInt8(ascii: "\\"), open != UInt8(ascii: "'") {
                        // Before a newline it joins two lines into one value.
                        guard i + 1 < bytes.count, bytes[i + 1] != newline else { throw unclear }
                        i += 2
                        continue
                    }
                    if open == nil { try checkReturn() }
                    if let quote = open { if byte == quote { open = nil } }
                    else if byte == UInt8(ascii: "'") || byte == UInt8(ascii: "\"") { open = byte }
                    else if byte == newline || blank.contains(byte) { break }
                    else if ";&|()<>`".utf8.contains(byte) { throw unclear }
                    i += 1
                }
                guard open == nil else { throw unclear }
                result.append((name, start..<i))
                skipBlanks()
                try checkReturn()
            }
            if i < bytes.count, bytes[i] == hash { while i < bytes.count, bytes[i] != newline { i += 1 } }
            guard i == bytes.count || bytes[i] == newline else { throw unclear }
            i += 1
        }
        return result
    }

    public static func isName(_ text: String) -> Bool {
        text.range(of: "^[A-Za-z_][A-Za-z0-9_]*\\z", options: .regularExpression) != nil
    }
}
