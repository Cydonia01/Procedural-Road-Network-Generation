"""Cars in the .glb: the lane graph of an .xodr, routes, keyframes, the glTF animation."""

from __future__ import annotations

import numpy as np
import pytest
from lxml import etree

from cli import main
from kadmos.graph.io import load_json
from kadmos.opendrive.builder import OpenDriveBuilder
from kadmos.opendrive.hdmap import HdMapParams
from kadmos.scene.gltf import Keyframes, Material, Node, Primitive, accessor_array, read_glb, write_glb
from kadmos.scene.traffic import (
    TrafficParams,
    direction,
    lane_centre,
    lane_graph,
    prune,
    quaternions,
    road_speed,
    traffic_nodes,
)
from tests.grids import small_grid


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A 3 x 3 grid (closed blocks, so cars can keep driving), HD maps on."""
    path = tmp_path_factory.mktemp("traffic") / "net.xodr"
    b = OpenDriveBuilder(hd=HdMapParams(enabled=True))
    b.build(small_grid(3, 3))
    b.write(path)
    return path, etree.parse(str(path)).getroot()


def test_a_lone_junction_leaves_no_room_to_drive(tmp_path):
    # every arm ends: all lanes lead to dead ends and are cut off, so no car is placed
    b = OpenDriveBuilder(hd=HdMapParams(enabled=True))
    b.build(load_json("tests/fixtures/4way_avenue_x_street.json"))
    b.write(tmp_path / "x.xodr")
    root = etree.parse(str(tmp_path / "x.xodr")).getroot()
    g = lane_graph(root)
    assert g.lanes and not any(g.next.values())
    assert traffic_nodes(root, TrafficParams(cars=2)) == ([], [])


def _rotate(q: np.ndarray, v: np.ndarray) -> np.ndarray:
    x, y, z, w = q
    u = np.array([x, y, z])
    return v + 2 * w * np.cross(u, v) + 2 * np.cross(u, np.cross(u, v))


def test_quaternions_turn_and_tilt_the_car():
    q = quaternions(np.array([np.pi / 2]), np.array([0.0]))[0]
    # z-up yaw 90 deg: forward (+x) points to +y, which is glTF's -z
    np.testing.assert_allclose(_rotate(q, np.array([1.0, 0, 0])), [0, 0, -1], atol=1e-12)
    q = quaternions(np.array([0.0]), np.array([0.1]))[0]
    assert _rotate(q, np.array([1.0, 0, 0]))[1] == pytest.approx(np.sin(0.1))  # nose up: glTF +y
    qs = quaternions(np.linspace(0, 6 * np.pi, 200), np.zeros(200))
    assert np.all(np.sum(qs[1:] * qs[:-1], axis=1) > 0)  # one hemisphere: short-way interpolation
    np.testing.assert_allclose(np.linalg.norm(qs, axis=1), 1.0)


def test_prune_cuts_lanes_that_lead_only_to_dead_ends():
    nxt = {"a": ["b", "c"], "b": ["d"], "c": ["a"], "d": [], "e": ["d"]}
    dead = prune(nxt)
    assert dead == {"b", "d", "e"} and nxt["a"] == ["c"] and nxt["c"] == ["a"]


def test_road_speed_units():
    road = etree.fromstring('<road><type s="0" type="town"><speed max="50" unit="km/h"/></type></road>')
    assert road_speed(road, 9.0) == pytest.approx(50 / 3.6)
    assert road_speed(etree.fromstring("<road/>"), 9.0) == 9.0


def test_lane_graph_follows_the_xodr_links(built):
    _, root = built
    g = lane_graph(root)
    assert g.lanes and all(lane.get("type") == "driving" for lane in g.lanes.values())
    for key, options in g.next.items():
        for to in options:
            # a lane's end meets the next lane's start (no jump between lanes)
            a, b = lane_centre(g, key, 2.0), lane_centre(g, to, 2.0)
            assert np.linalg.norm(a[-1] - b[0]) < 0.5, (key, to)
    # every approach lane into the junction has a way through it
    into = [k for k in g.next if k[0] not in g.junction_roads and any(o[0] in g.junction_roads for o in g.next[k])]
    assert into and all(g.next[k] for k in into)
    assert direction(-1) == 1 and direction(2) == -1


def test_cars_drive_continuously_and_deterministically(built):
    _, root = built
    params = TrafficParams(cars=3, duration=20.0, spacing=10.0, rate=10.0, seed=4)
    nodes, materials = traffic_nodes(root, params)
    assert len(nodes) == 3 and {m.name for m in materials} >= {"car_glass", "car_tyre"}
    fastest = max(lane_graph(root).speed.values())
    for n in nodes:
        m = n.motion
        assert np.all(np.diff(m.times) > 0) and m.times[-1] == pytest.approx(20.0)
        step = np.linalg.norm(np.diff(m.positions, axis=0), axis=1)
        assert step.max() <= fastest / params.rate + 0.05  # no jumps
        np.testing.assert_allclose(np.linalg.norm(m.rotations, axis=1), 1.0, atol=1e-6)
    again, _ = traffic_nodes(root, params)
    for a, b in zip(nodes, again):
        np.testing.assert_array_equal(a.motion.positions, b.motion.positions)
    other, _ = traffic_nodes(root, TrafficParams(cars=3, duration=20.0, spacing=10.0, seed=5))
    assert any(not np.array_equal(a.motion.positions, b.motion.positions) for a, b in zip(nodes, other))
    assert traffic_nodes(root, TrafficParams(cars=0)) == ([], [])


def test_moving_nodes_are_animated_in_their_own_frame(tmp_path):
    tri = Primitive("m", np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]), np.tile([0, 0, 1.0], (3, 1)),
                    np.arange(3, dtype=np.uint32))
    still = Primitive("m", np.array([[100.0, 200, 10], [110, 200, 10], [100, 210, 10]]),
                      np.tile([0, 0, 1.0], (3, 1)), np.arange(3, dtype=np.uint32))
    motion = Keyframes(np.array([0.0, 1.0]), np.array([[500.0, 600, 0], [510, 600, 0]]),
                       quaternions(np.zeros(2), np.zeros(2)))
    path = tmp_path / "a.glb"
    origin = write_glb(path, [Node("ground", [still]), Node("car", [tri], motion)], [Material("m")])
    np.testing.assert_allclose(origin, [105, 205, 10])  # from the still node only
    doc, blob = read_glb(path)
    car = doc["nodes"][1]
    np.testing.assert_allclose(car["translation"], [395.0, -10.0, -395.0])  # (x, z, -y) - origin
    local = accessor_array(doc, blob, doc["meshes"][1]["primitives"][0]["attributes"]["POSITION"])
    np.testing.assert_allclose(local[1], [1, 0, 0])  # not shifted by the origin
    (anim,) = doc["animations"]
    assert {c["target"]["path"] for c in anim["channels"]} == {"translation", "rotation"}
    times = doc["accessors"][anim["samplers"][0]["input"]]
    assert times["min"] == [0.0] and times["max"] == [1.0]


def test_export_gltf_with_cars(built, tmp_path):
    path, _ = built
    out = tmp_path / "net.glb"
    assert main(["--no-history", "export-gltf", str(path), "--cars", "2", "-o", str(out)]) == 0
    doc, _ = read_glb(out)
    assert [n["name"] for n in doc["nodes"] if n["name"].startswith("car_")] == ["car_000", "car_001"]
    assert len(doc["animations"][0]["channels"]) == 4
