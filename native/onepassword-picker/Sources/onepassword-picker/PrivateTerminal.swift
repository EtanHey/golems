import Darwin
import MachO

/// 1Password ties a CLI approval to the terminal session it came from, for 10 minutes. Borrowing the
/// calling agent's terminal would approve that agent's own `op` calls too, so the picker runs in a
/// fresh session with its own terminal. Its `op` calls share that terminal, which ends with the window.
enum PrivateTerminal {
    static func enter() -> Bool {
        guard getppid() != 1 else { return false } // Whoever started us is already gone.
        let inherited = open("/dev/tty", O_RDWR | O_NOCTTY)
        if inherited >= 0 { close(inherited) }
        guard getsid(0) == getpid(), inherited < 0 else { respawn() }
        var main: Int32 = -1, side: Int32 = -1
        let setControllingTerminal: UInt = 0x2000_7461 // TIOCSCTTY; Swift does not import the macro.
        guard openpty(&main, &side, nil, nil, nil) == 0, ioctl(side, setControllingTerminal, 0) == 0 else { return false }
        // Both stay open for the life of the process, and only here.
        return fcntl(main, F_SETFD, FD_CLOEXEC) == 0 && fcntl(side, F_SETFD, FD_CLOEXEC) == 0
    }

    /// Starts the picker again in a new session and hands on its exit code. The window closes when this
    /// process ends, so this process ends when its own caller does.
    private static func respawn() -> Never {
        let caller = getppid(), queue = kqueue()
        func watch(_ process: pid_t) -> Bool {
            var change = Darwin.kevent(ident: UInt(process), filter: Int16(EVFILT_PROC), flags: UInt16(EV_ADD), fflags: UInt32(NOTE_EXIT), data: 0, udata: nil)
            return kevent(queue, &change, 1, nil, 0, nil) == 0
        }
        guard watch(caller) || errno != ESRCH else { exit(2) }
        var attributes: posix_spawnattr_t?
        posix_spawnattr_init(&attributes)
        posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_SETSID))
        var size: UInt32 = 0, pid: pid_t = 0, status: Int32 = 0
        _NSGetExecutablePath(nil, &size)
        var path = [CChar](repeating: 0, count: Int(size))
        guard _NSGetExecutablePath(&path, &size) == 0,
              posix_spawn(&pid, path, nil, &attributes, CommandLine.unsafeArgv, environ) == 0 else {
            print("failed: could not start the picker window")
            exit(2)
        }
        if watch(pid) { // Otherwise it has already ended.
            var ended = Darwin.kevent()
            while kevent(queue, nil, 0, &ended, 1, nil) < 0 && errno == EINTR {}
            if ended.ident == UInt(caller) { exit(2) }
        }
        while waitpid(pid, &status, 0) < 0 && errno == EINTR {}
        guard status & 0x7f == 0 else {
            print("failed: the picker window stopped unexpectedly")
            exit(2)
        }
        exit((status >> 8) & 0xff)
    }
}
