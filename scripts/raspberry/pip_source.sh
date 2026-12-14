#!/usr/bin/env bash
# Sourced by install.sh. Keep the CSBS package source across versioned releases.
csbs_configure_pip() {
  local config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/csbs"
  local index="${PIP_INDEX_URL:-}"
  local explicit_index="$index"
  if [[ -z "$index" && -f "$config_dir/pip-index-url" ]]; then
    IFS= read -r index < "$config_dir/pip-index-url" || true
  fi
  index="${index:-https://pypi.org/simple}"
  # No credentials, quotes or shell syntax; this is also passed over SSH.
  if [[ ! "$index" =~ ^https://[a-zA-Z0-9][a-zA-Z0-9.-]*(:[0-9]+)?(/[a-zA-Z0-9._/-]*)?$ ]]; then
    echo 'Invalid package index: use an HTTPS URL without credentials or query parameters.' >&2
    return 1
  fi
  if [[ -n "$explicit_index" ]]; then
    mkdir -p "$config_dir"
    printf '%s\n' "$index" > "$config_dir/pip-index-url"
  fi
  export PIP_INDEX_URL="$index"
  export PIP_DEFAULT_TIMEOUT="${PIP_DEFAULT_TIMEOUT:-120}"
  echo "Python package index: $index"
}
