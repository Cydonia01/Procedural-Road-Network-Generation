"""lsystem growth on input maps: highways, bridges, pruning, density and grade."""

from __future__ import annotations

import math

import numpy as np
import pytest

from cli import main
from kadmos.config import DEFAULTS, section
from kadmos.generators.lsystem import LSystemGenerator, LSystemParams
from kadmos.geometry.grade_separation import find_crossings
from kadmos.graph.model import RoadGraph
from kadmos.maps.base import make_map
from kadmos.maps.model import (
    LAND,
    VEGETATION,
    WATER,
    GridSpec,
    MapLayer,
    MapSet,
    save_npz,
)
from kadmos.opendrive.builder import OpenDriveBuilder
from kadmos.opendrive.hdmap import HdMapParams
from kadmos.validate.continuity import check_continuity
from kadmos.validate.topology import check_topology
from tests.shared import grown

PLAIN = HdMapParams(enabled=False)  # these tests build driving lanes only (HD maps on by default since B10)

GRID = GridSpec((-50.0, -50.0), (1100.0, 700.0), 10.0)  # covers the default 1000 x 600 area
X, Y = GRID.cell_centers()
BASE = {"extent": (1000.0, 600.0), "block_size": (100.0, 60.0), "start": (0.5, 0.5),
        "highway_length": 100.0, "highway_ray_length": 400.0}


def terrain(mask_water=None, mask_veg=None) -> MapLayer:
    data = np.full(GRID.shape, LAND, dtype=np.uint8)
    if mask_veg is not None:
        data[mask_veg] = VEGETATION
    if mask_water is not None:
        data[mask_water] = WATER
    return MapLayer("terrain", GRID, data)


def population(values) -> MapLayer:
    return MapLayer("population", GRID, np.broadcast_to(values, GRID.shape).astype(np.float32))


def elevation(values) -> MapLayer:
    return MapLayer("elevation", GRID, np.broadcast_to(values, GRID.shape).astype(np.float32))


def grow(maps: MapSet | None, seed: int = 0, **kw) -> RoadGraph:
    return LSystemGenerator().generate(LSystemParams(**{**BASE, **kw}), seed, maps)


def edge_samples(g: RoadGraph, eid: int, step: float = 2.0) -> tuple[np.ndarray, np.ndarray]:
    e = g.edges[eid]
    a, b = g.nodes[e.from_node], g.nodes[e.to_node]
    u = np.linspace(0.0, 1.0, max(2, int(g.edge_length(eid) / step)))
    return a.x + u * (b.x - a.x), a.y + u * (b.y - a.y)


def classes(g: RoadGraph, *names: str) -> list[int]:
    return [eid for eid, e in g.edges.items() if e.road_class in names]


# --- without maps nothing changes --------------------------------------------------------


def test_empty_mapset_is_plain_growth():
    plain = grow(None)
    assert grow(MapSet()).edges == plain.edges
    assert "bridges" not in plain.metadata


def test_highways_need_a_population_map():
    g = grow(MapSet(terrain=terrain()))
    assert not classes(g, "highway")
    g = grow(MapSet(population=population(5000.0)), highways=False)
    assert not classes(g, "highway")
    assert classes(grow(MapSet(population=population(5000.0))), "highway")


# --- terrain ----------------------------------------------------------------------------------


def test_streets_stay_out_of_water_and_vegetation():
    water = (X > 700.0)  # a sea on the right, far wider than max_bridge_length
    veg = (np.hypot(X - 300.0, Y - 300.0) < 80.0)  # a round park left of the seed
    t = terrain(water, veg)
    g = grow(MapSet(terrain=t))
    assert len(g.edges) > 30 and g.validate() == []
    for eid in classes(g, "street", "avenue"):
        cls = t.sample(*edge_samples(g, eid))
        assert not np.any(cls == WATER), eid
        assert not np.any(cls == VEGETATION), eid
    # Streets were pruned at the shore, so some end close to it.
    assert max(n.x for n in g.nodes.values()) > 650.0


def test_vegetation_allowed_when_not_avoided():
    veg = (np.hypot(X - 500.0, Y - 300.0) < 150.0)  # around the seed
    t = terrain(mask_veg=veg)
    g = grow(MapSet(terrain=t), avoid_vegetation=False)
    assert any(np.any(t.sample(*edge_samples(g, e)) == VEGETATION) for e in g.edges)


def test_seed_on_water_moves_to_land():
    t = terrain(np.hypot(X - 500.0, Y - 300.0) < 60.0)
    g = grow(MapSet(terrain=t))
    assert g.edges
    assert all(t.sample(n.x, n.y) != WATER for n in g.nodes.values())


def test_seed_in_a_river_moves_off_the_bank_where_streets_have_room():
    """A seed in a 60 m river goes to land with room around it (mostly legal within a
    block length), not to the bank (35 m from the middle), where the first streets would
    run into the water."""
    t = terrain(np.abs(Y - 300.0) < 30.0)
    g = grow(MapSet(terrain=t))
    start = g.nodes[min(g.nodes)]
    assert abs(start.y - 300.0) > 45.0
    assert len(g.edges) > 20


# --- highways ---------------------------------------------------------------------------------


def peak(cx: float, cy: float, base: float = 2000.0, top: float = 20000.0, b: float = 250.0):
    return base + top * np.exp(-np.hypot(X - cx, Y - cy) / b)


def test_highways_grow_towards_the_population_peak():
    g = grow(MapSet(population=population(peak(900.0, 500.0))), start=(0.15, 0.2))
    highway_nodes = {n for eid in classes(g, "highway")
                     for n in (g.edges[eid].from_node, g.edges[eid].to_node)}
    assert min(math.hypot(g.nodes[n].x - 900.0, g.nodes[n].y - 500.0) for n in highway_nodes) < 120.0
    assert all(e.lanes_forward == 3 and e.speed_limit == pytest.approx(22.2) and e.lane_width == 3.75
               for e in g.edges.values() if e.road_class == "highway")


def test_highways_bridge_narrow_water_only():
    river = np.abs(X - 650.0) < 30.0  # 60 m wide, between the seed and the peak
    t = terrain(river)
    maps = MapSet(terrain=t, population=population(peak(900.0, 300.0)))
    g = grow(maps, start=(0.3, 0.5))
    bridges = set(g.metadata["bridges"])
    assert bridges and bridges <= set(classes(g, "highway"))
    for eid in g.edges:
        wet = np.any(t.sample(*edge_samples(g, eid)) == WATER)
        assert wet == (eid in bridges), eid
    # Wider than max_bridge_length: nothing crosses.
    g = grow(maps, start=(0.3, 0.5), max_bridge_length=40.0)
    assert g.metadata["bridges"] == []
    assert max(n.x for n in g.nodes.values()) < 650.0


def test_running_highways_cross_empty_land_to_the_edge():
    # Many people west of x = 450, few between 450 and 650, many again further east:
    # the highway starts in the west (seed point at x = 300) and runs on through the empty strip to the area edge instead of stopping in it.
    pop = np.where((X > 450.0) & (X < 650.0), 100.0, 5000.0)
    g = grow(MapSet(population=population(pop)), highway_min_density=1000.0,
             street_min_density=0.0, start=(0.3, 0.5))
    xs = [x for eid in classes(g, "highway") for x in (g.nodes[g.edges[eid].from_node].x,
                                                       g.nodes[g.edges[eid].to_node].x)]
    assert xs and max(xs) > 650.0  # crossed the empty strip
    assert not [n for n in g.nodes if g.degree(n) == 1 and n not in g.metadata["exits"]
                and g.incident_edges(n)[0].road_class == "highway"]  # no highway ends inside


def test_highways_start_only_where_people_live():
    g = grow(MapSet(population=population(np.full(GRID.shape, 100.0))), highway_min_density=1000.0,
             street_min_density=0.0)
    assert not classes(g, "highway")


# --- population and elevation ---------------------------------------------------------------


def test_streets_stop_where_nobody_lives():
    pop = np.where(X >= 400.0, 5000.0, 0.0)
    g = grow(MapSet(population=population(pop)), highways=False, street_min_density=100.0)
    assert len(g.edges) > 20
    assert min(n.x for n in g.nodes.values()) >= 400.0 - 1e-6


def test_roads_respect_max_grade():
    ramp = 0.3 * Y  # 30% uphill along y, flat along x
    elev = elevation(ramp)
    g = grow(MapSet(elevation=elev), max_grade=0.15, dead_ends=False)  # no bulbs: only grown roads

    def along_y(g: RoadGraph) -> list[int]:
        return [eid for eid, e in g.edges.items()
                if abs(g.nodes[e.to_node].y - g.nodes[e.from_node].y) > abs(g.nodes[e.to_node].x - g.nodes[e.from_node].x)]

    assert g.edges and not along_y(g)  # no road climbs the ramp
    for eid, e in g.edges.items():
        a, b = g.nodes[e.from_node], g.nodes[e.to_node]
        grade = abs(elev.sample(b.x, b.y) - elev.sample(a.x, a.y)) / g.edge_length(eid)
        assert grade <= 0.15 + 1e-6
    assert along_y(grow(MapSet(elevation=elev), max_grade=0.0))


# --- whole networks -------------------------------------------------------------------------------


@pytest.mark.slow
def test_city_on_generated_maps_builds_valid_xodr(tmp_path):
    # the network of the identity fingerprint city_maps (tests/lsystem_identity.py), which
    # also keeps it the same from run to run
    g = grown("city", 1, maps=True)
    assert g.validate() == []
    assert classes(g, "highway") and len(g.edges) > 100
    b = OpenDriveBuilder(hd=PLAIN)
    b.build(g)
    xodr = tmp_path / "city.xodr"
    b.write(xodr)
    assert check_topology(xodr) == []
    assert check_continuity(xodr) == []


def test_no_growth_is_reported(caplog):
    """Too steep everywhere around the seed: an empty graph, with a warning saying why."""
    g = grow(MapSet(elevation=elevation(0.5 * np.hypot(X - 500.0, Y - 300.0))))  # 50 % cone at the seed
    assert not g.edges
    assert "no road could be grown" in caplog.text


def test_snapped_streets_do_not_cross_water():
    """A street end snapped onto an existing node must not jump a narrow strip of
    water (found with these maps: drape made a bridge on an avenue)."""
    from kadmos.maps.drape import drape

    grid = GridSpec((0.0, 0.0), (3000.0, 3000.0), 10.0)
    maps = MapSet()
    for kind, name, preset in (("terrain", "noise", "coastal"), ("elevation", "fbm", None),
                               ("population", "centers", None)):
        layer = make_map(kind, name, grid, 0, preset=preset,
                         defaults=section(DEFAULTS, "maps", kind, name), upstream=maps)
        maps = MapSet(**{**maps.layers(), kind: layer})
    p = LSystemParams.preset("city", highways=False)
    g = drape(LSystemGenerator().generate(p, 0, maps), maps.elevation, maps.terrain)
    assert len(g.edges) > 100
    assert [eid for eid, e in g.edges.items() if e.bridges] == []


def test_map_bounds_cover_the_rotated_area():
    p = LSystemParams(extent=(1000.0, 500.0), origin=(100.0, 200.0), rotation_deg=90.0)
    x0, y0, x1, y1 = LSystemGenerator().map_bounds(p)
    assert (x0, y0, x1, y1) == pytest.approx((-400.0, 200.0, 100.0, 1200.0))


# --- CLI ------------------------------------------------------------------------------------------


def test_cli_map_file_errors(tmp_path):
    with pytest.raises(SystemExit, match="map-file"):
        main(["generate", "lsystem", "--map-file", "rain=x.npz", "-o", str(tmp_path / "g.json")])
    elev = make_map("elevation", "fbm", GRID, 0, defaults=section(DEFAULTS, "maps", "elevation", "fbm"))
    save_npz(elev, tmp_path / "e.npz")
    with pytest.raises(SystemExit, match="holds a elevation map"):
        main(["generate", "lsystem", "--map-file", f"terrain={tmp_path / 'e.npz'}",
              "-o", str(tmp_path / "g.json")])


@pytest.mark.slow
def test_highway_spacing_keeps_highways_from_running_side_by_side():
    """mixed_city seed 42 grew pairs of highways tens of metres apart; with highway_spacing
    no highway edge has a near-parallel one beside it (overlapping it along its direction,
    not joined to it) closer than the spacing."""
    from kadmos.generators.lsystem import _angle_between, _segment_distance

    g = grown("mixed_city", 42, maps=True)
    p = LSystemParams.preset("mixed_city")
    assert p.highway_spacing > 0
    hw = [e for e in g.edges.values() if e.road_class == "highway"]
    assert hw
    pos = {n.id: (n.x, n.y) for n in g.nodes.values()}
    for i, e in enumerate(hw):
        a, b = pos[e.from_node], pos[e.to_node]
        length = math.dist(a, b)
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        for f in hw[i + 1:]:
            if {e.from_node, e.to_node} & {f.from_node, f.to_node}:
                continue
            c, d = pos[f.from_node], pos[f.to_node]
            angle = _angle_between((b[0] - a[0], b[1] - a[1]), (d[0] - c[0], d[1] - c[1]))
            if min(angle, 180.0 - angle) >= p.parallel_deg:
                continue
            ts = [(q[0] - a[0]) * ux + (q[1] - a[1]) * uy for q in (c, d)]
            if max(ts) < 0 or min(ts) > length:
                continue
            assert _segment_distance(a, b, c, d) >= p.highway_spacing - 1e-6, (e.id, f.id)


@pytest.mark.slow
def test_exits_run_on_to_the_edge_of_the_area():
    """Exits (dead ends whose road leaves the area) end on its edge: they were moved on
    from up to a block short of it, or cut back where water or a road was in the way (here
    the cut never had to keep one). A highway that can't reach the edge stays an exit."""
    for preset, seed in (("city", 1), ("mixed_city", 1), ("city", 7)):
        g = grown(preset, seed, maps=True)
        p = LSystemParams.preset(preset)
        w, h = p.extent
        assert p.rotation_deg == 0.0
        for n in g.metadata["exits"]:
            node = g.nodes[n]
            (e,) = g.incident_edges(n)
            gap = min(node.x - p.origin[0], w - (node.x - p.origin[0]), node.y - p.origin[1], h - (node.y - p.origin[1]))
            assert gap < 1e-6 or e.road_class == "highway", (preset, seed, n, gap)


@pytest.mark.slow
def test_highway_exits_are_never_cut_back():
    """A freeway exit blocked on its way to the edge stays an exit. Cutting it back
    stepped the freeway behind it down to an avenue that still crossed a street without
    a junction, too low for an overpass (highway_corridor seed 1 failed grade separation)."""
    g = grown("highway_corridor", 1, maps=True)
    for n in g.nodes:
        if g.degree(n) == 1:
            (e,) = g.incident_edges(n)
            assert e.road_class != "highway" or n in g.metadata["exits"], n
    for c in find_crossings(g):  # only highways pass over or under other roads
        assert "highway" in (g.edges[c.upper].road_class, g.edges[c.lower].road_class), c
