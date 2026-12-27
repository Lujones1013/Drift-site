"""Clean a fake messy scan and check the result. Run: python test_clean_scan.py [folder]"""
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pymeshlab as ml


def grid(func, nu, nv, keep=lambda u, v: True):
    pts = np.array([func(u, v) for u in np.linspace(0, 1, nu) for v in np.linspace(0, 1, nv)])
    faces = []
    for i in range(nu - 1):
        for j in range(nv - 1):
            if keep(i / nu, j / nv):
                a = i * nv + j
                faces += [[a, a + nv, a + 1], [a + 1, a + nv, a + nv + 1]]
    return pts, np.array(faces)


def messy_scan(path):
    """A 2000 mm curved panel on a floor, with noise, holes and floating junk."""
    rng = np.random.default_rng(1)

    def holes(u, v):
        small = (u - 0.35) ** 2 + (v - 0.5) ** 2 < 0.006 ** 2
        large = (u - 0.7) ** 2 + (v - 0.5) ** 2 < 0.12 ** 2
        return not (small or large)

    dome = lambda u, v: (2000 * (u - .5), 1000 * np.cos(np.pi * v), 40 + 500 * np.sin(np.pi * v) * (1 - (2 * u - 1) ** 4 * .5))
    parts = [grid(dome, 220, 160, holes)]
    parts.append(grid(lambda u, v: (3000 * (u - .5), 3000 * (v - .5), 0), 90, 90))
    for _ in range(12):
        at = rng.uniform((-900, -900, 700), (900, 900, 900))
        parts.append(grid(lambda u, v: at + np.array((30 * u, 30 * v, 5 * u)), 4, 4))
    vs, fs, n = [], [], 0
    for v, f in parts:
        vs.append(v + rng.normal(0, 0.4, v.shape)); fs.append(f + n); n += len(v)
    ms = ml.MeshSet(verbose=False)
    ms.add_mesh(ml.Mesh(np.vstack(vs), np.vstack(fs)))
    ms.save_current_mesh(str(path))


def run(*args):
    script = Path(__file__).with_name("clean_scan.py")
    return subprocess.run([sys.executable, str(script), *map(str, args)], capture_output=True, text=True)


def main(folder):
    raw = folder / "panel.stl"
    messy_scan(raw)
    digest = hashlib.sha256(raw.read_bytes()).hexdigest()

    first = run(raw, "--out", folder / "keep-floor")
    assert first.returncode == 0, first.stderr
    kept = json.loads((folder / "keep-floor/panel/report.json").read_text())
    assert kept["floor_found"] and not kept["floor_cut"]

    second = run(raw, folder / "missing.stl", "--out", folder / "out", "--cut-floor", "--faces", 30000)
    assert second.returncode == 1 and "missing.stl" in second.stderr, "a bad file must be reported"
    r = json.loads((folder / "out/panel/report.json").read_text())
    print(json.dumps(r, indent=2))
    assert r["floor_cut"] and r["after"]["pieces"] == 1, "floor and junk should be gone"
    assert r["after"]["open_holes"] == 2, "small hole filled, big hole and outer rim left open"
    assert r["after"]["faces"] <= 30100
    assert abs(r["size"][0] - 2000) < 10, "real size must not change"
    assert r["typical_shift"] < 1, "surface moved more than 1 mm"
    assert (folder / "out/panel/preview.png").stat().st_size > 10000
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == digest, "raw file changed"
    print("ok")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        Path(sys.argv[1]).mkdir(parents=True, exist_ok=True)
        main(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as d:
            main(Path(d))
