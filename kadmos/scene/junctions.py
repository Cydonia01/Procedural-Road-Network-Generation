"""Junction surface in the scene (stage R5): the parts of a junction no lane covers.

The OpenDRIVE builder finds them (holes in the union of a junction's lanes,
OpenDriveBuilder.fill_areas, listed in the sidecar as "junction_fills") and
writes them as <object type="patch">, which is the junction surface in the
.xodr. esmini draws every outline object in one plain olive grey whatever its
type or fillType (tried), lighter than its textured lanes, so a junction
looked patched. The scene draws the same areas a little above the patches
(``fill_lift``), grown by ``fill_grow`` to close the gap the simplified
outline leaves at the lane edges, in the colour of esmini's asphalt texture
(mean of resources/models/asphalt.jpg): seen with the scene, the patches are
hidden. Nothing in the simulation reads them.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Union

import numpy as np
import shapely
from shapely.geometry import Polygon

from kadmos.config import DEFAULTS, section
from kadmos.scene.osgt import Mesh

log = logging.getLogger(__name__)

_D = section(DEFAULTS, "scene")
Outline = list[tuple[float, float, float]]


@dataclass(frozen=True)
class SceneParams:
    junction_fill: bool = _D["junction_fill"]  # draw the junction surface no lane covers
    asphalt_color: tuple[float, float, float] = _D["asphalt_color"]  # RGB in [0, 1]
    fill_lift: float = _D["fill_lift"]  # the fill sits this far above the junction plane, over the patches [m]
    fill_grow: float = _D["fill_grow"]  # ... and reaches this far over the lane edges [m]

    def __post_init__(self) -> None:
        if self.fill_lift < 0 or self.fill_grow < 0 or not all(0.0 <= c <= 1.0 for c in self.asphalt_color):
            raise ValueError("need fill_lift, fill_grow >= 0 and asphalt_color in [0, 1]")


def read_fills(sidecar: Union[str, Path]) -> list[Outline]:
    """The junction fill outlines of a sidecar (.roadmap.json); [] without any."""
    data = json.loads(Path(sidecar).read_text())
    return [[tuple(p) for p in f["outline"]] for f in data.get("junction_fills", [])]


def junction_fill_mesh(fills: list[Outline], params: SceneParams = SceneParams()) -> Mesh:
    """Triangles covering each outline (constrained Delaunay), heights from its corners
    (all on the junction plane, so linear in x and y), facing up."""
    tris, normals = [], []
    for outline in fills:
        if len(outline) < 3:
            continue
        xy = np.array([(x, y) for x, y, _ in outline])
        z = np.array([p[2] for p in outline]) + params.fill_lift
        poly = Polygon(xy)
        if not poly.is_valid:
            poly = poly.buffer(0)
            if poly.is_empty or poly.geom_type != "Polygon":
                continue
        if params.fill_grow > 0:  # the simplified outline may stop short of the lane edges
            grown = poly.buffer(params.fill_grow, join_style="mitre")
            poly = grown if grown.geom_type == "Polygon" else poly
        # The plane through the corners (least squares; exact for a planar outline).
        a = np.column_stack([xy, np.ones(len(xy))])
        coef = np.linalg.lstsq(a, z, rcond=None)[0]
        for tri in shapely.constrained_delaunay_triangles(poly).geoms:
            pts = list(tri.exterior.coords)[:3]
            if Polygon(pts).area < 1e-6:
                continue
            if shapely.is_ccw(tri.exterior) is False:
                pts = pts[::-1]
            corners = tuple((float(x), float(y), float(coef[0] * x + coef[1] * y + coef[2])) for x, y in pts)
            (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = corners
            n = np.cross([x1 - x0, y1 - y0, z1 - z0], [x2 - x0, y2 - y0, z2 - z0])
            n = n / (np.linalg.norm(n) or 1.0)
            if n[2] < 0:  # face up
                corners, n = corners[::-1], -n
            tris.append(corners)
            normals.append(tuple(float(v) for v in n))
    log.info("junction fill: %d areas, %d triangles", len(fills), len(tris))
    return Mesh("junction_fill", tris, normals, tuple(params.asphalt_color), lit=False)
