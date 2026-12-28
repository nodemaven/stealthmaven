import subprocess
import sys
import types

import pytest

from stealthmaven import install


def test_a_present_browser_is_not_downloaded(tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")

    def run(*a, **k):
        raise AssertionError("must not run")

    install.ensure_chromium(str(exe), env={}, run=run)


def test_a_missing_browser_is_downloaded_with_output_off_stdout(tmp_path):
    exe = tmp_path / "chrome.exe"
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        exe.write_bytes(b"")
        return 0

    install.ensure_chromium(str(exe), env={}, run=run)
    ((command, kwargs),) = calls
    assert command[1:] == ["-m", "patchright", "install", "--no-shell", "chromium"]
    assert kwargs["stdout"] not in (None, sys.stdout)
    assert kwargs["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("value", ["1", "yes"])
def test_downloading_can_be_turned_off(tmp_path, value):
    def run(*a, **k):
        raise AssertionError("must not run")

    with pytest.raises(RuntimeError, match="stealthmaven install"):
        install.ensure_chromium(str(tmp_path / "x"), env={install.NO_DOWNLOAD: value}, run=run)


def test_a_failed_download_names_the_command(tmp_path):
    with pytest.raises(RuntimeError, match="stealthmaven install"):
        install.ensure_chromium(str(tmp_path / "x"), env={}, run=lambda *a, **k: 1)
    # The installer said 0 but nothing landed: still a failure.
    with pytest.raises(RuntimeError, match="did not finish"):
        install.ensure_chromium(str(tmp_path / "x"), env={}, run=lambda *a, **k: 0)


def test_with_deps_is_passed_to_the_installer():
    assert "--with-deps" in install.chromium_command(with_deps=True)
    assert "--with-deps" not in install.chromium_command()


CHILD = r"""
import os, subprocess, sys
from stealthmaven.mcp import claim_stdout
out = claim_stdout()
print("library noise")
subprocess.call([sys.executable, "-c", "print('child noise')"])
os.write(1, b"raw noise\n")
out.write("protocol\n")
out.flush()
"""


def test_over_stdio_only_protocol_messages_reach_stdout():
    proc = subprocess.run([sys.executable, "-c", CHILD], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "protocol\n"
    for noise in ("library noise", "child noise", "raw noise"):
        assert noise in proc.stderr


@pytest.mark.parametrize("missing", [True, False])
def test_a_missing_camoufox_is_reported_as_a_download(monkeypatch, missing):
    class NotInstalled(Exception):
        pass

    said = []

    def camoufox_path(download_if_missing=True):
        if missing and not download_if_missing:
            raise NotInstalled
        said.append("browser")

    def module(name, **values):
        fake = types.ModuleType(name)
        vars(fake).update(values)
        monkeypatch.setitem(sys.modules, name, fake)

    module("camoufox")
    module("camoufox.exceptions", CamoufoxNotInstalled=NotInstalled)
    module("camoufox.pkgman", camoufox_path=camoufox_path)
    module("camoufox.fpgen_model", load_fpgen=lambda: said.append("data"))
    monkeypatch.setattr(install, "on_download", said.append)
    install.ensure_camoufox()
    assert said == ([True, "browser", "data", False] if missing else ["browser"])
