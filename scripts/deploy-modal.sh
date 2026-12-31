#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
config_file="$project_dir/modal/.env"
if [[ -f "$config_file" ]]; then
  set -a
  # The local configuration file uses shell syntax.
  source "$config_file"
  set +a
fi
exec modal deploy "$project_dir/modal/modal_app.py" "$@"
