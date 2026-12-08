"""Lane counts by road class: only highways may have more than 2 driving lanes each way.

For every normal road (junction="-1"), every lane section and each side, the
driving lanes wider than WIDTH_EPS anywhere in the section are counted (turn
pockets are driving lanes; medians are not). More than MAX_LANES_OFF_HIGHWAY
is an error unless the section overlaps the stations of a highway edge of
that road: a road built from a chain of edges may continue an avenue as a
highway, and its lane adds and drops lie on the highway's stretch.

The road class comes from the builder's sidecar (edge_classes with
edge_s_range); without them the check is skipped (every road is written with
the OpenDRIVE type "town").
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, Union

from lxml import etree

from kadmos.graph.model import MAX_LANES_OFF_HIGHWAY

PathLike = Union[str, Path]
WIDTH_EPS = 0.01  # a lane narrower than this is not there [m]
S_EPS = 1e-6  # [m]


def _poly(rec: etree._Element, ds: float) -> float:
    a, b, c, d = (float(rec.get(k)) for k in ("a", "b", "c", "d"))
    return a + ds * (b + ds * (c + ds * d))


def max_width(lane: etree._Element, length: float) -> float:
    """Widest the lane gets over a section of the given length [m]: each width record
    sampled at its start, middle and end (the builder's tapers are monotonic cubics)."""
    records = lane.findall("width")
    widest = 0.0
    for k, rec in enumerate(records):
        s0 = float(rec.get("sOffset"))
        s1 = float(records[k + 1].get("sOffset")) if k + 1 < len(records) else length
        span = max(s1 - s0, 0.0)
        widest = max(widest, *(_poly(rec, t * span) for t in (0.0, 0.5, 1.0)))
    return widest


def _highway_ranges(sidecar: dict) -> dict[str, list[tuple[float, float]]]:
    """Road id -> station ranges of its highway edges."""
    classes = sidecar.get("edge_classes", {})
    out: dict[str, list[tuple[float, float]]] = {}
    for edge, (road, s0, s1) in sidecar.get("edge_s_range", {}).items():
        if classes.get(edge) == "highway":
            out.setdefault(str(road), []).append((float(s0), float(s1)))
    return out


def check_lane_counts_tree(tree: etree._ElementTree, sidecar: Optional[dict]) -> list[str]:
    """Return one error per side of a lane section of a non-highway road with more than
    MAX_LANES_OFF_HIGHWAY driving lanes; [] without the sidecar's road classes."""
    if not sidecar or "edge_classes" not in sidecar:
        return []
    highways = _highway_ranges(sidecar)
    errors: list[str] = []
    for road in tree.getroot().findall("road"):
        if road.get("junction", "-1") != "-1":
            continue
        rid = road.get("id")
        length = float(road.get("length"))
        sections = road.findall("lanes/laneSection")
        starts = [float(sec.get("s")) for sec in sections] + [length]
        for k, sec in enumerate(sections):
            a, b = starts[k], starts[k + 1]
            if any(lo < b - S_EPS and hi > a + S_EPS for lo, hi in highways.get(rid, [])):
                continue
            for side in ("right", "left"):
                driving = [lane.get("id") for lane in sec.findall(f"{side}/lane")
                           if lane.get("type") == "driving" and max_width(lane, b - a) > WIDTH_EPS]
                if len(driving) > MAX_LANES_OFF_HIGHWAY:
                    errors.append(f"road {rid} section s={a:.2f}: {len(driving)} driving lanes on the {side} "
                                  f"(lanes {', '.join(driving)}); only highways may have more than "
                                  f"{MAX_LANES_OFF_HIGHWAY} each way")
    return errors


def check_lane_counts(path: PathLike) -> list[str]:
    """check_lane_counts_tree on a written .xodr and its sidecar."""
    sidecar = Path(path).with_suffix(".roadmap.json")
    return check_lane_counts_tree(etree.parse(str(path)),
                                  json.loads(sidecar.read_text()) if sidecar.exists() else None)
