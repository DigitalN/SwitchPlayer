import os
import pty
import shlex
import signal
import subprocess
import time

import pytest

import prerequisites


class System:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp_path = tmp_path
        self.calls = []
        self.extra = {}
        self.missing = set()  # commands (their first two words) that fail
        brew = tmp_path / "homebrew" / "brew"
        brew.parent.mkdir()
        brew.touch()
        brew.chmod(0o755)
        self.brew = str(brew)
        monkeypatch.setattr(prerequisites, "_brew", lambda: self.brew)
        self.applications = tmp_path / "Applications"
        monkeypatch.setattr(prerequisites, "APPLICATIONS", self.applications)

    def add_app(self, name):
        (self.applications / name / "Contents" / "Developer").mkdir(parents=True)

    def items(self):
        return {item["id"]: item for item in prerequisites.check(run=self.run)["items"]}

    def run(self, argv, timeout=60):
        self.calls.append(argv)
        command = tuple(argv[:2])
        if command in self.missing:
            return subprocess.CompletedProcess(argv, 1, "", "missing\n")
        outputs = {
            ("/usr/bin/uname", "-m"): "arm64\n",
            ("/usr/bin/sw_vers", "-productVersion"): "26.6\n",
            ("/usr/bin/xcode-select", "-p"): "/Applications/Xcode.app/Contents/Developer\n",
            ("/usr/bin/xcodebuild", "-checkFirstLaunchStatus"): "",
            ("/usr/bin/xcrun", "metal"): "Apple metal version 4.0\n",
            ("/usr/local/share/dotnet/dotnet", "--list-sdks"): "10.0.100 [/usr/local/share/dotnet/sdk]\n",
        }
        outputs.update(self.extra)
        if command in outputs:
            return subprocess.CompletedProcess(argv, 0, outputs[command], "")
        if argv[0].endswith("/brew") and argv[1] == "bundle":
            return subprocess.CompletedProcess(argv, 0, "The Brewfile's dependencies are satisfied\n", "")
        return subprocess.CompletedProcess(argv, 1, "", "missing\n")


def test_ready_mac_reports_all_prerequisites(tmp_path, monkeypatch):
    system = System(tmp_path, monkeypatch)

    result = prerequisites.check(run=system.run)

    assert result["ready"] is True
    assert all(item["ready"] for item in result["items"])
    assert [item["id"] for item in result["items"]] == ["mac", "xcode", "metal", "homebrew", "dotnet", "tools"]
    assert all(item["command"] is None for item in result["items"])  # nothing to install


def test_the_check_never_mentions_switch_players_own_python_environment(tmp_path, monkeypatch):
    """DESIGN.md: a Build prepares uv's environment itself, so the check leaves uv out; the
    Brewfile still installs it, which a Build needs."""
    system = System(tmp_path, monkeypatch)

    def missing(argv, **kwargs):
        if argv[0].endswith("/brew") and argv[1:3] == ["bundle", "check"]:
            return subprocess.CompletedProcess(argv, 1, "", "dependencies missing\n")
        return system.run(argv, **kwargs)

    for run in (system.run, missing):
        for item in prerequisites.check(run=run)["items"]:
            assert "uv" not in item["detail"].split() and "uv," not in item["detail"]
    assert 'brew "uv"' in (prerequisites.Path(prerequisites.__file__).parent / "Brewfile").read_text()


def test_macos_must_meet_the_nxnative_minimum(tmp_path, monkeypatch):
    system = System(tmp_path, monkeypatch)

    def old_mac(argv, **kwargs):
        if argv[:2] == ["/usr/bin/sw_vers", "-productVersion"]:
            return subprocess.CompletedProcess(argv, 0, "26.5\n", "")
        return system.run(argv, **kwargs)

    result = prerequisites.check(run=old_mac)

    mac = next(item for item in result["items"] if item["id"] == "mac")
    assert mac["ready"] is False
    assert "26.6" in mac["detail"]


def test_missing_tools_install_from_the_brewfile(tmp_path, monkeypatch):
    system = System(tmp_path, monkeypatch)
    system.missing = {(system.brew, "bundle")}

    result = prerequisites.check(run=system.run)

    assert result["ready"] is False
    tools = next(item for item in result["items"] if item["id"] == "tools")
    brewfile = str(prerequisites.Path(prerequisites.__file__).parent / "Brewfile")  # its folder's name has a space
    assert shlex.split(tools["command"]) == [system.brew, "bundle", "--file", brewfile, "--no-upgrade"]
    assert [system.brew, "bundle", "check", "--file", brewfile, "--no-upgrade"] in system.calls


def test_homebrew_comes_before_what_it_installs(tmp_path, monkeypatch):
    """On a Mac without Homebrew every command is ready to run at once, in the order listed:
    those that need Homebrew name it where its installer puts it, not on a PATH it isn't on yet."""
    system = System(tmp_path, monkeypatch)
    system.brew = None
    system.missing = {("/usr/local/share/dotnet/dotnet", "--list-sdks")}

    items = system.items()

    assert list(items) == ["mac", "xcode", "metal", "homebrew", "dotnet", "tools"]
    assert items["homebrew"]["command"] == \
        '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'  # as brew.sh has it
    assert items["dotnet"]["command"] == "/opt/homebrew/bin/brew install --cask dotnet-sdk"
    assert items["tools"]["command"].startswith("/opt/homebrew/bin/brew bundle --file ")


def test_the_dotnet_sdk_installs_apart_from_the_brewfile(tmp_path, monkeypatch):
    system = System(tmp_path, monkeypatch)
    system.extra = {("/usr/local/share/dotnet/dotnet", "--list-sdks"): ""}  # a runtime alone lists no SDK

    items = system.items()

    assert items["dotnet"]["ready"] is False
    assert items["dotnet"]["command"] == f"{system.brew} install --cask dotnet-sdk"
    assert items["tools"]["ready"] is True  # an SDK from the formula is enough, so the Brewfile doesn't ask for the cask
    assert "dotnet-sdk\"" not in prerequisites.BREWFILE.read_text()

    system.extra = {}
    found = system.items()["dotnet"]
    assert found["ready"] is True and "10.0.100" in found["detail"] and found["command"] is None


def test_homebrew_is_found_where_its_installer_puts_it(tmp_path, monkeypatch):
    brew = tmp_path / "brew"
    monkeypatch.setattr(prerequisites, "HOMEBREW", str(brew))
    monkeypatch.setattr(prerequisites.os.path, "isfile", lambda path: str(path) == str(brew) and brew.exists())
    assert prerequisites._brew() is None
    brew.touch()
    assert prerequisites._brew() is None  # not executable: not a Homebrew that works
    brew.chmod(0o755)
    assert prerequisites._brew() == str(brew)


def test_homebrew_is_left_alone_while_terminal_installs(tmp_path, monkeypatch):
    """`brew bundle check` can take a lock that Terminal's brew then fails on."""
    system = System(tmp_path, monkeypatch)

    result = prerequisites.check(run=system.run, installing=True)

    assert result["installing"] is True and result["ready"] is False
    assert not any(call[0] == system.brew for call in system.calls)
    tools = result["items"][-1]
    assert tools["ready"] is False and "Terminal" in tools["detail"]
    assert prerequisites.check(run=system.run)["installing"] is False


@pytest.mark.parametrize("developer", [None, "/Library/Developer/CommandLineTools\n"])
def test_xcodes_tools_run_only_when_an_xcode_is_selected(tmp_path, monkeypatch, developer):
    """With no developer folder they make macOS offer the Command Line Tools, at every check."""
    system = System(tmp_path, monkeypatch)
    if developer:
        system.extra = {("/usr/bin/xcode-select", "-p"): developer}
    else:
        system.missing = {("/usr/bin/xcode-select", "-p")}

    items = system.items()

    assert not items["xcode"]["ready"] and not items["metal"]["ready"]
    assert not any(call[0] in ("/usr/bin/xcodebuild", "/usr/bin/xcrun") for call in system.calls)


def test_xcode_is_set_up_by_command_once_it_is_installed(tmp_path, monkeypatch):
    system = System(tmp_path, monkeypatch)
    system.extra = {("/usr/bin/xcode-select", "-p"): "/Library/Developer/CommandLineTools\n"}
    system.missing = {("/usr/bin/xcodebuild", "-checkFirstLaunchStatus"), ("/usr/bin/xcrun", "metal")}
    (system.applications / "Xcodes.app" / "Contents").mkdir(parents=True)  # an app that downloads Xcodes, not one

    items = system.items()  # no Xcode: the player gets it from the App Store, and Metal waits for it
    assert items["xcode"]["command"] is None and "App Store" in items["xcode"]["detail"]
    assert items["metal"]["command"] is None and "Xcode first" in items["metal"]["detail"]

    system.add_app("Xcode.app")
    items = system.items()
    assert items["xcode"]["command"] == \
        f"sudo xcode-select --switch {system.applications}/Xcode.app && sudo xcodebuild -runFirstLaunch"
    assert "license" in items["xcode"]["detail"]  # -runFirstLaunch agrees to it, so the line says so
    assert items["metal"]["command"] == "xcodebuild -downloadComponent MetalToolchain"

    system.extra = {}  # selected, but never opened
    assert system.items()["xcode"]["command"] == "sudo xcodebuild -runFirstLaunch"


@pytest.mark.parametrize("apps, chosen", [
    (["Xcode-27.2.app"], "Xcode-27.2.app"),
    (["Xcode 27 copy.app"], "Xcode 27 copy.app"),
    (["Xcode-26.4.app", "Xcode-27.2.app", "Xcode-beta.app"], "Xcode-27.2.app"),
    (["Xcode-9.4.1.app", "Xcode-27.10.app", "Xcode-27.2.app", "Xcode-28-beta.app"], "Xcode-27.10.app"),
    (["Xcode-27.2.app", "Xcode.app"], "Xcode.app"),
    (["Xcode-beta.app"], "Xcode-beta.app"),
])
def test_an_xcode_under_another_name_is_selected_too(tmp_path, monkeypatch, apps, chosen):
    system = System(tmp_path, monkeypatch)
    system.extra = {("/usr/bin/xcode-select", "-p"): "/Library/Developer/CommandLineTools\n"}
    for name in apps:
        system.add_app(name)

    xcode = system.items()["xcode"]

    assert shlex.split(xcode["command"])[:4] == ["sudo", "xcode-select", "--switch", str(system.applications / chosen)]
    assert chosen.removesuffix(".app") in xcode["detail"]


def test_a_dotnet_sdk_from_the_homebrew_formula_counts(tmp_path, monkeypatch):
    """A Build's PATH has /opt/homebrew/bin, where the `dotnet` formula puts it, as well as the
    folder Microsoft's installer (the cask) uses."""
    system = System(tmp_path, monkeypatch)
    system.extra = {("/opt/homebrew/bin/dotnet", "--list-sdks"): "9.0.300 [/opt/homebrew/opt/dotnet/libexec/sdk]\n"}

    def formula_only(argv, **kwargs):
        if argv == ["/usr/local/share/dotnet/dotnet", "--list-sdks"]:
            return subprocess.CompletedProcess(argv, 1, "", "No such file")
        return system.run(argv, **kwargs)

    result = prerequisites.check(run=formula_only)
    sdk = next(item for item in result["items"] if item["id"] == "dotnet")

    assert sdk["ready"] is True and "9.0.300" in sdk["detail"]
    assert result["ready"] is True


def item(item_id, command):
    return {"id": item_id, "name": item_id.title(), "ready": command is None, "detail": "", "command": command}


def run_script(items, path, **env):
    script = prerequisites.write_script(items, path / "data" / "Build Setup.command")
    assert os.access(script, os.X_OK)  # Terminal runs a .command file only when it's executable
    return subprocess.run([str(script)], capture_output=True, text=True, timeout=30, env={**os.environ, **env})


def test_the_script_runs_the_missing_items_in_order_and_says_done(tmp_path):
    result = run_script([item("mac", None), item("metal", "echo first"), item("tools", "echo 'it'\"'\"'s second'")], tmp_path)

    assert result.returncode == 0
    lines = [line for line in result.stdout.splitlines() if line]
    assert lines == ["── Metal ──", "first", "── Tools ──", "it's second", "Done. Go back to Switch Player."]


@pytest.mark.parametrize("command", ["false", "true && false"])
def test_the_script_stops_at_the_first_command_that_fails(tmp_path, command):
    result = run_script([item("metal", command), item("tools", "echo second")], tmp_path)

    assert result.returncode == 1
    assert "didn't finish" in result.stdout and "Install in Terminal" in result.stdout
    assert "second" not in result.stdout and "Done" not in result.stdout


class FakeTools:
    """xcode-select and sudo on the script's PATH, and an installer that behaves as Homebrew's."""

    def __init__(self, tmp_path, monkeypatch, selected):
        self.selected = tmp_path / "selected"
        self.selected.write_text(selected)
        self.brew = tmp_path / "homebrew" / "brew"
        monkeypatch.setattr(prerequisites, "HOMEBREW", str(self.brew))
        bin_ = tmp_path / "bin"
        bin_.mkdir()
        for name, body in {
            "xcode-select": f'if [ "$1" = -p ]; then cat "{self.selected}"; else printf %s "$2" > "{self.selected}"; fi',
            "sudo": 'exec "$@"',
        }.items():
            (bin_ / name).write_text(f"#!/bin/bash\n{body}\n")
            (bin_ / name).chmod(0o755)
        self.path = f"{bin_}:{os.environ['PATH']}"
        self.sudo = bin_ / "sudo"
        self.install = (f"mkdir -p {self.brew.parent} && printf '#!/bin/bash\\n' > {self.brew} && chmod +x {self.brew}"
                        " && sudo xcode-select --switch /Library/Developer/CommandLineTools")


def test_the_script_selects_xcode_again_after_homebrews_installer(tmp_path, monkeypatch):
    """Homebrew's installer selects Apple's Command Line Tools when it installs them; a Build needs Xcode."""
    xcode = "/Applications/Xcode-beta.app/Contents/Developer"
    tools = FakeTools(tmp_path, monkeypatch, xcode)

    result = run_script([item("homebrew", tools.install), item("tools", "echo tools")], tmp_path, PATH=tools.path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert tools.selected.read_text() == xcode
    assert "Selecting Xcode again" in result.stdout and "Done" in result.stdout


def test_the_script_selects_xcode_again_when_homebrews_installer_fails_late(tmp_path, monkeypatch):
    """The installer switches the tools before its long download, and ends with `brew update`."""
    xcode = "/Applications/Xcode.app/Contents/Developer"
    tools = FakeTools(tmp_path, monkeypatch, xcode)

    result = run_script([item("homebrew", f"({tools.install}; exit 1)"), item("tools", "echo tools")], tmp_path,
                        PATH=tools.path)

    assert result.returncode == 1
    assert tools.brew.exists() and tools.selected.read_text() == xcode
    assert "didn't finish" in result.stdout and "── Tools ──" not in result.stdout


def test_the_script_stops_when_xcode_cannot_be_selected_again(tmp_path, monkeypatch):
    tools = FakeTools(tmp_path, monkeypatch, "/Applications/Xcode.app/Contents/Developer")
    refuse = f"printf '#!/bin/bash\\necho asked; exit 1\\n' > {tools.sudo}"  # a wrong password

    result = run_script([item("homebrew", f"{tools.install} && {refuse}"), item("tools", "echo tools")], tmp_path,
                        PATH=tools.path)

    assert result.returncode == 1
    assert "didn't finish" in result.stdout and "── Tools ──" not in result.stdout
    assert result.stdout.count("asked") == 1  # not asked for the password a second time on the way out


def in_terminal(script, path, when_waiting):
    """Run the script in a terminal of its own, and call when_waiting(pid, terminal) once a step
    prints "waiting": what it printed."""
    pid, terminal = pty.fork()
    if pid == 0:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.execve(script, [str(script)], {**os.environ, "PATH": path})
    output, called = b"", False
    while True:
        try:
            chunk = os.read(terminal, 4096)
        except OSError:  # the script ended
            break
        if not chunk:
            break
        output += chunk
        if b"waiting" in output and not called:
            called = True
            time.sleep(0.2)
            when_waiting(pid, terminal)
    os.close(terminal)
    os.waitpid(pid, 0)
    assert called, output.decode()
    return output.decode()


def control_c(pid, terminal):
    os.write(terminal, b"\x03")  # to the script and what it's running, as in Terminal


def terminate(pid, terminal):
    os.kill(pid, signal.SIGTERM)


@pytest.mark.parametrize("interrupt", [control_c, terminate])
def test_an_interrupted_installer_selects_xcode_again(tmp_path, monkeypatch, interrupt):
    xcode = "/Applications/Xcode.app/Contents/Developer"
    tools = FakeTools(tmp_path, monkeypatch, xcode)
    script = prerequisites.write_script(
        [item("homebrew", f"{tools.install} && /bin/bash -c 'echo waiting; sleep 20'"), item("tools", "echo tools")],
        tmp_path / "Build Setup.command")

    text = in_terminal(script, tools.path, interrupt)

    assert tools.selected.read_text() == xcode, text
    assert text.count("didn't finish") == 1 and "── Tools ──" not in text and "Done" not in text


def test_control_c_during_the_installers_download_is_not_done(tmp_path, monkeypatch):
    tools = FakeTools(tmp_path, monkeypatch, "/Applications/Xcode.app/Contents/Developer")
    curl = tools.sudo.with_name("curl")
    curl.write_text("#!/bin/bash\necho waiting >&2\nsleep 20\n")
    curl.chmod(0o755)
    script = prerequisites.write_script([item("homebrew", prerequisites.HOMEBREW_INSTALL)], tmp_path / "Build Setup.command")

    text = in_terminal(script, tools.path, control_c)

    assert "didn't finish" in text and "Done" not in text


def test_a_process_a_step_leaves_behind_does_not_keep_the_lock(tmp_path):
    """git's fsmonitor, when the player's config turns it on, outlives Homebrew's installer."""
    path, pid = tmp_path / "Build Setup.command", tmp_path / "pid"
    prerequisites.write_script([item("homebrew-like", f"sleep 30 >/dev/null 2>&1 & echo $! > {pid}")], path)
    result = subprocess.run([str(path)], capture_output=True, text=True, timeout=10)
    left_behind = int(pid.read_text())
    try:
        os.kill(left_behind, 0)  # still running
        assert "Done" in result.stdout
        assert prerequisites.installing(path) is False
    finally:
        os.kill(left_behind, signal.SIGTERM)


def test_the_script_installs_without_a_lock_when_it_cannot_have_one(tmp_path):
    path = tmp_path / "Build Setup.command"
    (tmp_path / "Build Setup.command.lock").mkdir()  # nothing to open for writing
    prerequisites.write_script([item("metal", "echo first")], path)

    result = subprocess.run([str(path)], capture_output=True, text=True, timeout=10)

    assert "first" in result.stdout and "Done" in result.stdout
    assert prerequisites.installing(path) is False


def test_a_second_window_does_not_install_beside_the_first(tmp_path):
    path = tmp_path / "Build Setup.command"
    assert prerequisites.installing(path) is False  # never written
    started, end = tmp_path / "started", tmp_path / "end"
    prerequisites.write_script(
        [item("metal", f"touch {started}; while [ ! -e {end} ]; do sleep 0.05; done")], path)
    first = subprocess.Popen([str(path)], stdout=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 10
        while not started.exists() and time.time() < deadline:
            time.sleep(0.02)
        assert prerequisites.installing(path) is True

        prerequisites.write_script([item("metal", "echo second")], path)
        second = subprocess.run([str(path)], capture_output=True, text=True, timeout=10)
        assert "already installing" in second.stdout
        assert "second" not in second.stdout and "Done" not in second.stdout
    finally:
        end.touch()
        output = first.communicate(timeout=10)[0]
    assert "Done" in output
    assert prerequisites.installing(path) is False


def test_the_script_leaves_a_mac_without_xcode_on_what_homebrew_selected(tmp_path, monkeypatch):
    tools = FakeTools(tmp_path, monkeypatch, "")

    result = run_script([item("homebrew", tools.install)], tmp_path, PATH=tools.path)

    assert result.returncode == 0
    assert tools.selected.read_text() == "/Library/Developer/CommandLineTools"


def test_the_script_stops_when_homebrew_did_not_arrive(tmp_path, monkeypatch):
    """curl failing leaves `bash -c ""`, which succeeds."""
    tools = FakeTools(tmp_path, monkeypatch, "")

    result = run_script([item("homebrew", 'bash -c "$(false)"'), item("tools", "echo tools")], tmp_path, PATH=tools.path)

    assert result.returncode == 1
    assert "didn't finish" in result.stdout and "── Tools ──" not in result.stdout


def test_a_running_script_keeps_its_own_copy_when_another_is_written(tmp_path):
    path = tmp_path / "Build Setup.command"
    prerequisites.write_script([item("metal", "echo one")], path)
    with open(path) as running:  # bash holds a script open and reads on as it runs
        prerequisites.write_script([item("metal", "echo two")], path)
        assert "echo one" in running.read()
    assert "echo two" in path.read_text()
    assert [p.name for p in tmp_path.iterdir()] == ["Build Setup.command"]
