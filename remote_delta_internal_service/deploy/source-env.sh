#!/usr/bin/env bash
# shellcheck disable=SC1091
# Source shared site env plus deploy/.env into the current shell.
#
# This deployment often runs behind the sibling `web-design-` gateway, which
# writes the externally reachable origin into `.local/.generated/site-env.sh`.
# Loading that file here keeps Delta's runtime-config URLs aligned with the
# active gateway host, while still allowing explicitly supplied DELTAEV_* /
# REPAIR_* variables to override both generated and local defaults.

_deploy_source_env() {
  local deploy_dir="$1"
  local env_file="${deploy_dir}/.env"
  local root_dir
  local generated_site_env
  local preserved_env_file=""

  root_dir="$(cd "${deploy_dir}/.." && pwd)"
  generated_site_env="${root_dir}/../web-design-/.local/.generated/site-env.sh"

  preserved_env_file="$(mktemp)"
  # Keep explicitly supplied REPAIR_* and DELTAEV_* values authoritative. This
  # lets local smoke runs, cloud orchestrators, and ad-hoc fixes override both
  # the generated site env and deploy/.env without editing checked-in files.
  env | grep -E '^(REPAIR_|DELTAEV_)' > "$preserved_env_file" || true

  if [[ -f "$generated_site_env" ]]; then
    set -a
    # shellcheck source=/dev/null
    source "$generated_site_env"
    set +a
  fi

  if [[ -f "$env_file" ]]; then
    set -a
    # shellcheck source=/dev/null
    source "$env_file"
    set +a
  fi

  while IFS= read -r line; do
    [[ -n "$line" ]] && export "$line"
  done < "$preserved_env_file"
  rm -f "$preserved_env_file"
}
