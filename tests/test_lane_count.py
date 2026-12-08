"""Lane counts by road class (kadmos/validate/lane_count.py): only highways get more than
2 driving lanes each way, turn pockets included."""

from __future__ import annotations

import dataclasses
import json

import pytest
from lxml import etree

from kadmos.generators.transforms.interchange import InterchangeParams
from kadmos.graph.model import Edge, Node, RoadGraph
from kadmos.opendrive.builder import OpenDriveBuilder
from kadmos.opendrive.hdmap import HdMapParams
from kadmos.validate.lane_count import (
    check_lane_counts,
    check_lane_counts_tree,
    max_width,
)

HD = HdMapParams(enabled=True)
AVENUE_POCKETS = dataclasses.replace(HD, turn_lanes=dataclasses.replace(HD.turn_lanes,
                                                                       pocket_classes=("avenue", "highway")))


def _cross(cls: str, lanes: int, arm: float = 200.0) -> RoadGraph:
    g = RoadGraph()
    for nid, (x, y) in {1: (0.0, 0.0), 2: (-arm, 0.0), 3: (arm, 0.0), 4: (0.0, arm), 5: (0.0, -arm)}.items():
        g.add_node(Node(nid, x, y))
    for eid, (a, b) in enumerate(((2, 1), (1, 3), (1, 4), (5, 1)), 1):
        g.add_edge(Edge(eid, a, b, cls, lanes, lanes, speed_limit=13.9))
    return g


def _build(graph: RoadGraph, tmp_path, hd: HdMapParams = HD):
    path = tmp_path / "net.xodr"
    b = OpenDriveBuilder(hd=hd)
    b.build(graph)
    b.write(path)
    return path, json.loads(path.with_suffix(".roadmap.json").read_text())


def test_sidecar_has_edge_classes(tmp_path):
    _, sidecar = _build(_cross("avenue", 2), tmp_path)
    assert sidecar["edge_classes"] == {"1": "avenue", "2": "avenue", "3": "avenue", "4": "avenue"}


def test_avenue_approaches_get_no_pockets_by_default(tmp_path):
    path, sidecar = _build(_cross("avenue", 2), tmp_path)
    assert not any(u["pockets"] for u in sidecar["lane_use"])
    assert check_lane_counts(path) == []


def test_a_pocket_beside_two_avenue_lanes_is_caught(tmp_path):
    path, sidecar = _build(_cross("avenue", 2), tmp_path, AVENUE_POCKETS)
    assert any(u["pockets"] for u in sidecar["lane_use"])
    errors = check_lane_counts(path)
    assert errors and all("3 driving lanes" in e and "only highways" in e for e in errors)
    # every approach with a pocket: one side of one section each
    assert len({e.split(" section")[0] for e in errors}) == 4


@pytest.mark.parametrize("hd", [HD, HdMapParams(enabled=False)])
def test_three_lane_avenue_is_caught_with_or_without_hd(tmp_path, hd):
    path, _ = _build(_cross("avenue", 3), tmp_path, hd)
    errors = check_lane_counts(path)
    assert {e.split(" on the ")[1].split(" ")[0] for e in errors} == {"right", "left"}


def test_highways_keep_three_lanes_and_pockets(tmp_path):
    path, sidecar = _build(_cross("highway", 3, arm=300.0), tmp_path)
    assert any(u["pockets"] for u in sidecar["lane_use"])  # 4 driving lanes on the approach
    assert check_lane_counts(path) == []


def test_avenue_continuing_as_a_highway(tmp_path):
    """One chain road: a 2 + 2 avenue that becomes a 3 + 3 highway at a two-road node.
    The lane add lies on the highway's stretch, so the road passes; the same road
    with the highway edge tagged avenue does not."""
    g = RoadGraph()
    for nid, x in ((1, 0.0), (2, 300.0), (3, 600.0)):
        g.add_node(Node(nid, x, 0.0))
    g.add_edge(Edge(1, 1, 2, "avenue", 2, 2, speed_limit=13.9))
    g.add_edge(Edge(2, 2, 3, "highway", 3, 3, speed_limit=13.9))
    path, sidecar = _build(g, tmp_path)
    assert sidecar["edge_to_road"]["1"] == sidecar["edge_to_road"]["2"]
    assert check_lane_counts(path) == []
    tree = etree.parse(str(path))
    sidecar["edge_classes"]["2"] = "avenue"
    assert check_lane_counts_tree(tree, sidecar)


def test_skipped_without_the_sidecar_classes(tmp_path):
    path, sidecar = _build(_cross("avenue", 3), tmp_path)
    tree = etree.parse(str(path))
    assert check_lane_counts_tree(tree, None) == []
    del sidecar["edge_classes"]
    assert check_lane_counts_tree(tree, sidecar) == []


def test_max_width_sees_a_taper():
    lane = etree.fromstring('<lane id="-1" type="driving"><width sOffset="0" a="0" b="0" c="0.02625" d="-0.000875"/>'
                            '<width sOffset="20" a="3.5" b="0" c="0" d="0"/></lane>')
    assert max_width(lane, 30.0) == pytest.approx(3.5)
    zero = etree.fromstring('<lane id="-1" type="driving"><width sOffset="0" a="0" b="0" c="0" d="0"/></lane>')
    assert max_width(zero, 50.0) == 0.0


def test_build_and_validate_reports_it(tmp_path):
    from cli import build_and_validate

    errors, _ = build_and_validate(_cross("avenue", 3), tmp_path / "net.xodr", 2.0, None)
    assert any("only highways" in e for e in errors)
    errors, _ = build_and_validate(_cross("avenue", 2), tmp_path / "ok.xodr", 2.0, None)
    assert not any("only highways" in e for e in errors)


def test_interchange_cross_lanes_at_most_two():
    with pytest.raises(ValueError, match="only highways"):
        InterchangeParams(cross_lanes=(3, 3))
    InterchangeParams(cross_lanes=(2, 2))
