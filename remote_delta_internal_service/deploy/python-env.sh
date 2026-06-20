#!/usr/bin/env bash

# Shared Python selection helpers for Delta deploy scripts.
#
# Local dev already prefers the active virtualenv and the repo's `.venv`.
# Deploy-time helpers such as `render.sh` and `start.sh` need the same behavior
# so they do not accidentally execute against a bare system `python3` that
# lacks PyYAML or other project dependencies.

_deploy_python_supported() {
  local python_bin="$1"
  "$python_bin" - >/dev/null 2>&1 <<'PY'
import sys

raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)
PY
}

_deploy_pick_python() {
  local root_dir="$1"
  local preferred_python="${PYTHON_BIN:-}"
  if [[ -n "$preferred_python" ]]; then
    if _deploy_python_supported "$preferred_python"; then
      printf '%s\n' "$preferred_python"
      return 0
    fi
    echo "Python 版本不受当前依赖支持: $preferred_python" >&2
    return 1
  fi

  declare -a python_candidates=()
  [[ -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/python" ]] && python_candidates+=("$VIRTUAL_ENV/bin/python")
  [[ -x "$root_dir/.venv/bin/python" ]] && python_candidates+=("$root_dir/.venv/bin/python")
  command -v python3.13 >/dev/null 2>&1 && python_candidates+=("$(command -v python3.13)")
  command -v python3.12 >/dev/null 2>&1 && python_candidates+=("$(command -v python3.12)")
  command -v python3 >/dev/null 2>&1 && python_candidates+=("$(command -v python3)")

  local candidate
  for candidate in "${python_candidates[@]}"; do
    if _deploy_python_supported "$candidate"; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done

  printf '%s\n' "python3"
}
