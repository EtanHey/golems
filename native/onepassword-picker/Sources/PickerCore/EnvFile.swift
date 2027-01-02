import Foundation

public enum PickerError: Error, Equatable {
    case failed(String) // Fixed text only: the caller reads it. Never a value or an item name.
    case exists(Set<String>)
}

/// One `~/.config/<tool>/<name>.env` file that agents load with `set -a; . file`.
public struct EnvFile {
    public let path: String
    let config: String, folder: String, name: String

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
        guard access(path, F_OK) == 0 || errno != ENOENT else { return [] }
        let fd = try openFile(AT_FDCWD, path, O_RDONLY)
        defer { close(fd) }
        return Set(try Self.assignments(try read(fd)).map(\.name))
    }

    /// Edits in place, under a lock: a sibling temp file would be a second copy of every key.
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
        let fd = try openFile(directory, name, O_RDWR | O_CREAT)
        defer { close(fd) }
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else { throw PickerError.failed("another program is writing the destination file") }
        let before = try read(fd)
        let found = try Self.assignments(before)
        let unapproved = Set(found.map(\.name)).intersection(values.keys).subtracting(replacing)
        guard unapproved.isEmpty else { throw PickerError.exists(unapproved) }
        var after = before
        for old in found.reversed() {
            if let value = values[old.name] { after.replaceSubrange(old.value, with: Self.quote(value).utf8) }
        }
        if let last = after.last, last != 10 { after.append(10) }
        for (key, value) in values.sorted(by: { $0.key < $1.key }) where !found.contains(where: { $0.name == key }) {
            after += Array("\(key)=\(Self.quote(value))\n".utf8)
        }
        guard fchmod(directory, 0o700) == 0, fchmod(fd, 0o600) == 0 else {
            throw PickerError.failed("could not make the destination private")
        }
        guard write(fd, after) else {
            _ = write(fd, before)
            throw PickerError.failed("could not write the destination file")
        }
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
            if lstat(directory + "/.git", &info) == 0 { throw PickerError.failed("destination is inside a git repository") }
            directory = String(directory[..<(directory.lastIndex(of: "/") ?? directory.startIndex)])
        }
    }

    private func openFile(_ directory: Int32, _ path: String, _ flags: Int32) throws -> Int32 {
        // Look before opening: a 1Password-mounted .env is a pipe, and opening one prompts.
        var info = stat()
        if fstatat(directory, path, &info, AT_SYMLINK_NOFOLLOW) == 0, info.st_mode & S_IFMT != S_IFREG {
            throw PickerError.failed("destination is not an ordinary file")
        }
        let fd = openat(directory, path, flags | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw PickerError.failed("could not open the destination file") }
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_nlink == 1, info.st_uid == getuid() else {
            close(fd)
            throw PickerError.failed("destination is not an ordinary file of yours")
        }
        return fd
    }

    private func read(_ fd: Int32) throws -> [UInt8] {
        do { return [UInt8](try FileHandle(fileDescriptor: fd, closeOnDealloc: false).readToEnd() ?? Data()) }
        catch { throw PickerError.failed("could not read the destination file") }
    }

    private func write(_ fd: Int32, _ bytes: [UInt8]) -> Bool {
        var done = 0
        while done < bytes.count {
            let count = bytes.withUnsafeBytes { pwrite(fd, $0.baseAddress?.advanced(by: done), bytes.count - done, off_t(done)) }
            if count <= 0 { return false }
            done += count
        }
        return ftruncate(fd, off_t(bytes.count)) == 0 && fsync(fd) == 0
    }

    static func quote(_ value: String) -> String {
        value.range(of: "^[A-Za-z0-9_./:@%+=,-]+\\z", options: .regularExpression) != nil
            ? value : "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    /// Accepts only comments and `[export ]NAME=word` lines; anything else refuses, so an edit never guesses.
    static func assignments(_ bytes: [UInt8]) throws -> [(name: String, value: Range<Int>)] {
        let unclear = PickerError.failed("destination has a line that is not NAME=value")
        let blank: Set<UInt8> = [9, 13, 32], newline: UInt8 = 10, hash = UInt8(ascii: "#")
        var result: [(name: String, value: Range<Int>)] = []
        var i = 0
        func skipBlanks() { while i < bytes.count, blank.contains(bytes[i]) { i += 1 } }
        while i < bytes.count {
            skipBlanks()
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
                    if byte == UInt8(ascii: "\\"), open != UInt8(ascii: "'") { i += 2; continue }
                    if let quote = open { if byte == quote { open = nil } }
                    else if byte == UInt8(ascii: "'") || byte == UInt8(ascii: "\"") { open = byte }
                    else if byte == newline || blank.contains(byte) { break }
                    else if ";&|()<>`".utf8.contains(byte) { throw unclear }
                    i += 1
                }
                guard open == nil, i <= bytes.count else { throw unclear }
                result.append((name, start..<i))
                skipBlanks()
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
