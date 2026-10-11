"""Golden-output regression for the 4-deck mixer: renders deterministic scenarios (keylock
on/off, tempo, EQ / filter moves, every Mixer FX, scratch, loops, sync lock, cue buses)
and compares them to outputs recorded from the pre-optimisation implementation
(tests/data/audio_golden.npz, regenerated only on purpose when the sound is meant to
change). Optimisations must not change what is heard: tolerance is far below audibility
(float32 rounding / scipy cascade ordering only)."""
from pathlib import Path

import numpy as np
import pytest

import _audio_scenarios as scn

GOLDEN = np.load(Path(__file__).parent / "data" / "audio_golden.npz")
CASES = sorted({("_".join(k.split("_")[:-2]), int(k.split("_")[-2])) for k in GOLDEN.files})

ATOL = 2e-5       # about -94 dBFS


@pytest.mark.parametrize("name,block", CASES)
def test_output_matches_recorded_reference(name, block):
    blocks = 16 if block == 512 else 24
    master, cue_a, cue_b = scn.render(name, block, blocks)
    for got, key in ((master, "m"), (cue_a, "a"), (cue_b, "b")):
        ref = GOLDEN[f"{name}_{block}_{key}"]
        assert got.shape == ref.shape
        err = float(np.max(np.abs(got - ref)))
        assert err < ATOL, f"{name}@{block} {key}: max deviation {err:.2e}"
