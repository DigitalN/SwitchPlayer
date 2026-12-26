"""Read-only checks of the tools nxnative Builds need, and the commands that install them.

Every missing item that a command can install carries that command: Build Setup shows it with a
Copy button, and Install in Terminal runs them all, in the order listed, in one Terminal window
(write_script). Terminal, not Switch Player, runs them because Homebrew, the .NET SDK's .pkg and
Xcode's setup use `sudo`, which asks for a password on a terminal, and Switch Player, opened from
the Dock, has none. Nothing here installs anything by itself.
"""

import fcntl
import os
import re
import shlex
import subprocess
from pathlib import Path

from nxnative import TOOL_PATHS

APPLICATIONS = Path("/Applications")
HOMEBREW = "/opt/homebrew/bin/brew"  # where its installer puts it on Apple silicon
HOMEBREW_INSTALL = '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
BREWFILE = Path(__file__).parent / "Brewfile"


def _run(argv, timeout=60):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(argv, 1, "", str(e))


def _brew():
    for path in (HOMEBREW, "/usr/local/bin/brew"):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _xcode():
    """The Xcode to select when none is: Xcode.app, else the one whose name has the highest
    version, a beta last. (By its developer folder, which the Xcodes app doesn't have.)"""
    def rank(app):
        version = [int(number) for number in re.findall(r"\d+", app.name)]
        return app.name == "Xcode.app", "beta" not in app.name.lower(), version, app.name

    found = [path.parent.parent for path in APPLICATIONS.glob("Xcode*.app/Contents/Developer")]
    return max(found, key=rank, default=None)


def check(run=_run, installing=False):
    """What a Build needs, in the order to install it: each item is ready, or missing with the
    `command` that installs it (None when no command can). While Terminal is `installing`,
    Homebrew isn't run: the check could take a lock that the install then fails on."""
    items = []

    def add(item_id, name, ready, detail, command=None):
        items.append({"id": item_id, "name": name, "ready": ready, "detail": detail,
                      "command": None if ready else command})

    mac = run(["/usr/bin/uname", "-m"])
    version = run(["/usr/bin/sw_vers", "-productVersion"])
    release = version.stdout.strip()
    try:
        mac_version = tuple(int(part) for part in release.split("."))
    except ValueError:
        mac_version = ()
    mac_ready = (mac.returncode == 0 and mac.stdout.strip() == "arm64"
                 and version.returncode == 0 and mac_version >= (26, 6))
    add("mac", "Apple silicon and macOS", mac_ready,
        release if mac_ready else "Switch Player needs an Apple silicon Mac with macOS 26.6 or later.")

    # Without a developer folder, xcodebuild and xcrun make macOS offer to install Apple's Command
    # Line Tools, in a dialog that each check would bring back. So they run only with an Xcode.
    developer = run(["/usr/bin/xcode-select", "-p"])
    selected = developer.returncode == 0 and developer.stdout.strip().endswith(".app/Contents/Developer")
    xcode_ready = selected and run(["/usr/bin/xcodebuild", "-checkFirstLaunchStatus"]).returncode == 0
    finish = "sudo xcodebuild -runFirstLaunch"
    if xcode_ready:
        detail, command = "Xcode is selected and its first launch is complete.", None
    elif selected:
        detail, command = "This finishes Xcode's first launch and agrees to its license.", finish
    elif xcode := _xcode():
        detail = f"This selects {xcode.stem}, finishes its first launch and agrees to its license."
        command = f"sudo xcode-select --switch {shlex.quote(str(xcode))} && {finish}"
    else:
        detail, command = "Install Xcode from the App Store, then click Check Again.", None
    add("xcode", "Xcode", xcode_ready, detail, command)

    metal = run(["/usr/bin/xcrun", "metal", "--version"]) if selected else None
    metal_ready = metal is not None and metal.returncode == 0
    has_xcode = xcode_ready or command is not None
    add("metal", "Metal Toolchain", metal_ready,
        metal.stdout.strip().splitlines()[0] if metal_ready else
        "Xcode's Metal compiler is missing." if has_xcode else "It needs Xcode first.",
        "xcodebuild -downloadComponent MetalToolchain" if has_xcode else None)

    brew = _brew()
    add("homebrew", "Homebrew", brew is not None,
        "Homebrew is installed." if brew else "The .NET SDK and the Build tools install with it.", HOMEBREW_INSTALL)

    # In the folders a Build's PATH has: Homebrew's `dotnet` formula and Microsoft's installer
    # (the cask) put it in different ones, and either builds.
    sdk_lines = []
    for folder in TOOL_PATHS:
        sdks = run([f"{folder}/dotnet", "--list-sdks"])
        sdk_lines = sdks.stdout.strip().splitlines() if sdks.returncode == 0 else []
        if sdk_lines:
            break
    # brew's full path: a Homebrew just installed isn't on a new Terminal window's PATH.
    add("dotnet", ".NET SDK", bool(sdk_lines),
        f".NET SDK {sdk_lines[-1].split()[0]} is installed." if sdk_lines else "The .NET SDK is missing.",
        f"{brew or HOMEBREW} install --cask dotnet-sdk")

    brewfile = ["--file", str(BREWFILE), "--no-upgrade"]
    tools = run([brew, "bundle", "check", *brewfile]) if brew and not installing else None
    tools_ready = tools is not None and tools.returncode == 0
    add("tools", "Build tools", tools_ready,
        "xcodegen, zstd and glslang are installed." if tools_ready else
        "Checked once Terminal finishes." if installing else "xcodegen, zstd or glslang is missing.",
        shlex.join([brew or HOMEBREW, "bundle", *brewfile]))

    return {"ready": all(item["ready"] for item in items), "installing": installing, "items": items}


def script(items):
    """The missing items' commands as one shell script for Terminal, in order. It stops at the
    first that fails, since the ones after it may need it; a second run starts there, as the
    items already installed no longer have a command. It holds a lock while it runs (installing),
    so that a second window doesn't install beside the first."""
    lines = [
        "#!/bin/bash",
        "# Switch Player's Build Setup wrote this: it installs what a Build is missing, in order.",
        "",
        'exec 9>>"$0.lock"',
        "/usr/bin/lockf -s -t 0 9",
        "if [[ $? -eq 75 ]]; then",
        '  echo "Another Terminal window is already installing these. Let it finish."',
        "  exit",
        "fi",
        "",
        "# Homebrew's installer selects Apple's Command Line Tools when it has to install them, and a",
        "# Build needs Xcode. This selects Xcode again, once, also when the installer failed or was",
        "# interrupted (but not when this window is closed: that leaves nowhere to ask for a password).",
        'developer=""',
        "select_xcode() {",
        '  local wanted="$developer"',
        '  developer=""',
        '  [[ "$wanted" != *.app/Contents/Developer || "$(xcode-select -p)" == "$wanted" ]] && return',
        '  echo "Selecting Xcode again, which Homebrew\'s installer changed:"',
        '  sudo xcode-select --switch "$wanted"',
        "}",
        'finished=""  # not $?, which is still the last command\'s when a signal ends the script',
        "finish() {",
        "  select_xcode",
        '  if [[ -n "$finished" ]]; then',
        '    printf "\\n%s\\n" "Done. Go back to Switch Player."',
        "  else",
        '    printf "\\n%s\\n" "That step didn\'t finish, so nothing after it ran. '
        'To try again, click Install in Terminal in Switch Player."',
        "  fi",
        "}",
        "trap finish EXIT",
    ]
    for item in items:
        if not item["command"]:
            continue
        lines += ["", f"printf '\\n── %s ──\\n' {shlex.quote(item['name'])}"]
        if item["id"] == "homebrew":
            lines.append('developer="$(xcode-select -p 2>/dev/null)"')
        # Without the lock: a process that a step leaves behind would keep it after the script ends.
        lines.append(f"( exec 9>&-; {item['command']} ) || exit 1")
        if item["id"] == "homebrew":  # a failed download leaves an empty script, which "works"
            lines += [f"[[ -x {HOMEBREW} ]] || exit 1", "select_xcode || exit 1"]
    return "\n".join([*lines, "", "finished=1", ""])


def installing(path):
    """Whether Terminal is running the script at `path`: macOS drops its lock however it ends."""
    try:
        with open(f"{path}.lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


def write_script(items, path):
    """Write the script where Terminal can open it. Replaced whole: bash reads a script as it
    runs it, so an earlier one still running in Terminal keeps its own copy."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".partial")
    part.write_text(script(items), encoding="utf-8")
    part.chmod(0o755)
    os.replace(part, path)
    return path
