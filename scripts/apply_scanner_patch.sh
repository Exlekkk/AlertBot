#!/usr/bin/env bash
# Run in a separate pinned checkout. Never use the live Git index for rollback.
set -euo pipefail
umask 077
die() { echo "STOP: $*" >&2; exit 1; }
mode=${1:---check}
[[ $mode == --check || $mode == --apply ]] || die "expected --check or --apply"
cd "$(dirname "$0")/.."
src=$(pwd -P)
tip=$(git rev-parse HEAD)
base=6ee00dc67afc5718312b64d95291fb91ad560c14
prev=29f8c7af34463783f8fb283d9f07b6f159ca169e
unit=amst-scanner.service
live=$(systemctl show -p WorkingDirectory --value "$unit")
[[ $live == /opt/amst-alert && $src != "$live" && ! -L $live/engine ]] || die "unexpected scanner directory"
py=$live/venv/bin/python
runtime=$live/state/runtime_state.json
[[ -x $py && -f $runtime && ! -L $live/state ]] || die "verify venv and state layout"
systemctl is-active --quiet "$unit" || die "scanner not active"
exec 9<"$live/engine"
flock -n 9 || die "another scanner update is running"
git diff --quiet HEAD -- || die "release checkout modified"
git cat-file -e "$base^{commit}" && git cat-file -e "$prev^{commit}" || die "fetch release history"
files=(engine/{framework,key_zones,market_data,scanner,trial_decision}.py)
[[ $(git diff --name-only "$base" HEAD -- engine) == "$(printf '%s\n' "${files[@]}")" ]] || die "unexpected engine diff"

# Verify the actual runtime. A copied deployment can have a stale .git/HEAD.
# A different or mixed set of files must be reviewed, never silently replaced.
match_tree() {
    local rev=$1 path
    for path in "${files[@]}"; do
        [[ -f $live/$path && ! -L $live/$path ]] || return 1
        [[ $(git hash-object --no-filters "$live/$path") == "$(git rev-parse "$rev:$path")" ]] || return 1
    done
}
for path in engine/*.py services/*.py config.py scripts/run_scanner.py; do
    case " ${files[*]} " in *" $path "*) continue ;; esac
    cmp -s "$src/$path" "$live/$path" || die "different runtime dependency: $path"
done
if match_tree "$tip"; then echo "Already installed: $tip"; exit 0
elif match_tree "$base"; then installed=$base
elif match_tree "$prev"; then installed=$prev
else
    for path in "${files[@]}"; do
        echo "$path  $(git hash-object --no-filters "$live/$path")"
    done
    die "unrecognized source files, no changes made"
fi
echo "Runtime matches $installed -> $tip"
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
env -i PATH="$PATH" HOME="$scratch" AMST_ENV_FILE=/dev/null \
    AMST_RUNTIME_STATE_FILE="$scratch/runtime.json" AMST_SIGNAL_STATE_FILE="$scratch/signal.json" \
    TREND_SNAPSHOT_STATE_FILE="$scratch/trend.json" WEBHOOK_STATE_FILE="$scratch/webhook.json" \
    WEBHOOK_LOG_FILE="$scratch/test.log" TELEGRAM_OPS_POLL_ENABLED=0 \
    "$py" -B -m unittest discover -s tests -q
[[ $mode == --apply ]] || { echo "Checks passed. No changes made."; exit 0; }
match_tree "$installed" || die "source changed during tests"
backup=$(mktemp -d /var/backups/amst-scanner.XXXXXXXX)
echo "Backup: $backup"
mkdir "$backup/engine"
printf '%s\n' "$installed" "$tip" > "$backup/versions"
for path in "${files[@]}"; do cp -p "$live/$path" "$backup/$path"; done
restore_on_failure() {
    local status=$?
    trap - EXIT INT TERM HUP
    rm -rf -- "$scratch"
    if (( status != 0 )); then
        echo "Update failed. Restoring scanner files from $backup" >&2
        systemctl stop "$unit" || exit 1
        for path in "${files[@]}"; do cp -p "$backup/$path" "$live/$path" || exit 1; done
        systemctl start "$unit" || exit 1
        systemctl is-active "$unit" || exit 1
        echo "Previous code restored. State was not rewound." >&2
    fi
    exit "$status"
}
trap restore_on_failure EXIT
trap 'exit 1' INT TERM HUP
systemctl stop "$unit"
cp -a "$live/state" "$backup/"
for path in "${files[@]}"; do cp "$src/$path" "$live/$path"; done
match_tree "$tip" || die "file verification failed"
start=$(date +%s)
systemctl start "$unit"
# Process start alone is insufficient. Wait for a fresh successful formal scan.
for ((i=0; i<60; i++)); do
    sleep 2
    if systemctl is-active --quiet "$unit" && "$py" -I - "$runtime" "$start" <<'PY'
import json, sys
from pathlib import Path
s = json.loads(Path(sys.argv[1]).read_text())
d = (s.get("last_summary") or {}).get("decision") or {}
ok = s.get("last_scan_ok") and s.get("last_scan_at", 0) >= int(sys.argv[2])
sys.exit(0 if ok and d.get("formal_close_time") else 1)
PY
    then
        echo "OK: $tip (scanner active, fresh scan)"
        exit 0
    fi
done
die "no new successful scan in 120s"
