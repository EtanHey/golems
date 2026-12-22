#!/usr/bin/env python3
"""Resolve a concrete model using the gatherer's checkout/release config lookup.

With --options, print the role's t3_delegate.options as a delegate_task literal
({} or {key: value, ...}) so plans pass only what the role file says.
"""
import importlib.util
import json
from pathlib import Path
import sys


def main(role, want_options):
    spec = importlib.util.spec_from_file_location('visual', Path(__file__).with_name('visual-gather.py'))
    visual = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(visual)
    path = visual.roles_file()
    try:
        entry = json.loads(path.read_text())['roles'][role]
        if want_options:
            options = entry['t3_delegate']['options']
            if not isinstance(options, dict):
                raise ValueError('expected t3_delegate.options object')
            print('{' + ', '.join(f'{key}: {json.dumps(value)}' for key, value in options.items()) + '}')
            return
        model = entry['model']
        if not isinstance(model, str) or not model.strip():
            raise ValueError('expected non-empty concrete model ID')
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f'invalid model role {role} in {path}: {error}') from None
    print(model)


if __name__ == '__main__':
    try:
        args = sys.argv[1:]
        want_options = args[1:] == ['--options']
        if len(args) != 1 and not want_options:
            raise ValueError('usage: model-role.py <role> [--options]')
        main(args[0], want_options)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
