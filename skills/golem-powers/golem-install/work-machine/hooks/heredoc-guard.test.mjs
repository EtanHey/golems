import { test } from 'node:test';
import { check, samples, shell } from './check-hook.mjs';

const hook = 'heredoc-guard';
samples(hook);

test('test_dangerous_body and test_hook_denial', () => {
  for (const command of [
    "cat > f <<EOF\n`npx x`\nEOF",
    "cat <<-EOF\n\t$(id)\n\tEOF",
    "cat <<'A' <<B\n`literal`\nA\n$(id)\nB",
    "cat <<EOF | cat && true\n$(id)\nEOF",
    "true && cat <<EOF\n`id`\nEOF",
    "cat <<EOF\n'$(id)'\nEOF",
    "cat <<EOF\n$((1+$(id)))\nEOF",
    "cat <<EOF\n$((cmd) )\nEOF",
    "cat <<EOF\n$((echo hi); (id))\nEOF",
    "cat <<EOF\n$((id); echo)\nEOF",
    "cat <<EOF\n\\\\$(id)\nEOF",
    "cat <<EOF\nprefix\\\nEOF\n$(id)\nEOF",
    "cat <<EOF\n$(id)\nEOF\ncat <<'X'\nsafe\nX",
    "echo \\ #word; cat <<EOF\n$(id)\nEOF",
    "echo \"$(cat <<EOF\n$(id)\nEOF\n)\"",
    "echo $(cat <<EOF\n`id`\nEOF\n)",
    "cat <\\\n<EOF\n$(id)\nEOF",
    "echo \"$\\\n(cat <<EOF\n$(id)\nEOF\n)\"",
    "apply_patch <<EOF\n*** Begin Patch\n*** Add File: f\n+`id`\n*** End Patch\nEOF"
]) {
    check(hook, shell(command), 'deny');
  }
});

test('test_safe_outer_command and test_hook_allow', () => {
  for (const command of [
    "cat <<'EOF'\n`npx x`\nEOF",
    "cat <<\"EOF\"\n$(id)\nEOF",
    "cat <<\\EOF\n$(id)\nEOF",
    "cat <<E\"OF\"\n$(id)\nEOF",
    "cat <<E''OF\n`id`\nEOF",
    "cat <<EOF\n$HOME ${HOME} $((1+2))\nEOF",
    "cat <<EOF\n$((1+2))\nEOF",
    "cat <<EOF\n$(((1+2)*3))\nEOF",
    "cat <<EOF\n\\$(x) \\`x\\`\nEOF",
    "cat <<< '$(id)'",
    "printf '%s' '<<EOF'",
    "printf \"%s\" \"<<EOF\"",
    "# cat <<EOF\ntrue",
    "printf x # <<EOF\ntrue",
    "cat <<'A' <<B\n$(id)\nA\n$HOME\nB",
    "python3 - <<'EOF'\nprint('`literal` $(literal)')\nEOF",
    "bash -c 'cat <<EOF\n$(id)\nEOF'",
    "cat <<EOF\n\\\\\\$(id)\nEOF",
    "cat <<-EOF\n\t$HOME\n\tEOF",
    "cat <<EOF\nsafe\nEOF",
    "cat <<EOF\nsafe\nEO\\\nF",
    "cat <<EOF\n\\\nEOF\n$(id)\nEOF",
    "cat <<''\n$(id)\n\n",
    "echo $((1 << 2))",
    "(( x = 1 << 2 ))",
    "cat <<EO\\\nF\n$HOME\nEOF",
    "printf '%s' 'multiline\n<<EOF\n$(id)\nEOF'",
    "echo $'it\\'s <<EOF'",
    "echo \\$'it\\' ; cat <<'EOF'\n$(id)\nEOF",
    "apply_patch <<'EOF'\nnot a patch; $(literal)\nEOF",
    "v=$(cmd)\ncat <<EOF\n$v\nEOF",
    "echo 'open",
    "echo it's"
]) {
    check(hook, shell(command), 'allow');
  }
});

test('test_parser_errors_are_explicit and test_hook_fails_closed', () => {
  for (const command of [
    "cat <<",
    "cat <<EOF\nsafe",
    "cat <<'EOF\nsafe\nEOF"
]) {
    check(hook, shell(command), 'deny');
  }
});

test('test_native_patch_content_is_never_shell and test_non_bash_allows_before_validating_input', () => {
  check(hook, shell('cat <<EOF\n$(id)\nEOF', undefined, 'apply_patch'), 'allow');
  check(hook, { tool_name: 'Write', tool_input: null }, 'allow');
  check(hook, shell('Write-Output @"\r\ntext <<EOF\r\n"@', undefined, 'PowerShell'), 'allow');
});

test('malformed payloads and Windows line endings', () => {
  for (const value of ['{', [], {}, { tool_name: 'Bash' }, shell(42)]) check(hook, value, 'deny');
  check(hook, shell('cat <<EOF\r\n$(Get-Date)\r\nEOF'), 'deny');
  check(hook, shell("cat <<'EOF'\r\n$(Get-Date)\r\nEOF"), 'allow');
});
