import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runbook_lint import lint_runbook


def privileged(doc):
    return [v["line"] for v in lint_runbook(doc) if v["rule"] == "privileged-in-standard-phase"]


def test_intro_commands_keep_their_line_numbers():
    intro = "# Standard user\n```sh\nsudo true\n```\n"
    assert privileged(intro) == [3]
    assert privileged(intro + "## Admin\nsudo true\n## Standard\nsudo true") == [3, 8]
    assert privileged("# Admin\nsudo true\n## Standard\nnpm --version") == []
    assert privileged("sudo true") == [1]


def test_prefix_must_precede_install():
    setup = 'npm config set prefix "$HOME/.local"\n'
    install = "npm install -g tool\n"
    assert privileged("## Standard\n" + install + setup + install) == [2]
    assert privileged("## Standard\n" + setup + install) == []
    assert privileged("## Standard\nexport NPM_CONFIG_PREFIX=~/.local\n" + install) == []
    assert privileged("## Standard\n" + install.strip() + " && " + setup) == [2]
    assert privileged("## Standard\n```\nNPM_CONFIG_PREFIX=~/.local " + install + install + "```") == [4]
    for command in ["mkdir -p ~/.npm-global && npm config set prefix ~/.npm-global",
                    "echo 'export NPM_CONFIG_PREFIX=$HOME/.npm-global' >> ~/.zprofile"]:
        start = "## Standard user\n```sh\n"
        assert privileged("## Standard user\n" + command + "\n" + install) == []
        assert privileged(start + command + "\n" + install + "```") == []
        assert privileged(start + command + " && " + install + "```") == []
        assert privileged(start + install.strip() + " && " + command + "\n" + install + "```") == [3]
        assert privileged(start + "# " + command + "\n" + install + "```") == [4]


def test_prefix_follows_the_same_account_across_sections():
    doc = ("## Standard user: setup\nnpm config set prefix ~/.local\n"
           "## Admin\nnpm --version\n## Tools\nnpm install -g other\n"
           "## worker (Standard user): tools\nnpm install -g other\n"
           "## Standard user: tools\nnpm install -g tool\n")
    assert privileged(doc) == [6, 8]
    assert privileged("## Phase A - worker (Standard user): setup\nnpm config set prefix ~/.local\n"
                      "## Phase B - worker (Standard user): tools\nnpm install -g tool") == []
    assert privileged("## Setup\nnpm config set prefix ~/.local\n## Tools\nnpm install -g tool") == [4]


def test_prefix_belongs_to_the_installing_account():
    setup = 'npm config set prefix "$HOME/.local"\n'
    assert privileged("## Admin\n" + setup + "## Standard\nnpm install -g tool") == [4]
    assert privileged("## Standard\n" + setup + "### Tools\nnpm install -g tool") == []


def test_shell_comments_do_not_end_preflight():
    doc = "## Prerequisites\n```sh\n# Check tools\ngit --version\n```\n## Install\nnode --version"
    assert lint_runbook(doc) == []
    issues = lint_runbook(doc + "\n```sh\nnode --version\n```")
    assert [v["evidence"] for v in issues] == ["node"]
