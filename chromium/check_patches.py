"""Do our patches apply on top of ungoogled-chromium's, without fuzz?

    python check_patches.py RECIPE_CHECKOUT

RECIPE_CHECKOUT is ungoogled-chromium-windows with its submodule. Only the source files
our patches touch are fetched, so this takes seconds where a build takes a day.
"""

import re
import subprocess
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SOURCE = "https://raw.githubusercontent.com/chromium/chromium"
OURS = Path(__file__).parent / "patches"
_FILE = re.compile(r"(?m)^(?=--- )")


def parts(patch: str) -> dict[str, str]:
    """A patch cut into its files: path in the source tree -> that file's part."""
    found = {}
    for part in _FILE.split(patch)[1:]:
        old, new = (line.split()[1] for line in part.splitlines()[:2])
        path = old if new == "/dev/null" else new
        found[path.split("/", 1)[1]] = part
    return found


def series(folder: Path) -> list[Path]:
    lines = (folder / "series").read_text(encoding="utf-8").splitlines()
    return [folder / line.split("#")[0].strip() for line in lines if line.split("#")[0].strip()]


def fetch(version: str, path: str, tree: Path) -> None:
    with urllib.request.urlopen(f"{SOURCE}/{version}/{path}", timeout=60) as reply:
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_bytes(reply.read())


def apply(part: str, tree: Path, *options: str) -> str:
    """'' when it went in, else what `patch` said."""
    command = ["patch", "-p1", "--forward", "--batch", "--no-backup-if-mismatch", *options]
    done = subprocess.run(command, input=part.encode(), cwd=tree, capture_output=True)
    return "" if done.returncode == 0 else done.stdout.decode(errors="replace")


def main(recipe: Path) -> int:
    base = recipe / "ungoogled-chromium"
    version = (base / "chromium_version.txt").read_text(encoding="utf-8").strip()
    ours = {p: parts(p.read_text(encoding="utf-8")) for p in series(OURS)}
    touched = {path for files in ours.values() for path in files}
    created = {
        path for files in ours.values() for path, part in files.items() if "@@ -0,0 " in part
    }
    failed = 0
    with tempfile.TemporaryDirectory() as folder:
        tree = Path(folder)
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda path: fetch(version, path, tree), sorted(touched - created)))
        for patch in series(base / "patches") + series(recipe / "patches"):
            for path, part in parts(patch.read_text(encoding="utf-8")).items():
                if path in touched and (said := apply(part, tree)):
                    print(f"{patch.name}: {path}\n{said}")
                    failed += 1
        for patch, files in ours.items():
            for path, part in files.items():
                said = apply(part, tree, "--fuzz=0")
                print(f"{'FAILED' if said else 'ok':7}{patch.name}: {path}")
                failed += bool(said)
                if said:
                    print(said)
    print(f"Chromium {version}: {len(touched)} files, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1])))
