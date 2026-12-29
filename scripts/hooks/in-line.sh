# Source this file. Heavy work that runs outside heavy-run takes a slot of the same line with it (docs/heavy-run.md).
# It uses the heavy-suite.py beside it: an older installed one does not know --in-line.
heavy_suite="$(cd "${BASH_SOURCE[0]%/*}" && pwd)/heavy-suite.py"

# Exit 0 when no slot is needed here: this machine has no line, no python3, or we run in a slot already.
no_slot_needed() { ! command -v python3 >/dev/null || python3 -B "$heavy_suite" --in-line; }

# take_line <lane> <script> [args...]: return when no slot is needed, else start the script again inside one.
take_line() {
  local lane=$1
  shift
  if no_slot_needed; then return 0; fi
  exec python3 -B "$heavy_suite" --in-line --lane "$lane" --timeout-seconds 7200 -- bash "$@"
}
