"""Trees on the green land of the Blender scene (.glb): low-poly models of our own,
placed on the ground's vegetation (the terrain map's parks and forest).

- **Forest and park.** The vegetation triangles of the ground (kadmos.scene.export
  ground_parts) are merged into patches. A patch of at least ``forest_area`` is
  forest; its interior, ``forest_edge`` in from its border, gets dense trees and
  the forest floor (material ground_forest). Everything else is park: trees at
  ``park_spacing``.
- **Placement.** A jittered grid at ``forest_spacing`` (seeded), kept where it
  falls on vegetation, thinned in parks to their spacing, and kept at least
  ``clearance`` from roads, junctions, structures and buildings (their
  triangles seen from above). Each tree stands on the ground (height from the
  triangle under it), turned and scaled at random. At most ``max_trees``.
- **Models.** TREE_KINDS: a few low-poly shapes (trunk, crowns of slightly
  irregular spheres or stacked cones), 70-420 triangles each, in their own
  frame (z-up, origin at the foot of the trunk). Forests are mostly conifers,
  parks broadleaf trees. One node per kind holds all its trees
  (EXT_mesh_gpu_instancing): Blender makes them objects sharing one mesh.

Presentation only: nothing here reads or changes the .xodr. Deterministic for a
seed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

from kadmos.config import DEFAULTS, section
from kadmos.scene.gltf import Instances, Material, Node, Primitive

log = logging.getLogger(__name__)

_D = section(DEFAULTS, "trees")
RGB = tuple[float, float, float]
FOREST_FLOOR = "ground_forest"
FOREST_TINT: RGB = (0.72, 0.78, 0.68)  # untextured forest floor: the vegetation colours, darker
TREE_MATERIALS: dict[str, tuple[RGB, float]] = {  # name -> colour, roughness
    "tree_bark": ((0.33, 0.25, 0.18), 0.95),
    "tree_leaves": ((0.30, 0.50, 0.18), 0.8),
    "tree_leaves_dark": ((0.20, 0.38, 0.14), 0.8),
    "tree_needles": ((0.12, 0.28, 0.14), 0.85),
}
# kind -> (share in forests, share in parks, scale range)
KIND_SHARES: dict[str, tuple[float, float, tuple[float, float]]] = {
    "conifer": (0.55, 0.1, (0.9, 1.4)),
    "broadleaf": (0.3, 0.45, (0.8, 1.3)),
    "oval": (0.15, 0.3, (0.8, 1.2)),
    "small": (0.0, 0.15, (0.8, 1.2)),
}


@dataclass(frozen=True)
class TreeParams:
    enabled: bool = _D["enabled"]  # trees on the vegetation of the ground
    forest_spacing: float = _D["forest_spacing"]  # distance between forest trees [m]
    park_spacing: float = _D["park_spacing"]  # distance between park trees [m]
    forest_area: float = _D["forest_area"]  # vegetation patches this big are forest [m^2]
    forest_edge: float = _D["forest_edge"]  # forest: this far inside the patch [m]
    clearance: float = _D["clearance"]  # trunks this far from roads, structures, buildings [m]
    max_trees: int = _D["max_trees"]  # at most this many (a seeded subset)
    seed: int = field(default=DEFAULTS["seed"])

    def __post_init__(self) -> None:
        if self.forest_spacing <= 0 or self.park_spacing < self.forest_spacing or self.forest_area < 0 \
                or self.forest_edge < 0 or self.clearance < 0 or self.max_trees < 0:
            raise ValueError("trees need forest_spacing > 0, park_spacing >= forest_spacing and the rest >= 0")


# --- models --------------------------------------------------------------------------------

def _icosphere(subdivisions: int) -> tuple[np.ndarray, np.ndarray]:
    """Unit sphere: vertices (n, 3) and triangles (m, 3), counter-clockwise from outside."""
    t = (1 + 5 ** 0.5) / 2
    v = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t),
         (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    f = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2),
         (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5), (2, 4, 11),
         (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    verts = [np.array(p, float) / np.linalg.norm(p) for p in v]
    faces = f
    for _ in range(subdivisions):
        mid: dict[tuple[int, int], int] = {}

        def middle(a: int, b: int, mid: dict[tuple[int, int], int] = mid) -> int:
            key = (min(a, b), max(a, b))
            if key not in mid:
                p = verts[a] + verts[b]
                verts.append(p / np.linalg.norm(p))
                mid[key] = len(verts) - 1
            return mid[key]

        new = []
        for a, b, c in faces:
            ab, bc, ca = middle(a, b), middle(b, c), middle(c, a)
            new += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        faces = new
    return np.array(verts), np.array(faces, np.uint32)


def _blob(centre: tuple[float, float, float], radii: tuple[float, float, float], bumps: float,
          seed: int, detail: int = 2) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A crown: an ellipsoid (an icosphere of detail subdivisions: 80 or 320 triangles) with
    its radius varied by up to bumps (a fixed pattern per seed); positions, normals,
    triangles."""
    unit, faces = _icosphere(detail)
    rng = np.random.default_rng(seed)
    r = 1.0 + bumps * (rng.random(len(unit)) - 0.5) * 2
    pos = unit * r[:, None] * np.asarray(radii) + np.asarray(centre)
    nrm = unit / np.asarray(radii)
    return pos, nrm / np.linalg.norm(nrm, axis=1)[:, None], faces


def _cone(z0: float, z1: float, radius: float, sides: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A cone from a ring of radius at z0 up to a point at z1, with its base."""
    a = np.linspace(0, 2 * np.pi, sides, endpoint=False)
    ring = np.column_stack([radius * np.cos(a), radius * np.sin(a), np.full(sides, z0)])
    slope = radius / (z1 - z0)
    side_n = np.column_stack([np.cos(a), np.sin(a), np.full(sides, slope)])
    side_n /= np.linalg.norm(side_n, axis=1)[:, None]
    apex = np.repeat([[0.0, 0.0, z1]], sides, axis=0)
    pos = np.vstack([ring, apex, ring, [[0.0, 0.0, z0]]])
    nrm = np.vstack([side_n, side_n, np.repeat([[0.0, 0.0, -1.0]], sides + 1, axis=0)])
    k = np.arange(sides)
    nxt = (k + 1) % sides
    side = np.column_stack([k, nxt, sides + k])
    base = np.column_stack([np.full(sides, 3 * sides), 2 * sides + nxt, 2 * sides + k])
    return pos, nrm, np.vstack([side, base]).astype(np.uint32)


def _trunk(radius: float, height: float, sides: int = 6) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """An open prism from the ground up to height (slightly into the crown)."""
    a = np.linspace(0, 2 * np.pi, sides, endpoint=False)
    ring = np.column_stack([np.cos(a), np.sin(a), np.zeros(sides)])
    pos = np.vstack([ring * [radius, radius, 0], ring * [0.7 * radius, 0.7 * radius, 0] + [0, 0, height]])
    pos[:sides, 2] = -0.3  # into the ground on slopes
    nrm = np.vstack([ring, ring])
    k = np.arange(sides)
    nxt = (k + 1) % sides
    tris = np.vstack([np.column_stack([k, nxt, sides + nxt]), np.column_stack([k, sides + nxt, sides + k])])
    return pos, nrm, tris.astype(np.uint32)


def _join(parts: list[tuple[np.ndarray, np.ndarray, np.ndarray]], material: str) -> Primitive:
    pos, nrm, tris, n = [], [], [], 0
    for p, q, t in parts:
        pos.append(p)
        nrm.append(q)
        tris.append(t + n)
        n += len(p)
    return Primitive(material, np.vstack(pos), np.vstack(nrm), np.concatenate(tris).ravel().astype(np.uint32))


def tree_model(kind: str) -> list[Primitive]:
    """A tree of a kind (TREE_KINDS) in its own frame: z-up, origin at the foot of the trunk."""
    if kind == "conifer":
        return [_join([_trunk(0.22, 2.0)], "tree_bark"),
                _join([_cone(1.2, 5.6, 2.4, 9), _cone(3.0, 7.6, 1.9, 9), _cone(4.9, 9.6, 1.3, 9)], "tree_needles")]
    if kind == "broadleaf":
        return [_join([_trunk(0.22, 3.6)], "tree_bark"),
                _join([_blob((0.0, 0.0, 5.4), (2.7, 2.7, 2.3), 0.12, 1),
                       _blob((0.9, 0.6, 6.6), (1.6, 1.6, 1.4), 0.12, 2, detail=1)], "tree_leaves")]
    if kind == "oval":
        return [_join([_trunk(0.18, 4.0)], "tree_bark"),
                _join([_blob((0.0, 0.0, 6.2), (1.6, 1.6, 3.1), 0.1, 3)], "tree_leaves_dark")]
    if kind == "small":
        return [_join([_trunk(0.12, 1.8)], "tree_bark"),
                _join([_blob((0.0, 0.0, 2.6), (1.4, 1.4, 1.2), 0.15, 4, detail=1)], "tree_leaves")]
    raise ValueError(f"unknown tree kind {kind!r}")


TREE_KINDS = tuple(KIND_SHARES)


# --- forest and placement --------------------------------------------------------------------

def _cross(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """z of the cross product of 2D vectors (rows)."""
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def _triangles(prims: list[Primitive]) -> np.ndarray:
    """All triangles of the primitives, (m, 3, 3)."""
    tris = [p.positions[np.asarray(p.indices, np.int64).reshape(-1, 3)] for p in prims if len(p.indices) >= 3]
    return np.concatenate(tris) if tris else np.zeros((0, 3, 3))


def _footprints(tris: np.ndarray) -> np.ndarray:
    """The triangles seen from above as shapely polygons; edge-on ones (walls) left out."""
    if not len(tris):
        return np.array([], dtype=object)
    xy = tris[:, :, :2]
    area = np.abs(_cross(xy[:, 1] - xy[:, 0], xy[:, 2] - xy[:, 0]))
    return shapely.polygons(xy[area > 1e-6])


def forest_region(vegetation: list[Primitive], params: TreeParams) -> BaseGeometry:
    """The forest: the interior (forest_edge in) of the vegetation patches of at least
    forest_area [m^2]."""
    polys = _footprints(_triangles(vegetation))
    if not len(polys):
        return shapely.Polygon()
    patches = shapely.union_all(shapely.buffer(polys, 0.01))
    parts = getattr(patches, "geoms", [patches])
    big = [p.buffer(-params.forest_edge) for p in parts if p.area >= params.forest_area]
    return shapely.union_all([b for b in big if not b.is_empty]) if big else shapely.Polygon()


def split_forest(prim: Primitive, forest: BaseGeometry) -> list[Primitive]:
    """The vegetation primitive split into the forest floor (triangles whose centre is in
    the forest) and the rest."""
    tri = np.asarray(prim.indices, np.int64).reshape(-1, 3)
    if forest.is_empty or not len(tri):
        return [prim]
    centre = prim.positions[tri].mean(axis=1)
    inside = shapely.contains_xy(forest, centre[:, 0], centre[:, 1])
    out = []
    for name, mask in ((prim.material, ~inside), (FOREST_FLOOR, inside)):
        if not mask.any():
            continue
        used, inv = np.unique(tri[mask], return_inverse=True)
        out.append(Primitive(name, prim.positions[used], prim.normals[used], inv.astype(np.uint32).ravel(),
                             None if prim.uvs is None else prim.uvs[used],
                             None if prim.colors is None else prim.colors[used]))
    return out


def tree_sites(vegetation: list[Primitive], obstacles: list[Primitive], forest: BaseGeometry,
               params: TreeParams, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """Where trees stand: points (n, 3) on the vegetation, and whether each is in the forest."""
    tris = _triangles(vegetation)
    if not len(tris):
        return np.zeros((0, 3)), np.zeros(0, bool)
    lo, hi = tris[:, :, :2].reshape(-1, 2).min(axis=0), tris[:, :, :2].reshape(-1, 2).max(axis=0)
    s = params.forest_spacing
    gx, gy = np.meshgrid(np.arange(lo[0], hi[0], s), np.arange(lo[1], hi[1], s))
    pts = np.column_stack([gx.ravel(), gy.ravel()]) + rng.random((gx.size, 2)) * s  # jittered grid
    xy = tris[:, :, :2]
    area = _cross(xy[:, 1] - xy[:, 0], xy[:, 2] - xy[:, 0])
    keep = np.abs(area) > 1e-6
    tris, xy, area = tris[keep], xy[keep], area[keep]
    tree = shapely.STRtree(shapely.polygons(xy))
    which_pt, which_tri = tree.query(shapely.points(pts), predicate="within")
    which_pt, first = np.unique(which_pt, return_index=True)  # one triangle per point
    which_tri = which_tri[first]
    p = pts[which_pt]
    a, b, c = (xy[which_tri, k] for k in range(3))
    w1 = _cross(p - a, c - a) / area[which_tri]  # barycentric weights of b and c
    w2 = _cross(b - a, p - a) / area[which_tri]
    z =(tris[which_tri, 0, 2] * (1 - w1 - w2) + tris[which_tri, 1, 2] * w1 + tris[which_tri, 2, 2] * w2)
    sites = np.column_stack([p, z])
    in_forest = shapely.contains_xy(forest, p[:, 0], p[:, 1]) if not forest.is_empty else np.zeros(len(p), bool)
    thin = rng.random(len(p)) < (params.forest_spacing / params.park_spacing) ** 2
    keep = in_forest | thin
    sites, in_forest = sites[keep], in_forest[keep]
    blockers = _footprints(_triangles(obstacles))
    if len(blockers) and len(sites):
        near = shapely.STRtree(blockers).query(shapely.points(sites[:, :2]), predicate="dwithin",
                                               distance=params.clearance)[0]
        free = np.ones(len(sites), bool)
        free[near] = False
        sites, in_forest = sites[free], in_forest[free]
    if len(sites) > params.max_trees:
        pick = np.sort(rng.choice(len(sites), params.max_trees, replace=False))
        sites, in_forest = sites[pick], in_forest[pick]
    return sites, in_forest


def tree_nodes(vegetation: list[Primitive], obstacles: list[Primitive], params: TreeParams = TreeParams(),
               forest: Optional[BaseGeometry] = None) -> tuple[list[Node], list[Material]]:
    """Trees on the vegetation primitives, clear of the obstacle primitives: one node per
    kind (trees_<kind>, instanced), and their materials."""
    if not params.enabled:
        return [], []
    forest = forest_region(vegetation, params) if forest is None else forest
    rng = np.random.default_rng(params.seed)
    sites, in_forest = tree_sites(vegetation, obstacles, forest, params, rng)
    if not len(sites):
        return [], []
    shares = np.array([[KIND_SHARES[k][0] for k in TREE_KINDS], [KIND_SHARES[k][1] for k in TREE_KINDS]])
    shares /= shares.sum(axis=1, keepdims=True)
    u = rng.random(len(sites))
    kind = np.where(in_forest, np.searchsorted(np.cumsum(shares[0]), u, side="right"),
                    np.searchsorted(np.cumsum(shares[1]), u, side="right")).clip(0, len(TREE_KINDS) - 1)
    yaw = rng.random(len(sites)) * 2 * np.pi
    jitter = rng.random(len(sites))
    nodes = []
    for k, name in enumerate(TREE_KINDS):
        mask = kind == k
        if not mask.any():
            continue
        lo, hi = KIND_SHARES[name][2]
        nodes.append(Node(f"trees_{name}", tree_model(name),
                          instances=Instances(sites[mask], yaw[mask], lo + (hi - lo) * jitter[mask])))
    used = {p.material for n in nodes for p in n.primitives}
    materials = [Material(m, c, r) for m, (c, r) in TREE_MATERIALS.items() if m in used]
    log.info("trees: %d (%d in forest, %.0f ha of forest), %s", len(sites), int(in_forest.sum()),
             forest.area / 1e4, ", ".join(f"{n.name[6:]} {len(n.instances.positions)}" for n in nodes))
    return nodes, materials
