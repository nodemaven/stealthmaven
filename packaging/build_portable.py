"""Build the portable Windows app: python.org's own signed Python with the app beside it.

There is no executable of ours in the result: antivirus programs tend to remove unsigned
ones that nobody has seen before.

    python packaging/build_portable.py path/to/python-3.13.17-embed-amd64.zip

Leaves packaging/dist/stealthmaven-desktop/:
    stealthmaven desktop.cmd   starts the app
    mcp.cmd                    MCP server over stdio, for AI agents
    python/                    the archive, untouched except for the search path file
    app/                       stealthmaven desktop and its dependencies
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
OUT = HERE / "dist" / "stealthmaven-desktop"
WHEELS = HERE / "build" / "wheels"

#: The archive this build was checked with. A new Python is a deliberate change here.
PYTHON_ZIP = "python-3.13.17-embed-amd64.zip"
PYTHON_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
TARGET = ["--python-version", "3.13", "--platform", "win_amd64", "--implementation", "cp"]
#: Every package that goes in, by version and hash (see the first lines of each file).
LOCKED = HERE / "requirements.txt"
BUILT = HERE / "requirements-build.txt"

START = '@start "" "%~dp0python\\pythonw.exe" -m stealthmaven_desktop %*\r\n'
MCP = '@"%~dp0python\\python.exe" -m stealthmaven_desktop mcp\r\n'


def pip(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "pip", *args, "--disable-pip-version-check"], check=True)


def main(archive: str) -> None:
    data = Path(archive).read_bytes()
    if hashlib.sha256(data).hexdigest() != PYTHON_SHA256:
        raise SystemExit(f"{archive} is not the {PYTHON_ZIP} this build expects")
    for folder in (OUT, WHEELS):
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)

    with zipfile.ZipFile(archive) as z:
        z.extractall(OUT / "python")
    # The archive's Python looks only where this file says, never at the user's packages.
    (OUT / "python" / "python313._pth").write_text("python313.zip\n.\n../app\n", encoding="ascii")

    # proxy_tools, which pywebview needs, is published as source only: built here first.
    wheel = ["wheel", "-q", "--use-pep517", "--no-deps", "-w", str(WHEELS)]
    pip(*wheel, str(PROJECT))
    pip(*wheel, "--require-hashes", "-r", str(BUILT))
    install = ["install", "-q", "--only-binary=:all:", *TARGET, "--target", str(OUT / "app")]
    # Older pips compare a package's Python with the one running this script.
    install.append("--ignore-requires-python")
    pip(*install, "--no-deps", "--require-hashes", "-r", str(LOCKED))
    pip(*install, "--no-deps", *map(str, WHEELS.glob("*.whl")))
    # pip's launchers are unsigned executables nobody here runs.
    shutil.rmtree(OUT / "app" / "bin", ignore_errors=True)
    shutil.rmtree(OUT / "app" / "Scripts", ignore_errors=True)
    shutil.rmtree(OUT / "app" / "greenlet" / "tests", ignore_errors=True)

    (OUT / "stealthmaven desktop.cmd").write_bytes(START.encode("ascii"))
    (OUT / "mcp.cmd").write_bytes(MCP.encode("ascii"))
    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"{OUT}: {size / 1e6:.0f} MB")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
