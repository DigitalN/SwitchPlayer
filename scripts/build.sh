#!/bin/bash
# Builds and signs Switch Player.app, then prints its path. It does not install or open it.
#   scripts/build.sh           Apple Development certificate, falling back to ad hoc
#   scripts/build.sh --adhoc   local signature; this copy cannot update itself

set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-/Library/Frameworks/Python.framework/Versions/3.13/bin/python3}"

# PyInstaller only logs a package it can't find, then makes an app that can't start without it.
if ! "$PYTHON" - "Application Files/requirements.txt" >&2 <<'EOF'
import sys
from importlib.metadata import PackageNotFoundError, version

wrong = []
with open(sys.argv[1], encoding="utf-8") as f:
    pins = [line.split("#")[0].strip().split("==") for line in f if "==" in line.split("#")[0]]
for name, pinned in pins:
    try:
        installed = version(name)
    except PackageNotFoundError:
        installed = None
    if installed != pinned:
        wrong.append(f"  {name} {pinned}: " + (f"{installed} is installed" if installed else "not installed"))
if not wrong:
    try:
        import backports.zstd._zstd  # compiled: installed for another Python, it wouldn't load
    except ImportError as e:
        wrong.append(f"  backports.zstd: {e}")
if wrong:
    sys.exit("\n".join(["Python doesn't have the packages the app needs:", *wrong]))
EOF
then
    echo "Install them, then build again:" >&2
    echo "  \"$PYTHON\" -m pip install -r \"$PWD/Application Files/requirements.txt\"" >&2
    exit 1
fi

# iCloud-synced source folders add Finder metadata that codesign rejects.
WORK="${SWITCHPLAYER_BUILD_DIR:-$HOME/Library/Caches/SwitchPlayer-build}"
APP="$WORK/dist/Switch Player.app"
LOG="$WORK/build.log"

if [[ "${1:-}" == "--adhoc" ]]; then
    IDENTITY="-"
    echo "Signing locally (ad hoc); this copy won't update itself." >&2
else
    IDENTITY=$(security find-identity -v -p codesigning 2>/dev/null | awk '/"Apple Development/ {print $2; exit}')
    if [[ -z "$IDENTITY" ]]; then
        echo "No Apple Development certificate found; signing ad hoc. This copy won't update itself." >&2
        IDENTITY="-"
    fi
fi

rm -rf "$WORK"
mkdir -p "$WORK"
echo "Building Switch Player…" >&2
if ! "$PYTHON" -m PyInstaller "Application Files/SwitchPlayer.spec" --noconfirm --clean \
    --distpath "$WORK/dist" --workpath "$WORK/build" >"$LOG" 2>&1; then
    tail -20 "$LOG" >&2
    echo "Build failed; full log: $LOG" >&2
    exit 1
fi

xattr -cr "$APP"
if ! codesign --force --deep -s "$IDENTITY" "$APP" >>"$LOG" 2>&1 \
    || ! codesign --verify --deep --strict "$APP" >>"$LOG" 2>&1; then
    tail -10 "$LOG" >&2
    echo "Signing failed; full log: $LOG" >&2
    exit 1
fi
TEAM=$(codesign -d --verbose=2 "$APP" 2>&1 | sed -n 's/^TeamIdentifier=//p')
echo "Signed (team: $TEAM)." >&2
echo "$APP"
