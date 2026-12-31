#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../worker"

if [[ ! -x node_modules/.bin/cf ]]; then
  echo '依存パッケージがありません。worker ディレクトリで npm ci を実行してください。' >&2
  exit 1
fi

if [[ ! -f .dev.vars ]]; then
  echo '注意: .dev.vars がありません。変換には MODAL_ENDPOINT_URL と MODAL_API_KEY が必要です。' >&2
fi

exec ./node_modules/.bin/cf dev "$@"
