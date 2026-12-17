"""Process environment whose failure repr lists names and never values."""

from collections.abc import Mapping


class RedactedEnv(Mapping):
    """Mapping ``subprocess`` can execute. ``repr`` is names only.

    Pytest prints function arguments when a test fails. A raw ``os.environ``
    copy in those arguments is the process environment. This object keeps the
    values for the child process and refuses to render them.
    """

    def __init__(self, source):
        self._pairs = tuple((str(key), str(value)) for key, value in source.items())

    def __getitem__(self, key):
        for name, value in self._pairs:
            if name == key:
                return value
        raise KeyError(key)

    def __iter__(self):
        for name, _value in self._pairs:
            yield name

    def __len__(self):
        return len(self._pairs)

    def __repr__(self):
        names = ",".join(name for name, _value in self._pairs)
        return f"RedactedEnv({names})"
