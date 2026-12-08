"""Road hierarchy from strokes (stage R1): strokes, ranking, lanes constant along a road."""

from __future__ import annotations

import math

import pytest

from kadmos.generators.hierarchy import (
    ARTERIAL,
    COLLECTOR,
    LOCAL,
    HierarchyParams,
    Level,
    assign_hierarchy,
    strokes,
)
from kadmos.generators.lsystem import LSystemGenerator, LSystemParams
from kadmos.graph.model import Edge, Node, RoadGraph
from tests.grids import SPACING, small_grid
from tests.shared import grown

LEVELS = {ARTERIAL: Level("avenue", (2, 2), 13.9), COLLECTOR: Level("avenue", (1, 1), 12.5),
          LOCAL: Level("street", (1, 1), 11.1)}


def graph(nodes: dict[int, tuple[float, float]], edges: list[tuple[int, int]]) -> RoadGraph:
    g = RoadGraph()
    for n, (x, y) in nodes.items():
        g.add_node(Node(n, x, y))
    for k, (a, b) in enumerate(edges, 1):
        g.add_edge(Edge(k, a, b, "street", 1, 1))
    return g


def test_t_junction_through_road_is_one_stroke():
    # 1 - 2 - 3 straight, 2 - 4 the stem.
    g = graph({1: (0, 0), 2: (100, 0), 3: (200, 0), 4: (100, 100)}, [(1, 2), (2, 3), (2, 4)])
    assert strokes(g, g.edges, math.radians(35)) == [[1, 2], [3]]


def test_bend_at_a_two_road_node_stays_one_stroke():
    g = graph({1: (0, 0), 2: (100, 0), 3: (100, 100)}, [(1, 2), (2, 3)])  # 90 deg bend
    assert strokes(g, g.edges, math.radians(35)) == [[1, 2]]


def test_crossing_pairs_straightest_arms():
    # Slightly skewed crossing: 1-2-3 nearly straight, 4-2-5 nearly straight.
    g = graph({1: (0, 0), 2: (100, 0), 3: (200, 10), 4: (100, 100), 5: (110, -100)},
              [(1, 2), (2, 3), (4, 2), (2, 5)])
    assert strokes(g, g.edges, math.radians(35)) == [[1, 2], [3, 4]]


def test_main_road_of_a_grid_becomes_arterial():
    # A long road through the middle of a ladder carries the most shortest paths.
    nodes = {k: (100.0 * k, 0.0) for k in range(9)}
    nodes |= {10 + k: (100.0 * k, 80.0) for k in range(2, 7, 2)}
    edges = [(k, k + 1) for k in range(8)] + [(k, 10 + k) for k in range(2, 7, 2)]
    g = graph(nodes, edges)
    levels = assign_hierarchy(g, HierarchyParams(LEVELS, arterial_share=0.5, collector_share=0.0), 0)
    assert all(levels[k] == ARTERIAL for k in range(1, 9))  # the long road
    assert all(g.edges[k].road_class == "avenue" and g.edges[k].total_lanes == 4 for k in range(1, 9))
    assert all(levels[k] == LOCAL and g.edges[k].road_class == "street" for k in range(9, 12))


def test_levels_set_lane_widths():
    # Collectors keep the arterial lane width; local roads are narrower.
    nodes = {k: (100.0 * k, 0.0) for k in range(9)}
    nodes |= {10 + k: (100.0 * k, 80.0) for k in range(2, 7, 2)}
    g = graph(nodes, [(k, k + 1) for k in range(8)] + [(k, 10 + k) for k in range(2, 7, 2)])
    levels = {ARTERIAL: Level("avenue", (2, 2), 13.9, 3.5), COLLECTOR: Level("avenue", (1, 1), 12.5, 3.5),
              LOCAL: Level("street", (1, 1), 11.1, 3.0)}
    assigned = assign_hierarchy(g, HierarchyParams(levels, arterial_share=0.5, collector_share=0.0), 0)
    assert all(g.edges[k].lane_width == levels[lv].lane_width for k, lv in assigned.items())
    assert {lv for lv in assigned.values()} == {ARTERIAL, LOCAL}


def test_fixed_edges_keep_their_class():
    g = graph({1: (0, 0), 2: (100, 0), 3: (200, 0)}, [(1, 2), (2, 3)])
    g.edges[1].road_class, g.edges[1].lanes_forward = "highway", 2
    levels = assign_hierarchy(g, HierarchyParams(LEVELS, arterial_share=1.0, collector_share=0.0), 0, fixed={1})
    assert 1 not in levels and g.edges[1].road_class == "highway" and g.edges[1].lanes_forward == 2


def test_asymmetric_lanes_follow_the_stroke():
    # Edges of one road drawn in alternating directions: forward lanes must still line up.
    g = graph({1: (0, 0), 2: (100, 0), 3: (200, 0), 4: (300, 0)}, [(1, 2), (3, 2), (3, 4)])
    levels = {**LEVELS, ARTERIAL: Level("avenue", (2, 1), 13.9)}
    assign_hierarchy(g, HierarchyParams(levels, arterial_share=1.0, collector_share=0.0), 0)
    e1, e2, e3 = g.edges[1], g.edges[2], g.edges[3]
    assert (e1.lanes_forward, e1.lanes_backward) == (2, 1)
    assert (e2.lanes_forward, e2.lanes_backward) == (1, 2)  # drawn 3 -> 2, against the road
    assert (e3.lanes_forward, e3.lanes_backward) == (2, 1)


def test_one_way_edges_keep_direction():
    g = graph({1: (0, 0), 2: (100, 0)}, [(1, 2)])
    g.edges[1].lanes_forward, g.edges[1].lanes_backward = 0, 2
    assign_hierarchy(g, HierarchyParams(LEVELS, arterial_share=1.0, collector_share=0.0), 0)
    assert (g.edges[1].lanes_forward, g.edges[1].lanes_backward) == (0, 4)


def _two_road_changes(g: RoadGraph) -> int:
    changes = 0
    for n in g.nodes:
        es = g.incident_edges(n)
        if len(es) == 2:
            a, b = es
            changes += a.road_class != b.road_class or a.total_lanes != b.total_lanes
    return changes


@pytest.mark.parametrize("preset, seed", [("organic_town", 1), ("paris", 0), ("city", 2)])
def test_no_lane_change_at_two_road_nodes(preset, seed):
    g = LSystemGenerator().generate(LSystemParams.preset(preset), seed)
    assert _two_road_changes(g) == 0
    classes = {e.road_class for e in g.edges.values()}
    assert classes == {"avenue", "street"}


def test_shares_of_the_length():
    p = LSystemParams.preset("organic_town")
    g = LSystemGenerator().generate(p, 1)
    total = sum(g.edge_length(e) for e in g.edges)
    arterial = sum(g.edge_length(k) for k, e in g.edges.items() if e.road_class == "avenue" and e.total_lanes == 4)
    # Whole strokes: the arterial share overshoots by at most one stroke.
    assert p.arterial_share * total * 0.8 <= arterial <= (p.arterial_share + 0.15) * total


def test_alternating_lines_stay_one_way_under_strokes():
    g = small_grid(4, 5, oneway_pattern=("alternating", "alternating"), major_lanes=(2, 0))
    for e in g.edges.values():
        a, b = g.nodes[e.from_node], g.nodes[e.to_node]
        assert e.lanes_backward == 0
        if abs(b.x - a.x) < 1e-6:  # along y: line i runs north iff i is even
            assert (b.y > a.y) == (round(a.x / SPACING[0]) % 2 == 0)
        else:
            assert (b.x > a.x) == (round(a.y / SPACING[1]) % 2 == 0)


def test_deterministic():
    p = LSystemParams.preset("paris")
    a, b = LSystemGenerator().generate(p, 3), LSystemGenerator().generate(p, 3)
    assert a == b


def test_road_straight_on_from_a_highway_is_arterial():
    # Highway 1 - 2 ends at junction 2; 2 - 3 runs straight on, 2 - 4 and 2 - 5 cross.
    g = graph({1: (-300, 0), 2: (0, 0), 3: (300, 0), 4: (0, 300), 5: (0, -300)},
              [(1, 2), (2, 3), (2, 4), (4, 5)])
    g.edges[1].road_class = "highway"
    del g.edges[4]
    g.add_edge(Edge(4, 2, 5, "street", 1, 1))
    levels = assign_hierarchy(g, HierarchyParams(LEVELS, arterial_share=0.0, collector_share=0.0), 0, fixed={1})
    assert levels[2] == ARTERIAL and g.edges[2].road_class == "avenue"
    assert levels[3] == LOCAL and levels[4] == LOCAL  # the cross road stays local


def test_highway_going_on_straight_promotes_nothing():
    # Highway 1 - 2 - 3 runs straight through 2; a street 2 - 4 leaves 20 deg off it.
    a = math.radians(20)
    g = graph({1: (-300, 0), 2: (0, 0), 3: (300, 0), 4: (300 * math.cos(a), 300 * math.sin(a))},
              [(1, 2), (2, 3), (2, 4)])
    g.edges[1].road_class = g.edges[2].road_class = "highway"
    levels = assign_hierarchy(g, HierarchyParams(LEVELS, arterial_share=0.0, collector_share=0.0), 0, fixed={1, 2})
    assert levels[3] == LOCAL


def test_road_meeting_a_highway_end_at_a_bend_is_arterial():
    # Highway 1 - 2 ends at 2, where only a street 2 - 3 goes on, 90 deg off.
    g = graph({1: (-300, 0), 2: (0, 0), 3: (0, 300), 4: (300, 300), 5: (0, 600)},
              [(1, 2), (2, 3), (3, 4), (3, 5)])
    g.edges[1].road_class = "highway"
    g.edges[1].lanes_forward = g.edges[1].lanes_backward = 2
    levels = assign_hierarchy(g, HierarchyParams(LEVELS, arterial_share=0.0, collector_share=0.0), 0, fixed={1})
    assert levels[2] == ARTERIAL and g.edges[2].total_lanes == 4  # no lane jump at the bend


# --- lanes from demand (NF1) ----------------------------------------------------------------

BUSY = {**LEVELS, ARTERIAL: Level("avenue", (2, 2), 13.9, busy_lanes=(3, 3))}


def _ladder() -> RoadGraph:
    """Two equal 600 m roads (edges 1-6 at y = 0, 7-12 at y = 200) joined by two rungs."""
    nodes = {k: (100.0 * k, 0.0) for k in range(7)} | {10 + k: (100.0 * k, 200.0) for k in range(7)}
    edges = [(k, k + 1) for k in range(6)] + [(10 + k, 11 + k) for k in range(6)] + [(2, 12), (4, 14)]
    return graph(nodes, edges)


def _lanes(g: RoadGraph, edges) -> set[tuple[int, int]]:
    return {(g.edges[e].lanes_forward, g.edges[e].lanes_backward) for e in edges}


BOTTOM, TOP = range(1, 7), range(7, 13)


@pytest.mark.parametrize("busy_share, density, busy_road", [
    (0.0, None, None),  # off: one lane tuple per level
    (0.5, None, BOTTOM),  # equal betweenness: the tie goes to the lower edge ids
    (0.5, {e: 5000.0 if e in TOP else 1000.0 for e in range(1, 15)}, TOP),  # density decides
    (1.0, None, "both"),
])
def test_busiest_strokes_get_busy_lanes(busy_share, density, busy_road):
    g = _ladder()
    params = HierarchyParams(BUSY, arterial_share=0.75, collector_share=0.0, samples=0, busy_share=busy_share)
    levels = assign_hierarchy(g, params, 0, density=density)
    assert all(levels[e] == ARTERIAL for e in (*BOTTOM, *TOP))
    for road in (BOTTOM, TOP):
        busy = busy_road == "both" or busy_road == road
        assert _lanes(g, road) == {(3, 3) if busy else (2, 2)}
    assert _lanes(g, (13, 14)) == {(1, 1)}  # local rungs: no busy lanes at that level


def test_one_way_edges_of_a_busy_stroke_keep_the_level_lanes():
    g = _ladder()
    g.edges[3].lanes_forward, g.edges[3].lanes_backward = 1, 0
    assign_hierarchy(g, HierarchyParams(BUSY, arterial_share=0.75, collector_share=0.0, samples=0,
                                        busy_share=0.5), 0)
    assert _lanes(g, [3]) == {(4, 0)}
    assert _lanes(g, [1, 2, 4, 5, 6]) == {(3, 3)}


def test_lsystem_demand_lanes_on_maps():
    """On the city's maps, busy collectors have 2 + 2 lanes and no avenue more than 2 + 2;
    lanes still change only where strokes meet; off leaves the network as it was."""
    g = grown("city", 1, maps=True, demand_lanes=True)
    lanes = {(e.road_class, e.lanes_forward, e.lanes_backward) for e in g.edges.values()}
    assert {("avenue", 2, 2), ("avenue", 1, 1)} <= lanes
    assert max(e.total_lanes for e in g.edges.values() if e.road_class == "avenue") <= 4
    two_way_avenues = [e for e in g.edges.values() if e.road_class == "avenue" and not e.is_one_way]
    assert any(e.total_lanes == 4 and e.speed_limit == LSystemParams().collector_speed
               for e in two_way_avenues)  # busy collector
    assert _two_road_changes(g) == 0
    off = grown("city", 1, maps=True, demand_lanes=False)
    assert {e.total_lanes for e in off.edges.values() if e.road_class == "avenue"} <= {2, 4}
