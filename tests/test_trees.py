"""Trees on the green land of the .glb (kadmos.scene.trees): models, forest and park,
placement clear of obstacles, instanced nodes, and the export around them."""

from __future__ import annotations

import numpy as np
import pytest
import shapely

from kadmos.maps.terrain import LAND, TERRAIN_COLORS, VEGETATION
from kadmos.scene.export import scene_nodes
from kadmos.scene.gltf import Primitive, accessor_array, read_glb, write_glb
from kadmos.scene.osgt import IndexedMesh
from kadmos.scene.trees import (
    FOREST_FLOOR,
    TREE_KINDS,
    TreeParams,
    forest_region,
    split_forest,
    tree_model,
    tree_nodes,
    tree_sites,
)


def grid(x0: float, x1: float, y0: float, y1: float, step: float = 10.0, material: str = "ground_vegetation",
         slope: float = 0.1) -> Primitive:
    """A flat grid of triangles over the rectangle, z = slope * x."""
    xs, ys = np.arange(x0, x1 + 1e-9, step), np.arange(y0, y1 + 1e-9, step)
    gx, gy = np.meshgrid(xs, ys)
    pos = np.column_stack([gx.ravel(), gy.ravel(), slope * gx.ravel()])
    nx = len(xs)
    tris = []
    for j in range(len(ys) - 1):
        for i in range(nx - 1):
            a, b, c, d = j * nx + i, j * nx + i + 1, (j + 1) * nx + i + 1, (j + 1) * nx + i
            tris += [(a, b, c), (a, c, d)]
    nrm = np.tile([0.0, 0.0, 1.0], (len(pos), 1))
    return Primitive(material, pos, nrm, np.array(tris, np.uint32).ravel(), pos[:, :2].copy())


@pytest.mark.parametrize("kind", TREE_KINDS)
def test_tree_models_are_closed_up_and_small(kind):
    prims = tree_model(kind)
    assert {p.material for p in prims} <= {"tree_bark", "tree_leaves", "tree_leaves_dark", "tree_needles"}
    tris = sum(len(p.indices) // 3 for p in prims)
    assert 50 <= tris <= 420
    for p in prims:
        assert p.indices.max() < len(p.positions)
        np.testing.assert_allclose(np.linalg.norm(p.normals, axis=1), 1.0, atol=1e-9)
    pos = np.vstack([p.positions for p in prims])
    assert pos[:, 2].min() >= -0.31 and 2.0 < pos[:, 2].max() < 12.0
    assert np.abs(pos[:, :2]).max() < 4.0  # around the trunk at the origin
    with pytest.raises(ValueError):
        tree_model("palm")


def test_big_patches_are_forest_small_ones_park():
    veg = [grid(0, 300, 0, 300), grid(500, 550, 0, 50)]
    forest = forest_region(veg, TreeParams(forest_area=20000.0, forest_edge=10.0))
    assert forest.area == pytest.approx(280 * 280, rel=0.01)
    assert shapely.contains_xy(forest, 150, 150) and not shapely.contains_xy(forest, 5, 150)
    assert not shapely.contains_xy(forest, 525, 25)
    parts = split_forest(veg[0], forest)
    assert [p.material for p in parts] == ["ground_vegetation", FOREST_FLOOR]
    assert sum(len(p.indices) for p in parts) == len(veg[0].indices)
    assert split_forest(veg[1], forest)[0].material == "ground_vegetation"


def test_sites_stand_on_the_ground_clear_of_obstacles():
    veg = [grid(0, 300, 0, 300), grid(500, 700, 0, 200)]
    road = grid(140, 160, -10, 310, step=20.0, material="lane_driving", slope=0.0)
    params = TreeParams(forest_spacing=7.0, park_spacing=16.0, forest_area=50000.0, clearance=4.0)
    forest = forest_region(veg, params)
    sites, in_forest = tree_sites(veg, [road], forest, params, np.random.default_rng(0))
    np.testing.assert_allclose(sites[:, 2], 0.1 * sites[:, 0], atol=1e-9)  # on the sloped ground
    assert not np.any((sites[:, 0] > 136) & (sites[:, 0] < 164) & (sites[:, 1] < 300))  # road and clearance
    dense = in_forest.sum() / forest.area
    park = (~in_forest & (sites[:, 0] > 500)).sum() / (200 * 200)
    assert dense == pytest.approx(1 / 49, rel=0.15) and park == pytest.approx(1 / 256, rel=0.3)
    again, _ = tree_sites(veg, [road], forest, params, np.random.default_rng(0))
    np.testing.assert_array_equal(sites, again)
    few, _ = tree_sites(veg, [road], forest, TreeParams(max_trees=10), np.random.default_rng(0))
    assert len(few) == 10


def test_tree_nodes_are_instanced_per_kind():
    veg = [grid(0, 300, 0, 300)]
    nodes, materials = tree_nodes(veg, [], TreeParams(seed=3))
    assert {n.name for n in nodes} <= {f"trees_{k}" for k in TREE_KINDS} and "trees_conifer" in {n.name for n in nodes}
    total = sum(len(n.instances.positions) for n in nodes)
    assert total > 1000 and all(len(n.instances.yaws) == len(n.instances.scales) for n in nodes)
    assert {m.name for m in materials} == {p.material for n in nodes for p in n.primitives}
    assert tree_nodes(veg, [], TreeParams(enabled=False)) == ([], [])


def test_instances_are_written_with_ext_mesh_gpu_instancing(tmp_path):
    veg = [grid(0, 100, 0, 100)]
    nodes, materials = tree_nodes(veg, [], TreeParams(forest_area=1e9, seed=1))
    path = tmp_path / "t.glb"
    origin = write_glb(path, [*nodes], materials, origin=np.array([50.0, 50.0, 0.0]))
    doc, blob = read_glb(path)
    assert "EXT_mesh_gpu_instancing" in doc["extensionsUsed"]
    for node, gl in zip(nodes, doc["nodes"]):
        attrs = gl["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
        moved = accessor_array(doc, blob, attrs["TRANSLATION"])
        expect = node.instances.positions - origin
        np.testing.assert_allclose(moved, np.column_stack([expect[:, 0], expect[:, 2], -expect[:, 1]]), atol=1e-3)
        turn = accessor_array(doc, blob, attrs["ROTATION"])
        np.testing.assert_allclose(turn[:, 1], np.sin(node.instances.yaws / 2), atol=1e-6)
        assert len(accessor_array(doc, blob, attrs["SCALE"])) == len(moved)
        pos = accessor_array(doc, blob, doc["meshes"][gl["mesh"]]["primitives"][0]["attributes"]["POSITION"])
        assert np.abs(pos[:, [0, 2]]).max() < 4.0  # the model in its own frame


def test_export_puts_trees_on_the_vegetation():
    land, veg = TERRAIN_COLORS[LAND], TERRAIN_COLORS[VEGETATION]
    g = grid(0, 300, 0, 300)
    colors = [veg if x < 250 else land for x, _, _ in g.positions]
    mesh = IndexedMesh("ground", [tuple(p) for p in g.positions], [tuple(n) for n in g.normals],
                       [tuple(c) for c in colors], [int(i) for i in g.indices])
    nodes, materials = scene_nodes(None, [mesh], trees=TreeParams(forest_area=20000.0, seed=2))
    names = {n.name for n in nodes}
    assert any(n.startswith("trees_") for n in names)
    assert FOREST_FLOOR in {p.material for n in nodes if n.name == "ground" for p in n.primitives}
    assert {"tree_bark", FOREST_FLOOR} <= {m.name for m in materials}
    trees = np.vstack([n.instances.positions for n in nodes if n.instances is not None])
    assert trees[:, 0].max() < 250  # not on land
    plain, _ = scene_nodes(None, [mesh])
    assert not any(n.name.startswith("trees_") for n in plain)
