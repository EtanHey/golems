"""Repo-wide pytest guard: a failing test's traceback never prints frame locals or arguments.

pytest's long traceback style (also the default `auto` style, for the first and last frame)
prints each frame's function arguments, and --showlocals prints every local. A fixture helper
that takes an `env` argument would put that environment in the log. pytest.ini sets
--tb=short; this hook refuses the options that bring the arguments or locals back.
Test conventions: CONTRIBUTING.md § Tests.
"""
import pytest

FORBIDDEN_STYLES = ('long', 'auto', 'native')


def pytest_cmdline_main(config):
    problems = []
    if config.getoption('showlocals', False):
        problems.append('--showlocals/-l prints every frame\'s locals')
    if config.getoption('fulltrace', False):
        problems.append('--full-trace prints the long traceback with every frame\'s arguments')
    style = config.getoption('tbstyle', 'auto')
    if style in FORBIDDEN_STYLES:
        problems.append(f'--tb={style} prints frame arguments or the full native traceback')
    if problems:
        raise pytest.UsageError(
            'golems tests refuse traceback options that can print a subprocess environment: '
            + '; '.join(problems) + '. Use --tb=short (the pytest.ini default), --tb=line or --tb=no.')
