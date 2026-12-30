# True when a `-c` key would loosen the scan seat's sandbox or approvals, or
# turn its computer use back on.
_golem_codex_config_key_is_scan_sandbox() {
  local key="${1%%=*}"
  key=${key//[[:space:]\"\']/}
  [[ "$key" == sandbox_mode* || "$key" == sandbox_workspace_write* || "$key" == approval_policy* \
     || "$key" == permissions || "$key" == permissions.* || "$key" == default_permissions* \
     || "$key" == plugins || "$key" == plugins.* || "$key" == mcp_servers \
     || "$key" == mcp_servers.node_repl || "$key" == mcp_servers.node_repl.* \
     || "$key" == mcp_servers.computer-use || "$key" == mcp_servers.computer-use.* ]]
}

# A scan seat does not test, so unlike every other launch it turns computer use
# off: the app-driving plugins plus the node_repl/computer-use servers hosting
# their runtime (full tables: a bare enabled=false aborts codex where the server
# is undeclared). Bare dotted keys: codex keeps quotes inside a key segment.
_golem_codex_scan_computer_use_overrides() {
  local name
  for name in computer-use unified-computer-use browser computer-history chrome record-and-replay messages codex-app-tools; do
    print -r -- "-c"
    print -r -- "plugins.${name}@openai-bundled.enabled=false"
  done
  for name in node_repl computer-use; do
    print -r -- "-c"
    print -r -- "mcp_servers.${name}={command=\"/usr/bin/false\",enabled=false}"
  done
}

# Prints the first caller argument that would take a --scan launch off the
# managed workspace-write sandbox Deep Scan requires. Sweep of codex-cli
# 0.160.1 (`--help` for codex, exec and resume, plus hidden aliases probed on
# the real binary): `--yolo` is an alias of the bypass flag; `-s`/`--sandbox`
# and `-a`/`--ask-for-approval` take `X`, `=X` and attached `X` spellings;
# --approve-for-me reroutes approvals; --add-dir and -C/--cd widen or move the
# writable set (`-C /` makes `/` the workspace-write root); a
# caller profile (-p/--profile) can widen sandbox_workspace_write. Restating
# the seat's own `workspace-write` / `never` is allowed.
_golem_codex_scan_conflict() {
  local -a args=("$@")
  local -i i=1
  local arg value
  while (( i <= ${#args[@]} )); do
    arg="${args[$i]}"
    value=""
    case "$arg" in
      --dangerously-bypass-approvals-and-sandbox|--yolo|--full-auto|--approve-for-me \
      |--add-dir|--add-dir=*|-C|-C?*|--cd|--cd=*|-p|-p?*|--profile|--profile=*)
        print -r -- "$arg"; return 0 ;;
      -s|--sandbox) value="${args[$(( i + 1 ))]:-}"; (( i += 1 ))
        [[ "$value" == workspace-write ]] || { print -r -- "$arg ${value}"; return 0; } ;;
      --sandbox=*|-s?*) value="${arg#--sandbox=}"; [[ "$arg" == -s?* ]] && { value="${arg#-s}"; value="${value#=}"; }
        [[ "$value" == workspace-write ]] || { print -r -- "$arg"; return 0; } ;;
      -a|--ask-for-approval) value="${args[$(( i + 1 ))]:-}"; (( i += 1 ))
        [[ "$value" == never ]] || { print -r -- "$arg ${value}"; return 0; } ;;
      --ask-for-approval=*|-a?*) value="${arg#--ask-for-approval=}"; [[ "$arg" == -a?* ]] && { value="${arg#-a}"; value="${value#=}"; }
        [[ "$value" == never ]] || { print -r -- "$arg"; return 0; } ;;
    esac
    (( i += 1 ))
  done
  _golem_codex_args_config_match _golem_codex_config_key_is_scan_sandbox "$@"
}
