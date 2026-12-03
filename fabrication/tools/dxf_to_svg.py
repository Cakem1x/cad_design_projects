"""SVG files for laser cutting from the checked laser DXFs.

Each SVG holds exactly the cut contours of its DXF, nothing else:
  - one <path> per closed contour (outline or hole), no fill, hairline stroke in the cut colour
  - lines stay lines, arcs stay arcs (SVG `A`), circles become two arcs
  - no frame, text, guides, transforms or other elements
  - scale 1:1: width and height in mm, viewBox in mm, Y up in the DXF becomes Y down in the SVG
  - coordinates shifted so that the part bounding box starts at `MARGIN` (no line at the margin)

A file is converted only when `dxf_check.py` reports it OK (closed contours, no duplicates,
no branches). After writing, the SVG is read back and its segments compared with the DXF.

Stroke colour: black #000000 (neutral). Assign the cut operation to black on upload: by default
cutcraft reads black as area engraving and formulor as raster engraving (fabrication/providers/).
--provider writes the provider's cut colour instead: cutcraft #FF0000, formulor #0000FF.

Output: <dxf folder>/svg/<name>.svg, with --provider <dxf folder>/svg/<provider>/<name>.svg

Usage: python3 fabrication/tools/dxf_to_svg.py <project> [file.dxf ...] [--provider cutcraft|formulor]
"""
import argparse
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dxf_check as dc  # noqa: E402
from projcfg import Config  # noqa: E402

CUT_COLOUR = {"cutcraft": "#FF0000", "formulor": "#0000FF"}
NEUTRAL = "#000000"
STROKE = 0.01   # mm, hairline (formulor.md)
MARGIN = 1.0    # mm, empty border around the parts
DIGITS = 4      # decimals, as in the DXFs


def contours(segs):
    """Closed contours as ordered lists of (segment, reversed). dxf_check has proven them closed."""
    snap = dc.Snapper()
    ends, adj, result = {}, {}, []
    for i, s in enumerate(segs):
        if s["kind"] == "C":
            result.append([(i, False)])
            continue
        na, nb = snap.node(s["a"]), snap.node(s["b"])
        ends[i] = (na, nb)
        adj.setdefault(na, []).append(i)
        adj.setdefault(nb, []).append(i)
    used = set()
    for start in ends:
        if start in used:
            continue
        loop, seg, node = [], start, ends[start][0]
        while True:
            used.add(seg)
            na, nb = ends[seg]
            loop.append((seg, na != node))
            node = nb if na == node else na
            seg = next(e for e in adj[node] if e != seg)
            if seg == start:
                break
        result.append(loop)
    return result


def bbox(segs):
    pts = [p for s in segs for p in s["pts"]]
    for s in segs:
        if s["kind"] == "C":
            (cx, cy), r = s["c"], s["r"]
            pts += [(cx - r, cy - r), (cx + r, cy + r)]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def svg_text(segs, colour):
    # Origin on the DXF digit grid: each SVG coordinate is the DXF coordinate plus an exact offset.
    x0, y0, x1, y1 = (round(v, DIGITS) for v in bbox(segs))
    w, h = x1 - x0 + 2 * MARGIN, y1 - y0 + 2 * MARGIN

    def f(v):
        s = f"{v:.{DIGITS}f}".rstrip("0").rstrip(".")
        return "0" if s in ("-0", "") else s

    def pt(p):
        return f"{f(p[0] - x0 + MARGIN)},{f(y1 - p[1] + MARGIN)}"

    paths = []
    for loop in contours(segs):
        s0 = segs[loop[0][0]]
        if s0["kind"] == "C":
            (cx, cy), r = s0["c"], s0["r"]
            a, b = (cx + r, cy), (cx - r, cy)
            d = f"M{pt(a)}A{f(r)},{f(r)} 0 0 1 {pt(b)}A{f(r)},{f(r)} 0 0 1 {pt(a)}Z"
            paths.append(d)
            continue
        first = s0["b"] if loop[0][1] else s0["a"]
        d = [f"M{pt(first)}"]
        for k, (i, rev) in enumerate(loop):
            s = segs[i]
            end = s["a"] if rev else s["b"]
            last = k == len(loop) - 1
            if s["kind"] == "L":
                if not last:
                    d.append(f"L{pt(end)}")
            else:
                sweep_deg = (s["a1"] - s["a0"]) % 360.0
                large = 1 if sweep_deg > 180.0 else 0
                # DXF arcs run counter-clockwise (Y up); mirrored to Y down they run clockwise
                # on screen, which is the SVG positive-angle direction (sweep flag 1).
                sweep = 0 if rev else 1
                d.append(f"A{f(s['r'])},{f(s['r'])} 0 {large} {sweep} {pt(end)}")
        d.append("Z")
        paths.append("".join(d))
    body = "\n".join(f'<path d="{d}"/>' for d in paths)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{f(w)}mm" height="{f(h)}mm" '
        f'viewBox="0 0 {f(w)} {f(h)}">\n'
        f'<g fill="none" stroke="{colour}" stroke-width="{STROKE}">\n{body}\n</g>\n</svg>\n'
    ), len(paths), (w, h), (x0, y0, y1)


def read_back(text, origin):
    """Line segments [(p, q)] of the written SVG in DXF coordinates (paths with M, L, Z only).
    None when a path has arcs."""
    x0, _, y1 = origin
    keys = []
    for d in re.findall(r' d="([^"]+)"', text):
        if "A" in d:
            return None
        pts = [(float(a) + x0 - MARGIN, y1 + MARGIN - float(b)) for a, b in re.findall(r"(-?[\d.]+),(-?[\d.]+)", d)]
        for p, q in zip(pts, pts[1:] + pts[:1]):
            keys.append((p, q))
    return keys


def convert(path, cfg, bom, provider):
    rep = dc.check_file(path, cfg, bom)
    status = rep.status()
    name = os.path.basename(path)
    if status != dc.OK:
        print(f"{status:<12}{name}: not converted (run just <prefix>-check)")
        return False
    _, entities = dc.read_dxf(path)
    segs = dc.segments(entities, dc.Report(name))

    colour = CUT_COLOUR[provider] if provider else NEUTRAL
    text, n, (w, h), origin = svg_text(segs, colour)
    out_dir = os.path.join(os.path.dirname(path), "svg", *([provider] if provider else []))
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, os.path.splitext(name)[0] + ".svg")
    with open(out, "w") as fh:
        fh.write(text)
    back = read_back(text, origin)
    verdict = "OK"
    if back is not None:
        # Same node snap as dxf_check (TOL = 0.001 mm): lines shorter than TOL are merged.
        snap = dc.Snapper()
        want = {tuple(sorted((snap.node(s["a"]), snap.node(s["b"])))) for s in segs}
        got = {tuple(sorted((snap.node(p), snap.node(q)))) for p, q in back}
        if got != want or len(want) != len(segs):
            verdict = "FAILED"
    print(f"{verdict:<12}{os.path.relpath(out)}: {n} path(s), {len(segs)} segment(s), "
          f"{w:.1f} x {h:.1f} mm, stroke {colour}"
          + ("" if back is not None else " (arcs: read-back not compared)"))
    return verdict == "OK"


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("project")
    ap.add_argument("files", nargs="*")
    ap.add_argument("--provider", choices=sorted(CUT_COLOUR))
    args = ap.parse_args(argv)
    cfg = Config(args.project)
    bom = dc.bom_entries(cfg)
    files = [os.path.abspath(f) for f in args.files] or [
        p for p in dc.laser_files(cfg) if bom is None or os.path.basename(p) in bom]
    if not files:
        print("no laser DXFs: export them first")
        return 1
    results = [convert(p, cfg, bom, args.provider) for p in files]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
