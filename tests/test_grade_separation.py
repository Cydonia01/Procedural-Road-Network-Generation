"""Grade separation (stage C8)."""

from __future__ import annotations


import numpy as np
import pytest

from cli import main
from kadmos.generators.lsystem import LSystemGenerator, LSystemParams
from kadmos.geometry.grade_separation import (
    GradeSeparationParams,
    clearance_at,
    find_crossings,
    footprint_gap,
    separate,
)
from kadmos.graph.io import graph_to_dict, load_json, save_json
from kadmos.graph.model import Edge, Node, RoadGraph
from kadmos.maps.model import MapSet
from kadmos.opendrive.builder import OpenDriveBuilder
from kadmos.opendrive.hdmap import HdMapParams
from kadmos.validate.clearance import check_clearance
from kadmos.validate.continuity import check_continuity
from kadmos.validate.topology import check_topology
from tests.test_lsystem_maps import X, Y, population

PLAIN = HdMapParams(enabled=False)  # these tests build driving lanes only (HD maps on by default since B10)


def crossing_graph() -> RoadGraph:
    """A highway along x crossed by a street at x = -100 (no shared node), a side
    street joining the highway at x = 0 and an at-grade street further west."""
    g = RoadGraph(metadata={"name": "x"})
    pts = {1: (-600, 0), 2: (-300, 0), 3: (0, 0), 4: (300, 0), 5: (600, 0),
           10: (-100, -300), 11: (-100, -60), 12: (-100, 60), 13: (-100, 300), 20: (0, 250)}
    for n, (x, y) in pts.items():
        g.add_node(Node(n, float(x), float(y)))
    edges = [(1, 2, "highway"), (2, 3, "highway"), (3, 4, "highway"), (4, 5, "highway"),
             (10, 11, "street"), (11, 12, "street"), (12, 13, "street"), (3, 20, "street")]
    for k, (a, b, cls) in enumerate(edges, 1):
        g.add_edge(Edge(k, a, b, cls, *((2, 2) if cls == "highway" else (1, 1))))
    return g


def profile_grades(g: RoadGraph, eid: int) -> np.ndarray:
    d, z = g.edge_profile(eid)
    return np.abs(np.diff(z) / np.diff(d))


def test_find_crossings_puts_the_higher_class_on_top():
    (c,) = find_crossings(crossing_graph())
    assert (c.upper, c.lower) == (2, 6)  # highway edge 2-3 over street 11-12
    assert (c.x, c.y) == pytest.approx((-100.0, 0.0))
    assert c.d_upper == pytest.approx(200.0) and c.d_lower == pytest.approx(60.0)


def test_a_street_climbing_under_the_bridge_keeps_clearance_at_both_sides():
    """The street under the highway climbs 10 %: the raise is sized for its high side
    under the highway's far edge, not only for the centre-line crossing."""
    g = crossing_graph()
    for n, z in ((11, 0.0), (12, 12.0)):  # 12 m over the 120 m edge 11-12
        g.nodes[n].z = z
    (c,) = find_crossings(g)
    p = GradeSeparationParams()
    half = 3.5 * 2  # the highway's half width (2 + 2 lanes of 3.5 m) [m]
    assert footprint_gap(g, c, half, 3.0, p.clearance) == pytest.approx(6.0 + p.clearance + 0.1 * half, abs=0.05)
    out = separate(g, p)
    (c2,) = find_crossings(out)
    lower_high = float(np.interp(c2.d_lower + half, *out.edge_profile(c2.lower)))
    upper = float(np.interp(c2.d_upper, *out.edge_profile(c2.upper)))
    assert upper - lower_high >= p.clearance - 0.05


def test_separate_raises_the_upper_road_smoothly():
    p = GradeSeparationParams()
    g = separate(crossing_graph(), p)
    (c,) = find_crossings(g)
    assert clearance_at(g, c) == pytest.approx(p.clearance, abs=1e-3)
    for eid in (1, 2, 3):  # ramps on the highway stay within max_grade (smoothstep, sampled)
        assert profile_grades(g, eid).max() <= p.max_grade * 1.05
    assert g.edges[6].profile == [] and g.nodes[11].z == g.nodes[12].z == 0.0  # lower road untouched
    assert g.edges[2].bridges and g.edges[2].bridges[0][0] < 200.0 < g.edges[2].bridges[0][1]
    assert 0 < g.nodes[3].z < p.clearance  # on the ramp
    assert g.edges[8].profile and profile_grades(g, 8).max() <= p.max_grade * 1.05  # side street ramps down
    assert g.metadata["overpasses"][0]["upper"] == 2


def test_separate_without_crossings_changes_nothing():
    g = crossing_graph()
    del g.edges[5], g.edges[6], g.edges[7]
    out = separate(g)
    assert graph_to_dict(out) == graph_to_dict(g)


def test_overpass_builds_and_passes_clearance(tmp_path):
    g = crossing_graph()
    b = OpenDriveBuilder(hd=PLAIN)
    b.build(g)
    b.write(tmp_path / "flat.xodr")
    assert check_clearance(tmp_path / "flat.xodr")  # two roads at one height
    b = OpenDriveBuilder(hd=PLAIN)
    b.build(separate(g))
    b.write(tmp_path / "sep.xodr")
    assert check_clearance(tmp_path / "sep.xodr") == []
    assert check_topology(tmp_path / "sep.xodr") == [] and check_continuity(tmp_path / "sep.xodr") == []
    assert "<bridge" in (tmp_path / "sep.xodr").read_text()


def test_skewed_crossing_gets_a_wider_top():
    g = crossing_graph()
    g.nodes[10].x, g.nodes[13].x = -400.0, 200.0  # the street crosses at about 45 deg
    g.nodes[11].x, g.nodes[12].x = -160.0, -40.0
    g.nodes[20].y = -250.0  # the side street to the south, out of the street's way
    (c,) = find_crossings(g)
    assert c.sin < 0.9
    span = separate(g).edges[c.upper].bridges[0]
    straight = separate(crossing_graph()).edges[2].bridges[0]
    assert span[1] - span[0] > straight[1] - straight[0]


def test_invalid_params():
    with pytest.raises(ValueError):
        GradeSeparationParams(max_grade=0.0)


def test_cli_separate(tmp_path):
    save_json(crossing_graph(), tmp_path / "x.json")
    assert main(["separate", str(tmp_path / "x.json")]) == 0
    assert load_json(tmp_path / "x.separated.json").metadata["overpasses"]


# --- lsystem: freeways --------------------------------------------------------------------


BASE = {"extent": (1000.0, 600.0), "block_size": (100.0, 60.0), "start": (0.5, 0.5),
        "highway_length": 100.0, "highway_ray_length": 400.0}


def grow(**kw) -> RoadGraph:
    # A peak to the north-east: the highway runs diagonally across the street grid.
    peak = 2000.0 + 15000.0 * np.exp(-((X - 950.0) ** 2 + (Y - 550.0) ** 2) / 300.0 ** 2)
    return LSystemGenerator().generate(LSystemParams(**{**BASE, **kw}), 0, MapSet(population=population(peak)))


def test_separated_highways_have_crossings_and_no_access():
    # body_check off: here highways must cross the small street grid, which the body
    # check's spacing between highways thins out
    at_grade, separated = grow(), grow(highway_crossings="separated", body_check=False)
    assert find_crossings(at_grade) == []
    crossings = find_crossings(separated)
    assert crossings and all(separated.edges[c.upper].road_class == "highway" for c in crossings)
    # Highway nodes join only highways, apart from the seed point.
    seed = 1
    for n in separated.nodes:
        classes = {e.road_class for e in separated.incident_edges(n)}
        if "highway" in classes and n != seed:
            assert classes == {"highway"}
    g = separate(separated)
    assert all(clearance_at(g, c) >= GradeSeparationParams().clearance - 1e-3 for c in find_crossings(g))
    OpenDriveBuilder(hd=PLAIN).build(g)



def test_a_road_on_one_raised_line_ramps_to_a_node_another_crossing_raised():
    """A highway branch north from node 2 is the raised line of its own overpass (a street
    at y = 450) and ends at node 2, which the overpass at x = -250 raises: it ramps up to
    node 2 instead of meeting it with a step, and no grade exceeds max_grade."""
    g = RoadGraph(metadata={"name": "two lines"})
    pts = {1: (-600, 0), 2: (-300, 0), 3: (0, 0), 30: (-300, 300), 31: (-300, 700),
           10: (-250, -300), 11: (-250, -60), 12: (-250, 60), 13: (-250, 300),
           40: (-700, 450), 41: (-400, 450), 42: (-200, 450), 43: (0, 450)}
    for n, (x, y) in pts.items():
        g.add_node(Node(n, float(x), float(y)))
    edges = [(1, 2, "highway"), (2, 3, "highway"), (2, 30, "highway"), (30, 31, "highway"),
             (10, 11, "street"), (11, 12, "street"), (12, 13, "street"),
             (40, 41, "street"), (41, 42, "street"), (42, 43, "street")]
    for k, (a, b, cls) in enumerate(edges, 1):
        g.add_edge(Edge(k, a, b, cls, *((2, 2) if cls == "highway" else (1, 1))))
    p = GradeSeparationParams()
    out = separate(g, p)
    assert len(out.metadata["overpasses"]) == 2
    assert out.nodes[2].z > 3.0  # raised by the overpass 50 m away
    for eid in out.edges:
        assert profile_grades(out, eid).max() <= p.max_grade * 1.05, eid
