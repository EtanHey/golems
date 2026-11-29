"""Local-only skill snapshot; imports the installed-skills ratchet's hash policy."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

spec = importlib.util.spec_from_file_location('installed_skills', Path(__file__).with_name('installed-skills.py'))
skills = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skills)
spec = importlib.util.spec_from_file_location('sync_m1', Path(__file__).with_name('sync-m1.py'))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


def commit(directory):
    try:
        value = subprocess.check_output(['git', '-C', str(directory), 'rev-parse', 'HEAD'],
                                        text=True, stderr=subprocess.DEVNULL, timeout=10).strip()
        skills.commit(value)
        return value
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def snapshot(mode, source, home, prefix):
    roots = [Path(home) / r for r in skills.ROOTS]
    gemini = Path(home) / '.gemini/config/skills'
    if gemini.exists(): roots.append(gemini)
    if mode == 'release-channel': roots.append(Path(prefix) / 'bin')
    # Completeness is independent of cross-host equality: both hosts can lack
    # the same new skill. Do not infer catalog coverage from whole-root hashes.
    catalog_errors = []
    catalog = json.loads((Path(source) / 'skills/catalog.json').read_text())
    if catalog.get('schema') != 1 or set(catalog.get('roots', {})) != {'claude', 'agents'}:
        raise ValueError('invalid skills catalog')
    for names in catalog['roots'].values():
        skills.names(names, nonempty=True)
    for root, client in zip(skills.ROOTS, ('claude', 'agents', 'agents')):
        for name in catalog['roots'][client]:
            skills.name(name)
            entry = Path(home) / root / name
            if not entry.exists() and not entry.is_symlink():
                catalog_errors.append('local: ' + root + '/' + name + ' missing' if mode == 'release-channel' else
                                      root + '/' + name + ': host 0 name missing')
            elif not (entry / 'SKILL.md').is_file():
                catalog_errors.append('local: ' + root + '/' + name + ' required readable skill missing' if mode == 'release-channel' else
                                      root + '/' + name + ': host 0 required readable skill missing')
    records, identities, excluded = [], [], []
    for root in roots:
        records.append(dict(path=str(root), tree_sha256=skills.tree_sha256(root)))
        if root == Path(prefix) / 'bin': continue
        targets = []
        for entry in sorted(root.iterdir()):
            app_managed = skills.app_managed(root.relative_to(Path(home)).as_posix(), entry.name)
            owner = None if app_managed else sync.managed_link(entry, Path(home))
            vendor = mode == 'checkout' and owner == 'release'
            if not app_managed and entry.name not in skills.RECEIPT_IGNORED and owner and not vendor:
                targets.append(entry.resolve(strict=True))
            else:
                excluded.append(dict(path=str(entry), kind='vendor' if vendor else 'symlink' if entry.is_symlink() else
                                     'directory' if entry.is_dir() else 'file', count=1))
                if vendor: excluded[-1]['resolved_target'] = str(entry.resolve(strict=True))
        if mode == 'checkout':
            commits = {commit(p if p.is_dir() else p.parent) for p in targets}
            identities.append(dict(path=str(root), commits=sorted(c for c in commits if c),
                                   unresolved=None in commits))
    owned = {c for row in identities for c in row['commits']}
    checkout_commit = next(iter(owned)) if len(owned) == 1 else commit(source)
    return dict(catalog_errors=catalog_errors, roots=records, root_commits=identities, excluded=excluded, commit=checkout_commit if mode == 'checkout' else
                json.loads((Path(prefix) / 'release.json').read_text())['commit'])


if __name__ == '__main__':
    try:
        print(json.dumps(snapshot(*sys.argv[1:]), sort_keys=True))
    except (OSError, ValueError) as error:
        print('skills receipt snapshot: ' + str(error), file=sys.stderr)
        sys.exit(1)
