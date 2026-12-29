# Browser patches

Changes to Chromium on top of [ungoogled-chromium](https://github.com/ungoogled-software/ungoogled-chromium),
MIT like the rest of this repository; the lines of Chromium they quote stay under its
BSD license. `patches/series` lists them in the order they apply.

A persona is the hardware a browser reports instead of the computer's own. The browser
process reads it from the file named by `STEALTHMAVEN_PERSONA` and hands it to every child
process in read-only shared memory, so pages, frames and all kinds of workers agree.

```json
{"schema": 1, "hardware": {"renderer": "ANGLE (...)", "cores": 8, "memory": 16}}
```

- A value left out, or an empty name, is the computer's own. Without the variable nothing changes.
- The GPU has to share the maker and the WebGPU architecture of the real one, which pages
  still draw with. `stealthmaven/persona.py` picks sets like that.
- The screen stays the real one: a maximized window would show its size anyway.
- A file that cannot be used stops the browser with exit code 78.

| Patch | What it does |
|---|---|
| `001-persona-channel` | Reads the file and shares it with every process |
| `002-name-without-headless` | No `HeadlessChrome` in the User-Agent |
| `003-cores-and-memory` | `hardwareConcurrency`, `deviceMemory` and the `Device-Memory` hint |
| `004-gpu-name` | The GPU in `UNMASKED_RENDERER_WEBGL` |
| `005-fonts` | Pages see only the fonts Windows comes with, not the ones added since |
| `006-voices` | Speech voices: only Windows' own, in the browser's language or American English |

`python check_patches.py RECIPE` tells in seconds whether they still apply. RECIPE is a
checkout of [ungoogled-chromium-windows](https://github.com/ungoogled-software/ungoogled-chromium-windows)
with its submodule.

No released browser contains these patches yet, and the app does not set a persona.
