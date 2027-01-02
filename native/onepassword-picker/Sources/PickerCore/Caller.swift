import Darwin
import Foundation

/// Who is asking, as that process reports it. Any program can give itself any name, so this is never proof.
public struct Caller: Equatable {
    public let name: String, folder: String?

    /// The nearest process above `pid` that is neither a shell nor another copy of this program.
    public init(above pid: pid_t = getpid()) {
        let wrappers: Set = ["sh", "bash", "zsh", "dash", "fish", "env", "script", "login"]
        let own = Self.program(getpid())
        var process = pid
        while let parent = Self.parent(process), parent > 1 {
            process = parent
            guard let name = Self.reportedName(process), !wrappers.contains(name), Self.program(process) != own else { continue }
            (self.name, folder) = (Self.clean(name), Self.folder(process).map(Self.clean))
            return
        }
        (name, folder) = ("A program", nil)
    }

    /// Control and direction characters could disguise the text around the name.
    static func clean(_ text: String) -> String {
        let hidden: Set<Unicode.GeneralCategory> = [.control, .format, .lineSeparator, .paragraphSeparator]
        return String(String.UnicodeScalarView(text.unicodeScalars.filter { !hidden.contains($0.properties.generalCategory) }))
    }

    private static func parent(_ pid: pid_t) -> pid_t? {
        var info = proc_bsdinfo()
        let size = Int32(MemoryLayout.size(ofValue: info))
        return proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size ? pid_t(info.pbi_ppid) : nil
    }

    private static func program(_ pid: pid_t) -> String? {
        var path = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
        return proc_pidpath(pid, &path, UInt32(path.count)) > 0 ? String(cString: path) : nil
    }

    private static func folder(_ pid: pid_t) -> String? {
        var info = proc_vnodepathinfo()
        let size = Int32(MemoryLayout.size(ofValue: info))
        guard proc_pidinfo(pid, PROC_PIDVNODEPATHINFO, 0, &info, size) == size else { return nil }
        return withUnsafeBytes(of: &info.pvi_cdir.vip_path) { String(decoding: $0.prefix { $0 != 0 }, as: UTF8.self) }
    }

    /// The last part of argv[0]: a versioned program file can be called "2.1.0" while the process says "claude".
    private static func reportedName(_ pid: pid_t) -> String? {
        var request = [CTL_KERN, KERN_PROCARGS2, pid], size = 0
        guard sysctl(&request, 3, nil, &size, nil, 0) == 0 else { return nil }
        var bytes = [UInt8](repeating: 0, count: size)
        guard sysctl(&request, 3, &bytes, &size, nil, 0) == 0 else { return nil }
        // The layout is: argument count, program path, zeros, argv[0]. The environment comes later and is not read.
        let first = bytes.prefix(size).dropFirst(4).drop { $0 != 0 }.drop { $0 == 0 }.prefix { $0 != 0 }
        let name = String(decoding: first, as: UTF8.self).split(separator: "/").last.map(String.init)
        return name.map { $0.hasPrefix("-") ? String($0.dropFirst()) : $0 }
    }
}
