"""Beat-grid accuracy on the synthetic set in tests/_grid_corpus.py.

    python tools/grid_benchmark.py [--check] [--old] [--json out.json]

--check uses the held-out tracks (other seeds / tempos / pickups) instead of the set the
thresholds were chosen on; --old measures detect_bpm_and_grid() alone (the analysis
before bar lines and the octave were decided). Per track: BPM (right = within 0.5 %,
2x = a double / half tempo), the grid's distance from the true beats (median and 90th
percentile, ms), the share of true bar starts that fall on a bar line, and the time."""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import _grid_corpus as gc  # noqa: E402
from moum_deck.audio import analysis  # noqa: E402


def evaluate(grid, truth):
    ratio = grid.bpm / truth["bpm"]
    row = dict(bpm=grid.bpm, bpm_ok=abs(ratio - 1) <= 0.005,
               octave=any(abs(ratio - r) <= 0.01 * r for r in (2.0, 0.5, 1.5, 2 / 3)),
               err_med=None, err_p90=None, bars=0.0)
    if row["bpm_ok"]:
        p, f = grid.beat_period_sec, grid.first_beat_sec
        b = truth["beats"]
        err = np.abs(b - (f + np.round((b - f) / p) * p)) * 1000
        n = np.round((truth["downbeats"] - f) / p).astype(int)
        row.update(err_med=float(np.median(err)), err_p90=float(np.percentile(err, 90)),
                   bars=float(np.mean(n % 4 == 0)) if n.size else 0.0)
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--old", action="store_true")
    ap.add_argument("--genres", action="store_true", help="the genre cases of the bar-phase / octave rules")
    ap.add_argument("--json")
    a = ap.parse_args()
    fn = analysis.detect_bpm_and_grid if a.old else analysis.analyse_beat_grid
    rows = []
    for make in (gc.GENRES if a.genres else gc.CHECK if a.check else gc.TRACKS):
        x, sr, truth = make()
        t0 = time.perf_counter()
        grid = fn(x, sr)
        row = evaluate(grid, truth)
        row.update(name=truth["name"], true_bpm=truth["bpm"], drift=truth["drift"],
                   sec=time.perf_counter() - t0, dur=len(x) / sr)
        rows.append(row)
        verdict = "ok" if row["bpm_ok"] else ("2x" if row["octave"] else "NG")
        err = "-" if row["err_med"] is None else f"{row['err_med']:.1f}/{row['err_p90']:.1f}"
        print(f"{truth['name'][:40]:40s} {grid.bpm:8.3f} {verdict:2s}  ずれ(中央/90%) {err:>11s} ms  "
              f"小節線 {row['bars']:.2f}  {row['sec']:.2f}s", flush=True)
    ok = [r for r in rows if r["bpm_ok"]]
    print(f"BPM {len(ok)}/{len(rows)}（倍・半分 {sum(r['octave'] for r in rows)}）, "
          f"1拍目 {sum(r['bars'] >= 0.75 for r in rows)}/{len(rows)}, "
          f"ずれ中央値 {np.median([r['err_med'] for r in ok]):.1f} ms, "
          f"解析 {sum(r['sec'] for r in rows):.1f} s / 音 {sum(r['dur'] for r in rows):.0f} s")
    if a.json:
        Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
