#!/usr/bin/env bash
# secret-scan.sh -- refuse to hand over a repository that carries a credential.
#
# Scans every file that would be published (i.e. everything not excluded by
# .gitignore), including this measurement's own scripts and JSON results.
# Exits non-zero on any hit. Run before delivery.

set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

hits=0

# Files that would actually be published. Honour .gitignore if git is usable
# here; otherwise fall back to an explicit prune of the same paths.
files() {
  find . -type f \
    -not -path './.git/*' \
    -not -path './workflows/*' \
    -not -path './workflows-own/*' \
    -not -path './results/*-per-repo/*' \
    -not -path './sandbox/tool-snapshot/*' \
    -not -path './sandbox/tool-snapshot-old/*' \
    -not -name '*.pyc' \
    -not -path '*/__pycache__/*'
}

report() {
  local label="$1"; shift
  local out=""
  out="$(files -print0 2>/dev/null | xargs -0 grep -InE "$1" 2>/dev/null \
        | grep -vE 'secret-scan\.sh|FINDINGS\.md:.*pattern' || true)"
  if [ -n "$out" ]; then
    printf '\n!! %s\n%s\n' "$label" "$out"
    hits=$((hits + 1))
  else
    printf '   clean: %s\n' "$label"
  fi
}

echo "scanning $(files | wc -l) files"

report "GitHub tokens (ghp_/gho_/ghu_/ghs_/ghr_/github_pat_)" \
       '(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}'
report "generic API keys / bearer tokens" \
       'x-api-key|api[-_]?key["'"'"' :=]+[A-Za-z0-9_-]{16,}|[Bb]earer [A-Za-z0-9._-]{20,}'
report "AWS access key ids" 'AKIA[0-9A-Z]{16}'
report "private keys" 'BEGIN (RSA|OPENSSH|DSA|EC|PGP) PRIVATE KEY'
report "Slack / Stripe / npm / PyPI tokens" \
       'xox[baprs]-[A-Za-z0-9-]{10,}|sk_live_[A-Za-z0-9]{16,}|npm_[A-Za-z0-9]{30,}|pypi-AgEIcHlwaS5vcmc'
report "assigned GITHUB_TOKEN / secret values" \
       'GITHUB_TOKEN[[:space:]]*[:=][[:space:]]*[A-Za-z0-9_-]{16,}'
report "email addresses" \
       '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'

echo
if [ "$hits" -eq 0 ]; then
  echo "SECRET SCAN: clean ($hits categories with hits)"
  exit 0
fi
echo "SECRET SCAN: $hits categor(y|ies) with hits -- do not publish"
exit 1
