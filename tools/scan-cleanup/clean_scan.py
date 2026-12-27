#!/usr/bin/env python3
"""Clean raw 3D scans. The raw file is never changed.

    python clean_scan.py scans/raw/hood.stl --out scans/clean

For each scan this writes a folder with <name>_clean.stl, preview.png
(raw on top, cleaned below, new or moved surface in orange) and report.json.
Sizes are percentages of the scan's overall diagonal, so units don't matter.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pymeshlab as ml

FORMATS = {".stl", ".obj", ".ply"}
FLOOR_BAND = 0.004  # floor thickness, as a share of the diagonal
ORANGE_AT = 0.002  # highlight surface further than this from the raw scan


def areas_normals(v, f):
    cross = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    length = np.linalg.norm(cross, axis=1)
    return length / 2, cross / np.maximum(length, 1e-20)[:, None]


def diagonal(v):
    return float(np.linalg.norm(v.max(0) - v.min(0)))


def find_floor(v, f, rng):
    """Largest flat plane with the rest of the scan on one side of it, or None."""
    area, normals = areas_normals(v, f)
    if len(f) < 100 or area.sum() == 0:
        return None
    pick = rng.choice(len(f), min(len(f), 20000), p=area / area.sum())
    c, n = v[f[pick]].mean(1), normals[pick]
    band = FLOOR_BAND * diagonal(v)
    best = None
    for i in rng.choice(len(pick), min(len(pick), 400), replace=False):
        d = (c - c[i]) @ n[i]
        flat = (np.abs(d) < band) & (np.abs(n @ n[i]) > 0.95)
        share = flat.mean()
        if best is None or share > best[0]:
            best = (share, i, flat)
    _, i, flat = best
    centre = c[flat].mean(0)
    normal = np.linalg.svd(c[flat] - centre, full_matrices=False)[2][2]
    d = (c - centre) @ normal
    if np.median(d[~flat]) < 0 if (~flat).any() else False:
        normal, d = -normal, -d
    flat = (np.abs(d) < band) & (np.abs(n @ normal) > 0.95)
    share = float(flat.mean())
    above = float((d[~flat] > -band).mean()) if (~flat).any() else 0.0
    if share < 0.10 or above < 0.98:
        return None
    return {"share": share, "centre": centre, "normal": normal, "band": band}


def cut_floor(ms, floor):
    m = ms.current_mesh()
    v, f = m.vertex_matrix(), m.face_matrix()
    height = (v - floor["centre"]) @ floor["normal"]
    keep = (height[f] > floor["band"]).all(1)
    if not keep.any():
        raise ValueError("cutting the floor would remove the whole scan")
    ms.add_mesh(ml.Mesh(v, f[keep]), "work")
    ms.meshing_remove_unreferenced_vertices()


def sample(v, f, count, rng):
    area, normals = areas_normals(v, f)
    pick = rng.choice(len(f), count, p=area / area.sum())
    a, b = np.sqrt(rng.random(count)), rng.random(count)
    t = v[f[pick]]
    points = (1 - a)[:, None] * t[:, 0] + (a * (1 - b))[:, None] * t[:, 1] + (a * b)[:, None] * t[:, 2]
    return points, normals[pick]


def distance_to(ms, points, target_id):
    """Distance from each point to the surface of mesh target_id."""
    ms.add_mesh(ml.Mesh(points), "samples")
    ms.get_hausdorff_distance(sampledmesh=ms.current_mesh_id(), targetmesh=target_id,
                              samplevert=True, samplenum=len(points), maxdist=ml.PercentageValue(100))
    distance = np.array(ms.current_mesh().vertex_scalar_array())
    ms.delete_current_mesh()
    return distance


def draw(rows, box, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    views = [("angle", (-1, -1.4, 0.9)), ("front", (0, -1, 0)), ("side", (1, 0, 0)), ("top", (0, 0, 1))]
    fig, axes = plt.subplots(len(rows), len(views), figsize=(18, 4.6 * len(rows)))
    lo, hi = box
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    for r, (label, points, normals, hot) in enumerate(rows):
        for ax, (name, eye) in zip(axes[r], views):
            eye = np.array(eye, float) / np.linalg.norm(eye)
            right = np.cross((0, 1, 0) if abs(eye[2]) > 0.9 else (0, 0, 1), eye)
            right /= np.linalg.norm(right)
            up = np.cross(eye, right)
            frame = np.stack([corners @ right, corners @ up], 1)
            start, size = frame.min(0), np.ptp(frame, axis=0).max()
            width, height = np.maximum((np.ptp(frame, axis=0) / size * 380).astype(int), 20) + 1
            xy = ((np.stack([points @ right, points @ up], 1) - start) / size * 380).astype(int)
            order = np.argsort(points @ eye)  # nearest last, so it wins
            order = order[((xy >= 0) & (xy < (width, height))).all(1)[order]]
            light = 0.25 + 0.7 * np.abs(normals @ (eye * 0.8 + right * 0.4 + up * 0.45))
            colour = np.clip(light, 0, 1)[:, None] * np.where(hot[:, None], (1.0, 0.5, 0.05), (0.8, 0.85, 0.9))
            image = np.ones((height, width, 3))
            image[xy[order, 1], xy[order, 0]] = colour[order]
            ax.imshow(image, origin="lower")
            ax.set_title(f"{label} - {name}", fontsize=11)
            ax.axis("off")
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def topology(ms):
    t = ms.get_topological_measures()
    return {"faces": t["faces_number"], "pieces": t["connected_components_number"],
            "open_holes": t["number_holes"], "open_edges": t["boundary_edges"]}


def clean(path, out, args):
    rng = np.random.default_rng(0)
    ms = ml.MeshSet(verbose=False)
    ms.load_new_mesh(str(path))
    raw_id = ms.current_mesh_id()
    ms.meshing_remove_duplicate_vertices()
    ms.meshing_remove_duplicate_faces()
    ms.meshing_remove_null_faces()
    raw = ms.current_mesh()
    if raw.face_number() == 0:
        raise ValueError("no surface in this file (a point cloud needs meshing first)")
    raw_v, raw_f = raw.vertex_matrix(), raw.face_matrix()
    if not np.isfinite(raw_v).all():
        raise ValueError("file contains broken coordinates")
    before, warnings = topology(ms), []

    floor = find_floor(raw_v, raw_f, rng)
    if args.cut_floor and floor:
        cut_floor(ms, floor)
        warnings.append("Floor was cut: check the bottom of the part is still there.")
    else:
        ms.add_mesh(ml.Mesh(raw_v, raw_f), "work")
        if args.cut_floor:
            warnings.append("--cut-floor was set but no floor was found.")
        elif floor:
            warnings.append("Possible floor found. If the preview shows one, run again with --cut-floor.")

    area_before = areas_normals(ms.current_mesh().vertex_matrix(), ms.current_mesh().face_matrix())[0].sum()
    ms.meshing_repair_non_manifold_edges()
    ms.meshing_repair_non_manifold_vertices()
    ms.meshing_remove_connected_component_by_diameter(mincomponentdiag=ml.PercentageValue(args.island))
    m = ms.current_mesh()
    if m.face_number() == 0:
        raise ValueError("nothing left after removing loose bits; lower --island")
    lost = 1 - areas_normals(m.vertex_matrix(), m.face_matrix())[0].sum() / area_before
    if lost > 0.03:
        warnings.append(f"Loose bits removed were {lost:.0%} of the surface: check no real part is missing.")

    v, f = m.vertex_matrix(), m.face_matrix()
    size = diagonal(v)
    edge = float(np.median(np.linalg.norm(v[f[:, 0]] - v[f[:, 1]], axis=1)))
    if args.max_hole > 0:
        # MeshLab limits holes by edge count, so turn a rim length into edges
        ms.meshing_close_holes(maxholesize=max(3, int(args.max_hole / 100 * size / edge)), newfaceselected=False)
    ms.set_selection_none()  # with a selection, the steps below would only touch that part
    if args.smooth > 0:
        ms.apply_coord_taubin_smoothing(stepsmoothnum=args.smooth, selected=False)
    if ms.current_mesh().face_number() > args.faces:
        ms.meshing_decimation_quadric_edge_collapse(targetfacenum=args.faces, preservenormal=True,
                                                    preserveboundary=True, preservetopology=True, selected=False)
    ms.meshing_remove_unreferenced_vertices()

    after, clean_id = topology(ms), ms.current_mesh_id()
    v, f = ms.current_mesh().vertex_matrix(), ms.current_mesh().face_matrix()
    out.mkdir(parents=True, exist_ok=True)
    result = out / f"{path.stem}_clean.stl"
    ms.save_current_mesh(str(result), binary=True)

    points, normals = sample(v, f, 400_000, rng)
    distance = distance_to(ms, points, raw_id)
    hot = distance > ORANGE_AT * size
    raw_points, raw_normals = sample(raw_v, raw_f, 400_000, rng)
    pad = 0.08 * (v.max(0) - v.min(0)) + 0.01 * size
    draw([("raw", raw_points, raw_normals, np.zeros(len(raw_points), bool)), ("cleaned", points, normals, hot)],
         (v.min(0) - pad, v.max(0) + pad), out / "preview.png")

    new_share, typical = float(hot.mean()), float(np.median(distance) / size)
    if after["faces"] > args.faces * 1.05:
        warnings.append(f"Could only reduce to {after['faces']} triangles.")
    if new_share > 0.02:
        warnings.append(f"{new_share:.0%} of the surface is new or moved (orange): check its shape.")
    if typical > 0.001:
        warnings.append("Smoothing moved the whole surface a lot: lower --smooth.")
    if after["open_holes"]:
        warnings.append(f"{after['open_holes']} opening(s) left. Normal for a panel or shell, but it won't print as a solid.")
    report = {
        "source": str(path), "output": str(result), "before": before, "after": after,
        "size": [round(float(x), 3) for x in v.max(0) - v.min(0)],
        "floor_found": bool(floor), "floor_cut": bool(floor and args.cut_floor),
        "new_or_moved_surface_pct": round(new_share * 100, 2),
        "typical_shift": round(typical * size, 5), "largest_shift": round(float(distance.max()), 4),
        "settings": {k: getattr(args, k) for k in ("max_hole", "island", "smooth", "faces", "cut_floor")},
        "warnings": warnings,
    }
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("scans", nargs="+", type=Path, help="STL, OBJ or PLY files")
    p.add_argument("--out", type=Path, required=True, help="folder for the results")
    p.add_argument("--max-hole", type=float, default=5, help="fill holes with a rim up to this %% of size (default 5, 0 = off)")
    p.add_argument("--island", type=float, default=5, help="remove loose bits smaller than this %% of size (default 5)")
    p.add_argument("--smooth", type=int, default=3, help="smoothing passes (default 3, 0 = off)")
    p.add_argument("--faces", type=int, default=500_000, help="reduce to about this many triangles (default 500000)")
    p.add_argument("--cut-floor", action="store_true", help="remove the scanned floor, if one is found")
    args = p.parse_args()

    failed, seen = 0, set()
    for path in args.scans:
        try:
            if path.suffix.lower() not in FORMATS:
                raise ValueError(f"unsupported type, use {', '.join(sorted(FORMATS))}")
            if not path.is_file():
                raise ValueError("file not found")
            if path.stem in seen:
                raise ValueError("another scan in this run has the same name")
            seen.add(path.stem)
            report = clean(path, args.out / path.stem, args)
        except Exception as e:
            failed += 1
            print(f"FAILED {path}: {e}", file=sys.stderr)
            continue
        print(json.dumps(report, indent=2))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
