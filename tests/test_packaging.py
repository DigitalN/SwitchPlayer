import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "Application Files" / "requirements.txt"
PINS = dict(line.split("==") for line in REQUIREMENTS.read_text().splitlines() if "==" in line)


class Packaging:
    """scripts/build.sh with a Python that has only the stand-in packages `installed` ({name:
    version}), and a compiled zstd module that is `zstd`'s text. It never has PyInstaller itself,
    so nothing is built."""

    def __init__(self, folder, installed, zstd=""):
        packages = folder / "packages"
        (packages / "backports" / "zstd").mkdir(parents=True)
        (packages / "backports" / "zstd" / "_zstd.py").write_text(zstd)
        for name, version in installed.items():
            info = packages / f"{name.replace('-', '_')}-{version}.dist-info"
            info.mkdir()
            (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        self.python = folder / "python3"
        self.python.write_text(f'#!/bin/sh\nPYTHONPATH="{packages}" exec "{sys.executable}" -S "$@"\n')
        self.python.chmod(0o755)
        work = folder / "build"
        work.mkdir()
        (work / "last build").touch()
        result = subprocess.run([ROOT / "scripts" / "build.sh", "--adhoc"], capture_output=True, text=True, timeout=60,
                                env={**os.environ, "PYTHON": str(self.python), "SWITCHPLAYER_BUILD_DIR": str(work)})
        assert result.returncode == 1 and result.stdout == ""
        self.said = result.stderr
        self.stopped_first = (work / "last build").exists()  # before it touched anything


@pytest.mark.parametrize("installed, zstd, why", [
    ({}, "", "backports.zstd 1.9.0: not installed"),
    ({**PINS, "backports.zstd": "1.8.0"}, "", "backports.zstd 1.9.0: 1.8.0 is installed"),
    (PINS, "raise ImportError('incompatible architecture')", "backports.zstd: incompatible architecture"),
])
def test_the_app_is_not_built_without_its_pinned_packages(tmp_path, installed, zstd, why):
    """PyInstaller only logs a package it can't find: the app it then made couldn't start."""
    packaging = Packaging(tmp_path, installed, zstd)
    assert why in packaging.said
    assert f'"{packaging.python}" -m pip install -r "{REQUIREMENTS}"' in packaging.said
    assert packaging.stopped_first


def test_packaging_goes_on_with_the_pinned_packages(tmp_path):
    packaging = Packaging(tmp_path, PINS)
    assert "No module named PyInstaller" in packaging.said  # it got as far as starting it
    assert "pip install" not in packaging.said and not packaging.stopped_first
