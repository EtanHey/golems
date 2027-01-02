import Darwin
import MachO

/// 1Password ties a CLI approval to the terminal session it came from, for 10 minutes. Borrowing the
/// calling agent's terminal would approve that agent's own `op` calls too, so the picker runs in a
/// fresh session with its own terminal. Its `op` calls share that terminal, which ends with the window.
enum PrivateTerminal {
    static func enter() -> Bool {
        let inherited = open("/dev/tty", O_RDWR | O_NOCTTY)
        if inherited >= 0 { close(inherited) }
        guard getsid(0) == getpid(), inherited < 0 else { respawn() }
        var main: Int32 = -1, side: Int32 = -1
        let setControllingTerminal: UInt = 0x2000_7461 // TIOCSCTTY; Swift does not import the macro.
        guard openpty(&main, &side, nil, nil, nil) == 0, ioctl(side, setControllingTerminal, 0) == 0 else { return false }
        // Both stay open for the life of the process, and only here.
        return fcntl(main, F_SETFD, FD_CLOEXEC) == 0 && fcntl(side, F_SETFD, FD_CLOEXEC) == 0
    }

    private static func respawn() -> Never {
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
        while waitpid(pid, &status, 0) < 0 && errno == EINTR {}
        guard status & 0x7f == 0 else {
            print("failed: the picker window stopped unexpectedly")
            exit(2)
        }
        exit((status >> 8) & 0xff)
    }
}
