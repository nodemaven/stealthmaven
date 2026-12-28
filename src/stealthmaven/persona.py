"""The hardware a profile reports: chosen once, kept in the profile, coherent as a set.

Every value comes from a computer that could exist and that this computer can pass for:

- the GPU is a real model with the maker and the WebGPU architecture of the one here,
  because WebGPU names the architecture and pages draw with the real GPU;
- memory and core counts are ones seen together with that GPU on Windows Chrome;
- cores and memory never exceed what is here, since a page can measure them.

The screen stays the real one: a maximized window or a video on the full screen would
show its size next to a made-up one. Timezone, language and geolocation follow the exit
on every start (identity.py). A value a persona leaves out is the computer's own.
"""

from __future__ import annotations

import json
import os
import random
import re
import secrets
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path

SCHEMA = 1
FILE = "persona.json"
#: Sizes RAM is sold in, up to the most `navigator.deviceMemory` reports.
MEMORY = (4, 8, 16, 32)

_RENDERER = re.compile(r"^ANGLE \((\w+), .+ Direct3D11 vs_5_0 ps_5_0, D3D11\)$")
_SEED = re.compile(r"[0-9a-f]{32}")

#: Run in a page of the unmodified browser with its window on a real display.
READ_HOST = """async () => {
  const gl = document.createElement('canvas').getContext('webgl');
  const info = gl && gl.getExtension('WEBGL_debug_renderer_info');
  let architecture = '';
  try { architecture = (await navigator.gpu.requestAdapter()).info.architecture; } catch {}
  return {renderer: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : '', architecture,
          cores: navigator.hardwareConcurrency, memory: navigator.deviceMemory};
}"""


@dataclass(frozen=True)
class Hardware:
    """What a page can read about a computer."""

    renderer: str
    architecture: str
    cores: int
    memory: int

    @property
    def vendor(self) -> str:
        """The GPU's maker in lower case, '' for software rendering and other systems."""
        found = _RENDERER.match(self.renderer)
        return found[1].lower() if found else ""


@dataclass(frozen=True)
class Persona:
    seed: str
    hardware: Hardware


@cache
def _table() -> dict:
    path = Path(__file__).with_name("assets") / "persona.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _seen_with(renderer: str) -> list[tuple[str, int, int]]:
    """Architecture, cores and memory of every computer in the table with this GPU."""
    return [(a, c, m) for _, a, r, c, m, _ in _table()["hardware"] if r == renderer]


def _memory_fits(seen: int, memory: int, cores: int) -> bool:
    """The table's memory stops at 8, which there means 8 or more."""
    if seen < 8:
        return memory == seen
    return memory in MEMORY and memory >= 8 and (memory < 32 or cores >= 8)


def problems(hardware: Hardware, host: Hardware) -> list[str]:
    """What gives `hardware` away on this computer; empty when nothing does."""
    found = []
    if hardware.vendor != host.vendor or hardware.architecture != host.architecture:
        found.append("gpu: not the maker and generation of the one here")
    if hardware.cores > host.cores:
        found.append("cores: more than this computer has")
    if hardware.memory > host.memory:
        found.append("memory: more than this computer has")
    if hardware != host and not any(
        a == hardware.architecture
        and c == hardware.cores
        and _memory_fits(m, hardware.memory, hardware.cores)
        for a, c, m in _seen_with(hardware.renderer)
    ):
        found.append("gpu, cores and memory: not seen together")
    return found


def candidates(host: Hardware) -> list[tuple[Hardware, float]]:
    """Every set this computer can pass for, with how common it is."""
    found = []
    for vendor, arch, renderer, cores, seen, weight in _table()["hardware"]:
        if (vendor, arch) != (host.vendor, host.architecture) or cores > host.cores:
            continue
        sizes = [m for m in MEMORY if m <= host.memory and _memory_fits(seen, m, cores)]
        for memory in sizes:
            found.append((Hardware(renderer, arch, cores, memory), weight / len(sizes)))
    return found


def generate(host: Hardware, taken: Iterable[Hardware] = (), seed: str = "") -> Persona:
    """A persona for a new profile, unlike the ones in `taken` while there are others.

    The GPU here does not have to be in the table: its maker and architecture are read from
    the browser, and they are what a page can check. A computer whose maker and architecture
    the table does not have keeps its own hardware: a guess would say more than the truth.
    """
    seed = seed or secrets.token_hex(16)
    if not _SEED.fullmatch(seed):
        raise ValueError("a seed is 32 lower-case hex digits")
    pool = candidates(host)
    if not pool:
        return Persona(seed, host)
    used = set(taken)
    pool = [c for c in pool if c[0] not in used] or pool
    sets, weights = zip(*pool, strict=True)
    return Persona(seed, random.Random(seed).choices(sets, weights)[0])


def save(persona: Persona, folder: Path) -> Path:
    """Write the persona into a profile's folder, whole or not at all."""
    path = Path(folder) / FILE
    data = {"schema": SCHEMA, "seed": persona.seed, "hardware": asdict(persona.hardware)}
    part = path.with_suffix(".part")
    part.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(part, path)
    return path


def load(folder: Path) -> Persona | None:
    """The profile's persona, None when it has none. A file that cannot be used is an
    error: starting without it would show the account another computer."""
    path = Path(folder) / FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        data = json.loads(text)
        if data["schema"] != SCHEMA:
            raise ValueError(f"schema {data['schema']}, this version reads {SCHEMA}")
        if not _SEED.fullmatch(data["seed"]):
            raise ValueError("bad seed")
        hardware = Hardware(**data["hardware"])
        if not all(isinstance(s, str) for s in (hardware.renderer, hardware.architecture)):
            raise ValueError("bad name")
        if not all(type(n) is int and n > 0 for n in (hardware.cores, hardware.memory)):
            raise ValueError("bad number")
        return Persona(data["seed"], hardware)
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError(f"{path}: not a persona this version can use ({exc})") from exc
