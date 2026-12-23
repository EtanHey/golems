"""human-confirm through the Codex adapter (scripts/hooks/codex-policy-hook.py),
with Codex 0.160's PreToolUse payload shape: the token binds the payload's
session_id (Codex: the root thread id), cwd and command, exactly as on Claude."""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
import test_gate
from test_gate import ROOT

ADAPTER = ROOT.parents[2] / 'scripts/hooks/codex-policy-hook.py'
LAUNCHER = ROOT.parents[2] / 'scripts/hooks/fail-open.py'
MERGE_GATE = ROOT.parents[2] / 'hooks/merge-gate.py'
SESSION = '019a0000-0000-7000-8000-00000000c0de'  # a Codex root thread id


class CodexAdapter(unittest.TestCase):
    setUp_gate = test_gate.Gate.setUp
    tearDown = test_gate.Gate.tearDown
    token = test_gate.Gate.token
    commit_pins = test_gate.Gate.commit_pins
    unlock = test_gate.Gate.unlock

    def setUp(self):
        self.setUp_gate()
        hooks = self.home / 'live/scripts/hooks'
        hooks.mkdir(parents=True)
        for source in (ADAPTER, LAUNCHER):
            shutil.copy2(source, hooks / source.name)
        # The adapter also runs merge-gate for Bash; a real install ships it at hooks/.
        (self.home / 'live/hooks').mkdir()
        shutil.copy2(MERGE_GATE, self.home / 'live/hooks' / MERGE_GATE.name)
        self.adapter = hooks / ADAPTER.name

    def decide(self, tool='Bash', command=None):
        payload = dict(session_id=SESSION, turn_id='turn-1', cwd=str(self.repo), hook_event_name='PreToolUse',
                       model='fixture', permission_mode='default', tool_name=tool, tool_use_id='call-1',
                       transcript_path=None, tool_input=dict(command=command or self.command))
        env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin'}
        run = subprocess.run([sys.executable, '-I', '-B', str(self.adapter), 'human-confirm'], input=json.dumps(payload),
                             text=True, capture_output=True, env=env, timeout=30)
        self.assertEqual((run.returncode, run.stderr), (0, ''))
        return json.loads(run.stdout).get('hookSpecificOutput', {})

    def run_codex(self, tool='Bash', command=None):
        payload = dict(session_id=SESSION, turn_id='turn-1', cwd=str(self.repo), hook_event_name='PreToolUse',
                       model='fixture', permission_mode='default', tool_name=tool, tool_use_id='call-1',
                       transcript_path=None, tool_input=dict(command=command or self.command))
        env = dict(os.environ, HOME=str(self.home))
        run = subprocess.run(['python3', '-I', '-B', str(self.adapter), 'human-confirm'], input=json.dumps(payload),
                             text=True, capture_output=True, env=env, timeout=30)
        self.assertEqual((run.returncode, run.stderr), (0, ''))
        decision = json.loads(run.stdout).get('hookSpecificOutput', {}).get('permissionDecision')
        return decision or 'allow'

    def test_lease_push_denies_without_a_token_and_allows_with_one_bound_to_the_codex_session(self):
        self.assertEqual(self.run_codex(), 'deny')
        path = self.token(session_id=SESSION)
        self.assertEqual(self.run_codex(), 'allow')
        self.assertFalse(path.exists())  # one use
        self.assertEqual(self.run_codex(), 'deny')

    def test_a_token_for_another_session_or_a_plain_push_decides_as_on_claude(self):
        self.token(session_id='worker')
        self.assertEqual(self.run_codex(), 'deny')
        self.assertEqual(self.run_codex(command='git push origin topic'), 'allow')

    def test_dynamic_push_environment_names_the_literal_value_requirement(self):
        out = self.decide(command='PATH=/opt/homebrew/bin:$PATH git push -u origin topic')
        self.assertEqual(out.get('permissionDecision'), 'deny')
        self.assertEqual(out.get('permissionDecisionReason'),
                         "Blocked: an ordinary push's PATH or other Git environment value must be literal. "
                         "Example: PATH=/opt/homebrew/bin:/usr/bin:/bin git push ... "
                         "Force, lease, mirror, and delete pushes take no PATH or Git environment prefix. "
                         "Drop the prefix for those pushes.")

    def test_expanded_git_prefix_requires_literal_value_on_both_adapters(self):
        for name in ('PATH', 'GIT_EXEC_PATH', 'XDG_CONFIG_HOME'):
            for value in ('$(printf /usr/bin)', '`printf /usr/bin`', '"$HOME/bin"'):
                self.assert_git_prefix_refused_on_both_adapters(f'{name}={value} git push -u origin topic')

    def test_wrapped_env_git_prefix_requires_literal_value_on_both_adapters(self):
        for wrapper in ('timeout 60', 'gtimeout 60', 'timeout -k 5 60', 'builtin', 'xcrun'):
            for name in ('PATH', 'GIT_EXEC_PATH', 'GIT_SSH_COMMAND'):
                for value in ('$(printf /usr/bin)', '`printf /usr/bin`'):
                    self.assert_git_prefix_refused_on_both_adapters(
                        f'{wrapper} env {name}={value} git push -u origin topic')

    def assert_git_prefix_refused_on_both_adapters(self, command):
        reason = "Blocked: an ordinary push's PATH or other Git environment value must be literal."
        with self.subTest(command=command, adapter='Codex'):
            result = self.decide(command=command)
            self.assertEqual(result.get('permissionDecision'), 'deny', result)
            self.assertTrue(result['permissionDecisionReason'].startswith(reason), result)
        with self.subTest(command=command, adapter='Claude'):
            status, result = test_gate.Gate.run_hook(self, command)
            self.assertEqual(status, 2, result)
            self.assertTrue(result['hookSpecificOutput']['permissionDecisionReason'].startswith(reason), result)

    def test_literal_path_push_controls_on_both_adapters(self):
        prefix = 'PATH=/opt/homebrew/bin:/usr/bin:/bin'
        for command, expected in (
                (f'{prefix} git push -u origin topic', 'allow'),
                (f'{prefix} git -C {self.repo} push -u origin topic', 'allow'),
                (f'timeout 60 env {prefix} git push -u origin topic', 'allow'),
                (f'{prefix} git push --force origin topic', 'deny')):
            with self.subTest(command=command):
                self.assertEqual(self.run_codex(command=command), expected)
                self.assertEqual(test_gate.Gate.run_hook(self, command)[0], 0 if expected == 'allow' else 2)

    def test_apply_patch_is_projected_never_parsed_as_shell(self):
        policy = self.home / '.config/golems/human-confirm/forged.json'
        config = self.repo / '.git/config'
        patch = lambda body: '*** Begin Patch\n' + body + '*** End Patch'
        cases = [
            ('add into the policy store', patch(f'*** Add File: {policy}\n+{{}}\n'), 'deny'),
            ('delete in the policy store', patch(f'*** Delete File: {policy}\n'), 'deny'),
            ('destructive push route into git config',
             patch(f'*** Update File: {config}\n@@\n+[remote "origin"]\n+\tpush = +refs/heads/*:refs/heads/*\n'), 'deny'),
            ('ordinary file', patch(f'*** Add File: {self.repo}/notes.txt\n+hello\n'), 'allow'),
            ('benign git config edit', patch(f'*** Update File: {config}\n@@\n+[user]\n+\tname = fixture\n'), 'allow'),
        ]
        for label, body, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.run_codex(tool='apply_patch', command=body), expected)


    def test_a_git_config_patch_that_does_not_apply_exactly_is_denied(self):
        config = self.repo / '.git/config'
        body = f'*** Begin Patch\n*** Update File: {config}\n@@\n [section-not-in-this-file]\n+\tkey = value\n*** End Patch'
        out = self.decide(tool='apply_patch', command=body)
        self.assertEqual(out.get('permissionDecision'), 'deny')
        self.assertIn('must apply exactly', out.get('permissionDecisionReason', ''))

    def test_a_config_update_is_judged_on_its_real_post_patch_content(self):
        # Context and removed lines change the result; the projection must carry the exact file.
        config = self.repo / '.git/config'
        config.write_text(config.read_text() + '[user]\n\tname = before\n\temail = fixture@localhost\n')
        spec = importlib.util.spec_from_file_location('codex_adapter_under_test', self.adapter)
        adapter = importlib.util.module_from_spec(spec); spec.loader.exec_module(adapter)
        body = f'*** Begin Patch\n*** Update File: {config}\n@@ [user]\n-\tname = before\n+\tname = after\n \temail = fixture@localhost\n*** End Patch'
        payload = dict(tool_name='apply_patch', cwd=str(self.repo), session_id=SESSION, tool_input=dict(command=body))
        [item] = adapter.confirm_inputs(payload)
        expected = config.read_text().replace('\tname = before\n', '\tname = after\n')
        self.assertEqual((item['tool_name'], item['tool_input']['content']), ('Write', expected))
        self.assertEqual(self.run_codex(tool='apply_patch', command=body), 'allow')

    # Lead tokens resolve gh from fixed trusted paths. Only the fixture COPY of the gate is pointed
    # at a fixture gh (production keeps no seam); the real /usr/bin/git reads the fixture repo.
    def lead_fixture(self, head=None):
        tokens = self.home / 'live/skills/golem-powers/human-confirm-gate/hooks/tokens.py'
        fake = self.home / 'bin/gh'
        fake.parent.mkdir(exist_ok=True)
        pr = dict(number=7, state='OPEN', mergedAt=None, headRefName='topic', isCrossRepository=False, headRefOid=head or self.sha)
        fake.write_text('#!/bin/sh\ncase "$1 $2" in\n'
                        f"  'repo view') printf '%s' '{json.dumps(dict(defaultBranchRef=dict(name='main')))}' ;;\n"
                        f"  'pr view') printf '%s' '{json.dumps(pr)}' ;;\n  *) exit 1 ;;\nesac\n")
        fake.chmod(0o755)
        if getattr(self, 'lead_ready', False):
            return  # only the fake PR response changes between calls
        self.lead_ready = True
        source = tokens.read_text()
        rewritten = re.sub(r"GH_CANDIDATES = tuple\([^\n]*\n[^\n]*\n", f"GH_CANDIDATES = ({str(fake)!r},)\n", source, count=1)
        self.assertNotEqual(rewritten, source)
        tokens.write_text(rewritten)
        for args in (['symbolic-ref', 'HEAD', 'refs/heads/topic'], ['remote', 'add', 'origin', 'https://github.com/fixture/repo.git']):
            subprocess.run(['git', '-C', str(self.repo), *args], check=True)

    def test_a_lead_token_bound_to_the_codex_session_allows_once(self):
        self.lead_fixture()
        path = self.token('lead', session_id=SESSION)
        self.assertEqual(self.run_codex(), 'allow')
        self.assertFalse(path.exists())
        self.assertEqual(self.run_codex(), 'deny')  # replay

    def test_a_lead_token_for_another_session_or_another_pr_head_denies(self):
        self.lead_fixture()
        self.token('lead', session_id='other-session')
        self.assertEqual(self.run_codex(), 'deny')
        self.lead_fixture(head='b' * 40)
        path = self.token('lead', session_id=SESSION)
        self.assertEqual(self.run_codex(), 'deny')
        self.assertTrue(path.exists())  # an out-of-scope lease never burns the token


    def adapter_module(self):
        spec = importlib.util.spec_from_file_location('codex_adapter_under_test', self.adapter)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        return module

    def test_sections_on_the_same_file_replay_in_order_and_are_judged_once_on_the_final_result(self):
        config = self.repo / '.git/config'
        config.write_text(config.read_text() + '[user]\n\tname = one\n')
        body = (f'*** Begin Patch\n*** Update File: {config}\n@@ [user]\n-\tname = one\n+\tname = two\n'
                f'*** Update File: {config}\n@@ [user]\n-\tname = two\n+\tname = three\n*** End Patch')
        payload = dict(tool_name='apply_patch', cwd=str(self.repo), session_id=SESSION, tool_input=dict(command=body))
        [item] = self.adapter_module().confirm_inputs(payload)  # the second section sees the first's result
        self.assertEqual(item['tool_input']['content'], config.read_text().replace('name = one', 'name = three'))
        self.assertEqual(self.run_codex(tool='apply_patch', command=body), 'allow')

    def test_path_aliases_of_one_file_are_one_key(self):
        config = self.repo / '.git/config'
        aliases = [str(config), './.git/config', '.git/../.git/config', f'{self.repo}/./.git//config']
        body = '*** Begin Patch\n' + ''.join(f'*** Update File: {a}\n@@\n+# note {i}\n' for i, a in enumerate(aliases)) + '*** End Patch'
        payload = dict(tool_name='apply_patch', cwd=str(self.repo), session_id=SESSION, tool_input=dict(command=body))
        items = self.adapter_module().confirm_inputs(payload)
        self.assertEqual([i['tool_input']['file_path'] for i in items], [os.path.realpath(config)])
        self.assertTrue(items[0]['tool_input']['content'].endswith('# note 0\n# note 1\n# note 2\n# note 3\n'))


    # #698 R1 FP-1: Codex matches hunks in four passes (exact, trim_end, trim, unicode punctuation).
    # Ordinary edits that only match loosely are applied by Codex, so the gate must never deny them.
    ORDINARY_SRC = 'def greet(name):    \n    msg = "hello"\n    return msg + name\n\n\ndef bye():\n    return "bye"\n'
    ORDINARY_CLEAN = 'import os\n\n\ndef greet(name):\n    msg = "hello"\n    return msg + name\n\n\ndef bye():\n    return "bye"\n'
    ORDINARY = [
        (ORDINARY_CLEAN, '*** Update File: app.py\n@@ def greet(name):\n     msg = "hello"\n-    return msg + name\n+    return f"{msg} {name}"\n'),
        (ORDINARY_CLEAN, '*** Update File: app.py\n@@\n-import os\n+import os\n+import sys\n@@ def bye():\n-    return "bye"\n+    return "goodbye"\n'),
        (ORDINARY_CLEAN, '*** Update File: app.py\n@@\n+\n+\n+def extra():\n+    return 1\n'),
        (ORDINARY_CLEAN, '*** Add File: new.py\n+x = 1\n*** Update File: app.py\n@@ def bye():\n-    return "bye"\n+    return "ciao"\n'),
        (ORDINARY_CLEAN, '*** Update File: app.py\n*** Move to: app2.py\n@@ def bye():\n-    return "bye"\n+    return "ciao"\n'),
        (ORDINARY_CLEAN, '*** Delete File: app.py\n'),
        (ORDINARY_CLEAN, '*** Update File: app.py\n@@\n     msg = "hello" \n-    return msg + name\n+    return name\n'),
        (ORDINARY_SRC, '*** Update File: app.py\n@@ def greet(name):    \n     msg = "hello"\n-    return msg + name\n+    return f"{msg} {name}"\n'),
        (ORDINARY_SRC, '*** Update File: app.py\n@@ def greet(name):\n     msg = "hello"\n-    return msg + name\n+    return f"{msg} {name}"\n'),
        (ORDINARY_SRC, '*** Update File: app.py\n@@\n def greet(name):\n     msg = "hello"\n-    return msg + name\n+    return f"{msg} {name}"\n'),
        (ORDINARY_SRC, '*** Update File: app.py\n@@\n def bye():\n-  return "bye"\n+    return "goodbye"\n'),
        ('# Don\u2019t touch \u2014 legacy\nX = 1\n', "*** Update File: app.py\n@@\n # Don't touch - legacy\n-X = 1\n+X = 2\n"),
        (ORDINARY_SRC.replace('\n', '\r\n'), '*** Update File: app.py\n@@\n     msg = "hello"\n-    return msg + name\n+    return f"{msg} {name}"\n'),
    ]

    def test_ordinary_edits_codex_applies_loosely_are_never_denied(self):
        for index, (source, body) in enumerate(self.ORDINARY):
            with self.subTest(case=index):
                (self.repo / 'app.py').write_bytes(source.encode())
                self.assertEqual(self.run_codex(tool='apply_patch', command='*** Begin Patch\n' + body + '*** End Patch'), 'allow')

    def test_a_loose_match_config_edit_is_judged_on_its_replayed_content(self):
        config = self.repo / '.git/config'
        config.write_text(config.read_text() + '[remote "origin"]   \n\turl = https://github.com/fixture/repo.git\n')
        patch = lambda added: (f'*** Begin Patch\n*** Update File: {config}\n@@\n [remote "origin"]\n'
                               f' \turl = https://github.com/fixture/repo.git\n+{added}\n*** End Patch')  # the header matches only loosely
        self.assertEqual(self.run_codex(tool='apply_patch', command=patch('\tprune = true')), 'allow')
        self.assertEqual(self.run_codex(tool='apply_patch', command=patch('\tmirror = true')), 'deny')

    def test_content_no_pass_can_compute_never_reaches_git_config(self):
        (self.repo / 'notes.cfg').write_text('[core]\n\tbare = false\n')
        body = (f'*** Begin Patch\n*** Update File: notes.cfg\n*** Move to: .git/config\n@@\n'
                f' [section-that-is-not-there]\n+\tx = 1\n*** End Patch')
        self.assertEqual(self.run_codex(tool='apply_patch', command=body), 'deny')
        ordinary = '*** Begin Patch\n*** Update File: notes.cfg\n@@\n [section-that-is-not-there]\n+\tx = 1\n*** End Patch'
        self.assertEqual(self.run_codex(tool='apply_patch', command=ordinary), 'allow')  # unknown, but reaches no guarded path


if __name__ == '__main__':
    unittest.main()
