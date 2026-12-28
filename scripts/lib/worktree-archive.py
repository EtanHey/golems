#!/usr/bin/env python3
"""worktree-gc's evidence helper. Never deletes anything.

  worktree-archive.py nested-git <worktree>
      exit 0: no .git below the root; exit 3: one found (printed); exit 1: scan failed.
  worktree-archive.py archive <worktree> <dest> [<fallback-dest>]
      Copies every ignored path that is not a regenerable cache (git's own excludes, including
      core.excludesFile) to <dest>/<relpath>, verifies each file's sha256 against the source and
      writes <dest>/RECEIPT.tsv (relpath, kind, size, sha256). Prints one summary line.
      exit 0: archived or nothing to archive; exit 1: failed (the caller must KEEP).
"""
import hashlib
from datetime import date
from functools import cache
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import unicodedata

# Names are disposable only at known cache roots. An ignored data ancestor or
# any docs.local directory protects every descendant, including these names.
REGENERABLE = {
    "node_modules", ".venv", "venv", ".build", ".next", "dist", "build", "target", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".turbo", ".parcel-cache", ".swiftpm",
    "DerivedData", "coverage", ".nyc_output", ".DS_Store", "tsconfig.tsbuildinfo", "next-env.d.ts",
    ".eslintcache", ".test-tmp", ".hypothesis", "htmlcov", ".tox", ".gradle", ".expo", ".svelte-kit",
    ".wrangler", "storybook-static", ".pnpm-store",
}

# Verified against M1 voicelayer s12m1/.build.noindex/swift. These names
# are disposable only inside a container identified as SwiftPM scratch.
SWIFTPM_OUTPUT = {
    'debug', 'release', 'checkouts', 'repositories', 'artifacts',
    'workspace-state.json', '.lock', 'ModuleCache', 'index',
    'build.db', 'debug.yaml', 'release.yaml', 'plugin-tools.yaml',
}


def swiftpm_output(name):
    return name in SWIFTPM_OUTPUT or bool(re.fullmatch(
        r'(?:arm64|arm64e|aarch64|x86_64|i[3-6]86|wasm32)-'
        r'(?:apple|unknown|pc)-[A-Za-z0-9_.-]+', name))


def protected_docs(full):
    if not stat.S_ISDIR(os.lstat(full).st_mode):
        return False
    for _here, dirs, _files in os.walk(full, onerror=_raise):
        if any(d.casefold() == 'docs.local' for d in dirs):
            return True
    return False


def swiftpm_scratch(full):
    # A name such as "swift" alone is not authority to discard proof files.
    if os.path.islink(full) or not os.path.isdir(full):
        return False
    names = os.listdir(full)
    if 'workspace-state.json' not in names:
        return False
    state = os.lstat(os.path.join(full, 'workspace-state.json'))
    return stat.S_ISREG(state.st_mode) and (
        '.lock' in names or any(n not in SWIFTPM_OUTPUT and swiftpm_output(n) for n in names))


def expand_build_container(root, rel, scratch=False):
    keep = []
    scratch = scratch or swiftpm_scratch(os.path.join(root, rel))
    for name in sorted(os.listdir(os.path.join(root, rel))):
        child = rel + '/' + name
        full = os.path.join(root, child)
        if name.casefold() == 'docs.local' or os.path.islink(full):
            keep.append(child)
        elif name == '.build.noindex' and os.path.isdir(full):
            keep.extend(expand_build_container(root, child))
        elif (scratch and swiftpm_output(name)) or regenerable(name):
            if protected_docs(full):
                keep.append(child)
        elif swiftpm_scratch(full):
            keep.extend(expand_build_container(root, child, scratch=True))
        else:
            # Unknown children are data ancestors: preserve everything below,
            # including cache-looking names, just as expand() does elsewhere.
            keep.append(child)
    return keep


def regenerable(name):
    return name in REGENERABLE or name.startswith(".venv") or name.endswith(".egg-info")


def nested_git(root):
    for dirpath, dirnames, filenames in os.walk(root, onerror=_raise):
        here = os.path.relpath(dirpath, root)
        if here != "." and (".git" in dirnames or ".git" in filenames):
            print(here)
            return 3
        dirnames[:] = [d for d in dirnames if not (here == "." and d == ".git")]
    return 0


def _raise(err):
    raise err


@cache
def trim_outputs():
    # Only strict close needs trim-builds' list. The planner imports this
    # module for the nightly archive policy without using that list.
    return frozenset(Path(__file__).with_name("trim-build-output-names.txt").read_text().splitlines())


def expand(root, rel, *, dropped=None):
    """Only known ignored cache roots are disposable, never data inside an ignored ancestor."""
    parts = rel.split("/")
    if any(p.casefold() == "docs.local" for p in parts):
        return [rel]
    full = os.path.join(root, rel)
    if os.path.islink(full):
        return [rel]
    if os.path.isdir(full):
        # ls-files --directory aggregates directories whose children are all
        # ignored, even when the parent itself has no ignore rule (e.g. ui/).
        ignored = subprocess.run(["git", "-C", root, "check-ignore", "-q", "--", rel + "/"])
        if ignored.returncode == 1:
            return [leaf for child in sorted(os.listdir(full))
                    for leaf in expand(root, rel + "/" + child, dropped=dropped)]
        ignored.check_returncode()
    if dropped is not None:
        protected_parent = any(p.casefold().startswith(".build") and p != ".build"
                               for p in parts[:-1])
        if (os.path.isdir(full) and parts[-1] in trim_outputs() and not protected_parent
                and not protected_docs(full)):
            dropped.append(rel)
            return []
        return [rel]
    canonical = (len(parts) == 1 or parts[:-1] == ["ui"] or
                 (len(parts) == 3 and parts[0] == "packages") or
                 parts[-1] == "__pycache__")
    if canonical and parts[-1] == '.build.noindex' and os.path.isdir(full):
        return expand_build_container(root, rel)
    if not canonical or not regenerable(parts[-1]):
        return [rel]
    # Even a cache root can contain durable docs.local receipts.
    if protected_docs(full):
        return [rel]
    return []


def copy_regular(src, dst):
    """Never open FIFOs/devices/sockets, and never follow symlinks."""
    mode = os.lstat(src).st_mode
    if stat.S_ISLNK(mode):
        os.symlink(os.readlink(src), dst)
    elif stat.S_ISREG(mode):
        shutil.copy2(src, dst)
    elif stat.S_ISDIR(mode):
        os.makedirs(dst)
        for name in sorted(os.listdir(src)):
            copy_regular(os.path.join(src, name), os.path.join(dst, name))
        shutil.copystat(src, dst)


def escape_field(value):
    return str(value).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest(base, rel):
    """[(relpath, kind, size, digest)] for a file, symlink or tree at base/rel."""
    out, top = [], os.path.join(base, rel)
    if os.path.islink(top) or not os.path.isdir(top):
        paths = [rel]
    else:
        paths = []
        for dirpath, dirnames, filenames in os.walk(top, onerror=_raise):
            for name in dirnames + filenames:
                p = os.path.join(dirpath, name)
                if name in filenames or os.path.islink(p):
                    paths.append(os.path.relpath(p, base))
    for p in sorted(paths):
        full = os.path.join(base, p)
        if os.path.islink(full):
            target = os.readlink(full)
            out.append((p, "symlink", len(target), hashlib.sha256(target.encode()).hexdigest()))
        elif stat.S_ISREG(os.lstat(full).st_mode):
            out.append((p, "file", os.lstat(full).st_size, sha256(full)))
        else:
            out.append((p, "special", os.lstat(full).st_size, "-"))
    return out


def ignored_roots(root):
    listed = subprocess.run(
        ["git", "-C", root, "ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory"],
        capture_output=True, check=True).stdout
    entries = sorted({os.fsdecode(e).rstrip("/") for e in listed.split(b"\0") if e})
    # --directory lists nested entries too (packages/, packages/x/, ...): keep the top-most.
    return [e for e in entries if not any(e.startswith(o + "/") for o in entries if o != e)]


def archive_paths(root):
    return [leaf for e in ignored_roots(root) for leaf in expand(root, e)]


def receipt_line(row):
    return "\t".join(escape_field(x) for x in row) + "\n"


def verify_archive(root, dest):
    # Rediscover roots even if the first pass found only disposable caches.
    keep = archive_paths(root)
    if not keep and not dest:
        return 0
    if not dest or not os.path.isdir(dest) or os.path.islink(dest):
        raise ValueError("ignored files without a verified archive")
    rows = []
    for rel in keep:
        dst = os.path.join(dest, rel)
        saved = manifest(dest, rel) if os.path.lexists(dst) else []
        current = manifest(root, rel)
        if saved != [row for row in current if row[1] != "special"]:
            raise ValueError("ignored data or archive changed: " + rel)
        rows.extend(current)
    receipt = Path(dest) / "RECEIPT.tsv"
    if not stat.S_ISREG(receipt.lstat().st_mode) or receipt.read_text() != "".join(map(receipt_line, rows)):
        raise ValueError("ignored file list or archive receipt changed")
    return 0


def archive(root, dests):
    keep = archive_paths(root)
    if not keep:
        print("no archive needed (only regenerable caches ignored)")
        return 0
    dest = next((d for d in dests if not os.path.exists(d)), None)
    if dest is None:
        print("archive destination already exists: " + dests[-1])
        return 1
    rows = []
    for rel in keep:
        src = os.path.join(root, rel)
        dst = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        copy_regular(src, dst)
        want = manifest(root, rel)
        got = manifest(dest, rel) if os.path.lexists(dst) else []
        if [row for row in want if row[1] != "special"] != got:
            print("copy unverified for " + rel + " in " + dest)
            return 1
        rows.extend(want)
    # An ignored root entry may already own the receipt name.
    with open(os.path.join(dest, "RECEIPT.tsv"), "x") as fh:
        for row in rows:
            fh.write(receipt_line(row))
    print(f"archived {len(keep)} path(s), {len(rows)} file(s) to {dest} (receipt {dest}/RECEIPT.tsv)")
    return 0


def git(root, *args, **kwargs):
    result = subprocess.run(["git", "-C", str(root), "-c", "core.fsmonitor=false", *args],
                            capture_output=True, timeout=90, **kwargs)
    if result.returncode:
        raise ValueError(f"Git {args[0]} refused: {os.fsdecode(result.stderr).strip()}")
    return result.stdout


def names(raw):
    return {os.fsdecode(item).rstrip("/") for item in raw.split(b"\0") if item}


def close_inventory(root, digest):
    diff = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames")
    patches = (git(root, *diff, "--cached", "--binary"), git(root, *diff, "--binary")) if digest else ()
    changed = names(git(root, *diff, "--cached", "--name-only", "-z"))
    changed |= names(git(root, *diff, "--name-only", "-z"))
    untracked = names(git(root, "ls-files", "-z", "--others", "--exclude-standard"))
    dropped = []
    ignored = {leaf for rel in ignored_roots(root) for leaf in expand(root, rel, dropped=dropped)}
    keep, discard, spellings = {}, {}, {}

    def scan(relative, rows):
        path = root / relative
        if relative in rows:
            return
        key = unicodedata.normalize("NFC", relative).casefold()
        if key in spellings and spellings[key] != relative:
            raise ValueError(f"name collision: {relative} and {spellings[key]}")
        spellings[key] = relative
        if any(part.casefold() == ".git" for part in Path(relative).parts):
            raise ValueError(f"nested Git metadata: {relative}")
        if path.parent.resolve(strict=True) != path.parent:
            raise ValueError(f"symlink parent: {relative}")
        info = path.lstat()
        mode = info.st_mode
        if stat.S_ISLNK(mode):
            link = os.readlink(path)
            if os.path.isabs(link) or not path.resolve().is_relative_to(root):
                raise ValueError(f"symlink cannot be filed safely: {relative}")
            rows[relative] = (mode, info.st_size, link)
        elif stat.S_ISDIR(mode):
            if not mode & 0o444 or not mode & 0o111 or not os.access(path, os.R_OK | os.X_OK):
                raise ValueError(f"unreadable directory: {relative}")
            rows[relative] = (mode, 0, None)
            for child in sorted(path.iterdir()):
                scan(str(child.relative_to(root)), rows)
        elif stat.S_ISREG(mode):
            if not mode & 0o444 or not os.access(path, os.R_OK):
                raise ValueError(f"unreadable file: {relative}")
            rows[relative] = (mode, info.st_size, sha256(path) if digest else None)
        else:
            raise ValueError(f"special file: {relative}")

    for relative in sorted(ignored | untracked | {"docs.local"}):
        if os.path.lexists(root / relative):
            scan(relative, keep)
    for relative in sorted(changed):
        path = root / relative
        if os.path.lexists(path):
            if stat.S_ISDIR(path.lstat().st_mode):
                raise ValueError(f"tracked path replaced by a directory: {relative}")
            scan(relative, keep)
    for relative in sorted(dropped):
        if git(root, "ls-files", "-z", "--", ":(literal,icase)" + relative):
            raise ValueError(f"build candidate contains tracked files: {relative}")
        scan(relative, discard)
    if set(keep) & set(discard):
        raise ValueError("build output overlaps paths to archive")
    return keep, discard, dropped, changed, untracked, patches


def close_destination(main, root, head, branch):
    label = f"detached-{root.name}" if branch == "(detached)" else branch
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", label).strip("-.")[:140] or "worktree"
    path_id = hashlib.sha256(os.fsencode(root)).hexdigest()[:12]
    candidate = main / "docs.local/worktrees-closed" / f"{date.today().isoformat()}-{slug}-{head[:12]}-{path_id}"
    for parent in (candidate.parent.parent, candidate.parent):
        if os.path.lexists(parent) and (parent.is_symlink() or not parent.is_dir()):
            raise ValueError(f"unsafe archive parent: {parent}")
    if os.path.lexists(candidate):
        raise ValueError(f"archive destination exists: {candidate}")
    return candidate


def checked_bytes(path, content):
    with path.open("xb") as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
    if path.read_bytes() != content:
        raise ValueError(f"archive readback failed: {path}")


def close_guard(root, main, head, branch):
    for directory in (root, main):
        if directory.resolve(strict=True) != directory:
            raise ValueError(f"checkout path changed: {directory}")
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if git(root, *common) != git(main, *common) or root == main:
        raise ValueError("target is not a linked checkout of this repository")
    if git(root, "rev-parse", "HEAD").decode().strip() != head:
        raise ValueError("HEAD changed during close")
    ref = subprocess.run(["git", "-C", str(root), "symbolic-ref", "--quiet", "--short", "HEAD"],
                         capture_output=True, text=True, timeout=10)
    if ref.returncode not in (0, 1) or (ref.stdout.rstrip("\n") or "(detached)") != branch:
        raise ValueError("branch changed during close")


def copy_local_files(root, destination, keep):
    files = destination / "files"
    files.mkdir()
    for relative, row in sorted(keep.items()):
        target = files / relative
        source = root / relative
        mode, _, content = row
        if stat.S_ISDIR(mode):
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if stat.S_ISLNK(mode):
            target.symlink_to(content)
            if os.readlink(target) != content:
                raise ValueError(f"symlink copy failed: {relative}")
        else:
            with source.open("rb") as incoming, target.open("xb") as outgoing:
                shutil.copyfileobj(incoming, outgoing)
                outgoing.flush()
                os.fsync(outgoing.fileno())
            shutil.copystat(source, target)
            if sha256(target) != content:
                raise ValueError(f"copy readback failed: {relative}")


def archive_state(root, destination, head, branch, pr, base_ref, inventory, mode):
    keep, discard, dropped, changed, untracked, patches = inventory
    copy_local_files(root, destination, keep)
    saved = []
    for name, patch in zip(("staged.patch", "unstaged.patch"), patches):
        if patch:
            checked_bytes(destination / name, patch)
            saved.append(name)
    bundle_receipt = None
    if git(root, "rev-list", "-1", "HEAD", "--not", "--remotes"):
        bundle = destination / "work.bundle"
        # Pin a prerequisite reachable from the fetched default branch. The
        # explicit exclusion also prevents a full-history bundle if a remote
        # tracking ref moves after this check.
        prerequisite = git(root, "merge-base", head, base_ref).decode().strip()
        git(root, "bundle", "create", str(bundle), "HEAD", "^" + prerequisite,
            "--not", "--remotes")
        git(root, "bundle", "verify", str(bundle))
        if not git(root, "bundle", "list-heads", str(bundle)).startswith(head.encode() + b" "):
            raise ValueError("bundle HEAD did not verify")
        with bundle.open("rb") as stream:
            os.fsync(stream.fileno())
        bundle_receipt = {"bytes": bundle.stat().st_size, "sha256": sha256(bundle)}
        saved.append(bundle.name)
    manifest = {"source": str(root), "head": head, "branch": branch, "pr": pr or None,
                "files": keep, "build_output": dropped, "changed": sorted(changed),
                "untracked": sorted(untracked), "bundle": bundle_receipt}
    checked_bytes(destination / "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
    action = "Build output omitted" if mode == "file" else "Build output for Git to drop"
    text = [
        "# Worktree closeout", "", f"Branch {branch}", f"HEAD {head}",
        f"PR {pr or '(default branch ancestry; no PR recorded)'}", "",
        f"Copied {len(keep)} entries ({sum(row[1] for row in keep.values())} bytes) to files/.",
        f"{action} ({sum(row[1] for row in discard.values())} bytes): " +
        (", ".join(dropped[:8]) or "none"),
        "See manifest.json for the full lists and hashes.",
        f"Git recovery files: {', '.join(saved) or 'none needed'}.",
        "If interrupted, preserve originals/ and index.before until recovery is complete.",
    ]
    checked_bytes(destination / "README.md", ("\n".join(text) + "\n").encode())
    for here, _, _ in walk_directories(destination):
        fd = os.open(here, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def walk_directories(path):
    yield from os.walk(path, topdown=False, onerror=_raise)
    yield path.parent, (), ()


def file_key(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def restore_originals(root, originals):
    for relative, source in originals.items():
        target = root / relative
        if target.parent.resolve(strict=True) != target.parent:
            raise ValueError(f"cannot restore through symlink: {relative}")
        if source.is_symlink():
            target.symlink_to(os.readlink(source))
        else:
            os.link(source, target)  # Never overwrite a path made by another writer.
        source.unlink()


def require_idle(root, retire):
    handles = retire.open_handles(root)
    if handles:
        raise ValueError(retire.handle_reason(handles))


def close_remove(root, main, destination, head, branch, inventory, retire):
    keep, _, _, changed, untracked, _ = inventory
    admin = Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir")).rstrip("\n"))
    index = admin / "index"
    before_index = file_key(index)
    if any(os.path.lexists(admin / name) for name in
           ("index.lock", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-apply", "rebase-merge", "sequencer")):
        raise ValueError("Git operation in progress; checkout retained")
    if changed:
        checked_bytes(destination / "index.before", index.read_bytes())
    originals, generated = {}, {}
    normalized_index, restore_attempted = None, False
    removed = False
    try:
        for relative in sorted((changed | untracked) & keep.keys()):
            source, target = root / relative, destination / "originals" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.parent.resolve(strict=True) != source.parent:
                raise ValueError(f"source parent changed: {relative}")
            source.rename(target)
            originals[relative] = target
            content = os.readlink(target) if target.is_symlink() else sha256(target)
            if content != keep[relative][2]:
                raise ValueError(f"source changed during migration: {relative}")
        if changed:
            if file_key(index) != before_index or os.path.lexists(admin / "index.lock"):
                raise ValueError("Git index changed before normalization")
            pathspec = b"".join(os.fsencode(relative) + b"\0" for relative in sorted(changed))
            restore_attempted = True
            git(root, "--literal-pathspecs", "restore", "--source=HEAD", "--staged", "--worktree",
                "--pathspec-from-file=-", "--pathspec-file-nul", input=pathspec)
            generated = {relative: file_key(root / relative) for relative in changed}
            normalized_index = file_key(index)
        if git(root, "status", "--porcelain", "--untracked-files=all", "-z"):
            raise ValueError("checkout is still dirty after filing")
        require_idle(root, retire)
        close_guard(root, main, head, branch)
        current, current_discard, *_ = close_inventory(root, digest=True)
        expected = {name: row for name, row in keep.items() if name not in changed | untracked}
        if ({name: row for name, row in current.items() if name not in changed} != expected
                or current_discard != inventory[1]):
            raise ValueError("ignored files or build output changed after filing")
        result = retire.git(main, "worktree", "remove", str(root))
        if result.returncode:
            raise ValueError(f"Git refused removal of {root}: {result.stderr.strip()}")
        removed = True
        observed = {
            "schema": "workspace-lifecycle/receipt/v1", "disposition": "REMOVED",
            "path": str(root), "repo_common_dir": str(admin.parent.parent),
            "head": head, "branch": branch, "remove_rc": result.returncode,
            "archive": str(destination),
        }
        errors = retire.observe(observed, main, root)
        if errors or observed.get("physical_after") is not False or observed.get("registered_after") is not False:
            raise ValueError(f"Git remove returned zero but absence proof failed: {errors}")
        checked_bytes(destination / "retirement.json", (json.dumps(observed, indent=2) + "\n").encode())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        if not removed and root.is_dir():
            try:
                if restore_attempted:
                    if normalized_index is None or file_key(index) != normalized_index:
                        raise ValueError("Git index recovery requires manual inspection")
                    for relative, expected in generated.items():
                        if file_key(root / relative) != expected:
                            raise ValueError(f"file changed after Git normalization: {relative}")
                    replacement = admin / "index.lock"
                    checked_bytes(replacement, (destination / "index.before").read_bytes())
                    for relative, expected in generated.items():
                        if expected is not None:
                            (root / relative).unlink()
                    replacement.replace(index)
                restore_originals(root, originals)
            except (OSError, ValueError) as rollback:
                raise ValueError(f"{error}; restore incomplete: {rollback}; originals filed at {destination}") from error
        raise ValueError(f"{error}; archive at {destination}") from error
    for original in originals.values():
        original.unlink()


def close_filing(root, main, head, branch, pr, base_ref, mode):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "workspace"))
    import retire

    root, main = Path(root), Path(main)
    close_guard(root, main, head, branch)
    if mode == "remove":
        require_idle(root, retire)
    destination = close_destination(main, root, head, branch)
    inventory = close_inventory(root, digest=mode != "plan")
    keep, discard, _, _, _, _ = inventory
    if mode == "plan":
        print(f"{sum(row[1] for row in keep.values())}\t{sum(row[1] for row in discard.values())}")
        return
    git(main, "check-ignore", "--quiet", "--", str(destination) + "/")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.mkdir(mode=0o700)
    archive_state(root, destination, head, branch, pr, base_ref, inventory, mode)
    if close_inventory(root, digest=True) != inventory:
        raise ValueError(f"worktree changed while filing: {root}")
    close_guard(root, main, head, branch)
    if mode == "file":
        print(f"worktree-close: filed {destination}; T3 owns removal of {root}")
        return
    require_idle(root, retire)
    close_remove(root, main, destination, head, branch, inventory, retire)
    print(f"worktree-close: removed {root}; filed {destination}; proof: absent from git worktree list --porcelain")


def main(argv):
    try:
        if len(argv) == 8 and argv[0] == "close" and argv[-1] in ("plan", "file", "remove"):
            close_filing(*argv[1:])
            return 0
        if len(argv) == 2 and argv[0] == "nested-git":
            return nested_git(argv[1])
        if len(argv) >= 3 and argv[0] == "archive":
            return archive(argv[1], argv[2:])
        if len(argv) == 3 and argv[0] == "verify":
            return verify_archive(argv[1], argv[2])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        print(f"worktree-archive failed: {err}")
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
