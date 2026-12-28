"""Personas: sets of values that belong to one computer, and to one this machine can be."""

import json
from collections import Counter
from dataclasses import replace

import pytest

from stealthmaven import persona
from stealthmaven.persona import Hardware, generate, problems

UHD630 = "ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) Direct3D11 vs_5_0 ps_5_0, D3D11)"
HD620 = "ANGLE (Intel, Intel(R) HD Graphics 620 (0x00005916) Direct3D11 vs_5_0 ps_5_0, D3D11)"
XE = "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x00009A49) Direct3D11 vs_5_0 ps_5_0, D3D11)"
HOST = Hardware(UHD630, "gen-9", 12, 16, 1920, 1080, 1)


def test_every_candidate_passes_the_rules():
    found = persona.candidates(HOST)
    assert len(found) > 100
    assert [h for h, _ in found if problems(h, HOST)] == []


def test_the_computer_itself_has_no_problems_even_when_the_table_lacks_it():
    odd = Hardware("ANGLE (Matrox, G200)", "", 3, 12, 1000, 700, 1.1)
    assert problems(odd, odd) == []
    assert problems(HOST, HOST) == []


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"renderer": XE, "architecture": "gen-12-lp"}, "generation"),
        ({"renderer": XE}, "not seen together"),
        ({"cores": 16}, "cores: more"),
        ({"cores": 5}, "not seen together"),
        ({"renderer": HD620, "cores": 12}, "not seen together"),
        ({"memory": 32}, "memory: more"),
        ({"memory": 12}, "not seen together"),
        ({"width": 2560, "height": 1440}, "screen: larger"),
        ({"width": 1900}, "screen: not a common"),
        ({"scale": 1.3}, "screen: not a common"),
    ],
)
def test_a_planted_contradiction_is_found(change, says):
    assert any(says in p for p in problems(replace(HOST, **change), HOST))


def test_the_same_seed_gives_the_same_persona_and_seeds_differ():
    seed = "0" * 32
    assert generate(HOST, seed=seed) == generate(HOST, seed=seed)
    assert generate(HOST).seed != generate(HOST).seed


def test_twenty_profiles_on_one_computer_are_twenty_computers():
    taken = []
    for _ in range(20):
        taken.append(generate(HOST, taken).hardware)
    assert len(set(taken)) == 20
    assert all(problems(h, HOST) == [] for h in taken)


def test_common_computers_come_up_more_often():
    seen = Counter(generate(HOST, seed=f"{n:032x}").hardware.scale for n in range(400))
    assert seen[1] > seen[1.25] > seen[1.5]


def test_when_every_set_is_taken_a_profile_still_gets_one():
    everything = [h for h, _ in persona.candidates(HOST)]
    assert problems(generate(HOST, everything).hardware, HOST) == []


@pytest.mark.parametrize(
    "renderer",
    [
        "",
        "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)",
        "ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)",
    ],
)
def test_an_unknown_gpu_keeps_the_computers_own_values(renderer):
    host = replace(HOST, renderer=renderer, architecture="")
    assert generate(host).hardware == host


def test_a_gpu_missing_from_the_table_still_gets_ones_of_its_generation():
    unlisted = "ANGLE (Intel, Intel(R) X (0x00001234) Direct3D11 vs_5_0 ps_5_0, D3D11)"
    host = replace(HOST, renderer=unlisted)
    assert persona._seen_with(unlisted) == []
    made = generate(host).hardware
    assert made.renderer != unlisted
    assert problems(made, host) == []


@pytest.mark.parametrize("seed", ["abc", "G" * 32, "0" * 33])
def test_a_seed_that_could_not_be_loaded_again_is_refused(seed):
    with pytest.raises(ValueError, match="32"):
        generate(HOST, seed=seed)


def test_a_small_screen_is_never_exceeded():
    host = replace(HOST, width=1280, height=800)
    assert {(h.width, h.height) for h, _ in persona.candidates(host)} == {(1280, 800)}


def test_a_persona_survives_the_disk(tmp_path):
    made = generate(HOST)
    persona.save(made, tmp_path)
    assert persona.load(tmp_path) == made
    assert [p.name for p in tmp_path.iterdir()] == ["persona.json"]


def test_a_profile_without_a_persona_has_none(tmp_path):
    assert persona.load(tmp_path) is None


@pytest.mark.parametrize(
    "spoil",
    [
        lambda d: d.update(schema=2),
        lambda d: d.update(seed="../x"),
        lambda d: d.pop("hardware"),
        lambda d: d["hardware"].pop("cores"),
        lambda d: d["hardware"].update(cores="12"),
        lambda d: d["hardware"].update(memory=0),
        lambda d: d["hardware"].update(memory=8.5),
        lambda d: d["hardware"].update(cores=True),
        lambda d: d["hardware"].update(width=1919.5),
        lambda d: d["hardware"].update(scale=float("inf")),
        lambda d: d["hardware"].update(scale=float("nan")),
        lambda d: d["hardware"].update(renderer=5),
        lambda d: d["hardware"].update(architecture=None),
        lambda d: d.update(seed="0" * 32 + "\n"),
        lambda d: d["hardware"].update(extra=1),
    ],
)
def test_a_spoiled_file_is_an_error_and_not_the_real_computer(tmp_path, spoil):
    path = persona.save(generate(HOST), tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    spoil(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="not a persona"):
        persona.load(tmp_path)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="not a persona"):
        persona.load(tmp_path)


def test_the_table_holds_real_gpus_only():
    table = persona._table()
    for vendor, arch, renderer, cores, memory, weight in table["hardware"]:
        assert Hardware(renderer, arch, cores, memory, 1, 1, 1).vendor == vendor
        assert arch and cores >= 4 and memory in (4, 8) and weight > 0
