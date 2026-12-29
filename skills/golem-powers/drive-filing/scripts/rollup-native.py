"""Exclusive renames and a crash-released lock for rollup.mjs (Python 3)."""

import ctypes
import errno
import fcntl
import os
import sys


def parent(path):
    # fd 3 is the CLI's open docs.local directory. Resolve only relative to
    # pinned directories, including when either parent is the journal.
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid rollup path")
    fd = 3
    for part in parts[:-1]:
        fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    return fd, os.fsencode(parts[-1])


def main():
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, flags = libc.renameatx_np, 0x00000004  # RENAME_EXCL
    elif sys.platform == "linux":
        rename, flags = libc.renameat2, 1  # RENAME_NOREPLACE
    else:
        sys.exit("unsupported platform for exclusive rename")

    if sys.argv[1:] == ["lock"]:
        # flock belongs to the open file description shared with the CLI.
        # Its last close (including process death) releases the lock.
        fcntl.flock(3, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    operation, source, target = sys.argv[1:]
    if operation not in ("rename-exclusive", "link-exclusive"):
        raise ValueError("unknown operation")
    src, name = parent(source)
    dst, leaf = parent(target)
    if operation == "link-exclusive":
        os.link(name, leaf, src_dir_fd=src, dst_dir_fd=dst, follow_symlinks=False)
    else:
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        if rename(src, name, dst, leaf, flags) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
    os.fsync(dst)
    os.fsync(src)


if __name__ == "__main__":
    try:
        main()
    except AttributeError:
        sys.exit("unsupported exclusive rename primitive")
    except OSError as exc:
        sys.exit(f"{errno.errorcode.get(exc.errno, 'errno')}: {exc.strerror}")
