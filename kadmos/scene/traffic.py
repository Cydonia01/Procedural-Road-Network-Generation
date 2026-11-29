"""Cars driving through the Blender scene: routes on the .xodr's lanes, baked into
the .glb as glTF animations (kadmos.scene.gltf.Keyframes).

Presentation only, like the cars of esmini's odrviewer: a car follows lane
centres and takes a random way at each junction; it does not see other cars,
signals or right of way.

- **Lane graph.** A node is one driving lane of one lane section (road id,
  section index, lane id). Right-hand traffic: lanes with id < 0 run in +s,
  lanes with id > 0 in -s. A lane leads to the next section's lane through
  its <link> (successor in its direction of travel), at a road's end to the
  linked road's lane (road <link> and the lane's link, contactPoint giving
  that road's end), into a junction through its <connection>s' laneLinks
  onto connecting roads.
- **Routes.** Every car starts on a random driving lane outside junctions, at
  least ``spacing`` from the others, and drives at its road's speed
  (<type><speed>, else ``default_speed``) along lane centres sampled every
  ``step``, for ``duration`` seconds; a dead end stops it.
- **Keyframes.** ``rate`` per second, position on the lane centre (on the
  road surface), heading along the route and pitch with its slope; the
  animation loops in a player.
- **Cars.** openx-assets vehicle models (kadmos.scene.vehicles, downloaded by
  scripts/fetch_vehicles.py), a seeded random one of ``vehicle_categories``
  per car, in a random body colour (BODY_PAINTS, about as common as on real
  roads; sometimes the model's own), its wheels rolling with the distance
  driven; without them low-poly boxes (body, cabin, wheels) in a few
  colours, about 4.4 m long. Both in the car frame: x forward, origin on the
  road under the car's middle.

Deterministic for a seed. Nothing here reads the RoadGraph: the .xodr is the
product, and the scene follows it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from lxml import etree

from kadmos.config import DEFAULTS, section
from kadmos.scene.gltf import Keyframes, Material, Model, Node, Primitive
from kadmos.scene.roads import frame, lane_borders, samples
from kadmos.scene.signals import Soup, box
from kadmos.scene.vehicles import BODY, Wheel, load_vehicles, pick, wheels
from kadmos.validate.continuity import RoadEval

log = logging.getLogger(__name__)

_D = section(DEFAULTS, "traffic")
LaneKey = tuple[str, int, int]  # road id, lane section index, lane id
MODEL_SALT = 8  # seeds the vehicle model choice apart from the routes
PAINT_SALT = 9  # seeds the body colours apart from the routes and models
MAX_TURN = 1.5  # [rad] a wheel turns at most this much between keys (< pi: no wrong-way interpolation)
RGB = tuple[float, float, float]
PAINTS: list[RGB] = [(0.85, 0.85, 0.85), (0.1, 0.1, 0.12), (0.65, 0.08, 0.06), (0.1, 0.25, 0.6),
                     (0.55, 0.57, 0.6), (0.9, 0.75, 0.2)]
BODY_PAINTS: list[tuple[Optional[RGB], float]] = [  # (sRGB colour or None: the model's own, weight)
    (None, 0.15), ((0.92, 0.92, 0.9), 0.22), ((0.03, 0.03, 0.035), 0.18), ((0.62, 0.63, 0.65), 0.13),
    ((0.3, 0.31, 0.33), 0.12), ((0.08, 0.18, 0.45), 0.08), ((0.6, 0.05, 0.04), 0.07),
    ((0.1, 0.25, 0.15), 0.02), ((0.6, 0.52, 0.4), 0.03)]
CAR_MATERIALS: dict[str, tuple[RGB, float, float]] = {  # name -> colour, roughness, metallic
    "car_glass": ((0.08, 0.1, 0.12), 0.1, 0.0),
    "car_tyre": ((0.04, 0.04, 0.04), 0.9, 0.0),
    **{f"car_paint_{k}": (c, 0.35, 0.5) for k, c in enumerate(PAINTS)},
}


@dataclass(frozen=True)
class TrafficParams:
    cars: int = _D["cars"]  # cars in the .glb (0: none)
    duration: float = _D["duration"]  # animation length [s]
    spacing: float = _D["spacing"]  # cars start at least this far apart [m]
    default_speed: float = _D["default_speed"]  # on roads without a <speed> [m/s]
    rate: float = _D["rate"]  # keyframes per second [1/s]
    step: float = _D["step"]  # lane centres sampled this often [m]
    vehicles: str = _D["vehicles"]  # vehicle model library (scripts/fetch_vehicles.py); none: low-poly cars
    vehicle_categories: tuple[str, ...] = _D["vehicle_categories"]  # model categories to drive
    seed: int = field(default=DEFAULTS["seed"])

    def __post_init__(self) -> None:
        if self.cars < 0 or self.duration <= 0 or self.spacing < 0 or self.default_speed <= 0 \
                or self.rate <= 0 or self.step <= 0:
            raise ValueError("traffic needs cars >= 0, spacing >= 0 and positive duration, speed, rate, step")


@dataclass
class LaneGraph:
    roads: dict[str, RoadEval]
    lanes: dict[LaneKey, etree._Element]  # driving lanes
    next: dict[LaneKey, list[LaneKey]]  # where each leads, in its direction of travel
    speed: dict[str, float]  # [m/s] per road
    junction_roads: set[str] = field(default_factory=set)


def direction(lane_id: int) -> int:
    """+1 for lanes running in +s (right of the reference line), -1 for the others."""
    return 1 if lane_id < 0 else -1


UNITS = {"m/s": 1.0, "km/h": 1 / 3.6, "mph": 0.44704}  # -> [m/s]


def road_speed(road: etree._Element, default: float) -> float:
    """A road's first <type><speed max> [m/s], default without one."""
    el = road.find("type/speed")
    if el is None or el.get("max") in (None, "no limit", "undefined"):
        return default
    return float(el.get("max")) * UNITS.get(el.get("unit", "m/s"), 1.0)


def _linked(lane: etree._Element, which: str) -> Optional[int]:
    el = lane.find(f"link/{which}")
    return int(el.get("id")) if el is not None else None


def lane_graph(root: etree._Element, evals: Optional[dict[str, RoadEval]] = None,
               default_speed: float = _D["default_speed"]) -> LaneGraph:
    """The driving lanes of the .xodr and where each leads."""
    roads = {r.get("id"): (evals or {}).get(r.get("id")) or RoadEval(r) for r in root.findall("road")}
    lanes: dict[LaneKey, etree._Element] = {}
    for rid, ev in roads.items():
        for k, sec in enumerate(ev.sections):
            for lane in sec.findall("left/lane") + sec.findall("right/lane"):
                if lane.get("type") == "driving":
                    lanes[(rid, k, int(lane.get("id")))] = lane
    speed = {rid: road_speed(ev.road, default_speed) for rid, ev in roads.items()}
    connections: dict[tuple[str, str], list[tuple[str, str, int, int]]] = {}  # (junction, incoming)
    for j in root.findall("junction"):
        for c in j.findall("connection"):
            for ll in c.findall("laneLink"):
                connections.setdefault((j.get("id"), c.get("incomingRoad")), []).append(
                    (c.get("connectingRoad"), c.get("contactPoint", "start"), int(ll.get("from")), int(ll.get("to"))))

    def entry(rid: str, contact: str, lane_id: int) -> Optional[LaneKey]:
        """The lane key of road rid at its end contact."""
        if rid not in roads:
            return None
        k = 0 if contact == "start" else len(roads[rid].sections) - 1
        key = (rid, k, lane_id)
        return key if key in lanes else None

    nxt: dict[LaneKey, list[LaneKey]] = {}
    for (rid, k, lid), lane in lanes.items():
        d = direction(lid)
        ev = roads[rid]
        last = len(ev.sections) - 1
        out: list[Optional[LaneKey]] = []
        if (d > 0 and k < last) or (d < 0 and k > 0):  # the next section of the same road
            to = _linked(lane, "successor" if d > 0 else "predecessor")
            out.append((rid, k + d, to) if to is not None and (rid, k + d, to) in lanes else None)
        else:  # the road's end
            link = ev.road.find(f"link/{'successor' if d > 0 else 'predecessor'}")
            if link is not None and link.get("elementType") == "road":
                to = _linked(lane, "successor" if d > 0 else "predecessor")
                if to is not None:
                    out.append(entry(link.get("elementId"), link.get("contactPoint", "start"), to))
            elif link is not None and link.get("elementType") == "junction":
                for road, contact, frm, to in connections.get((link.get("elementId"), rid), []):
                    if frm == lid:
                        out.append(entry(road, contact, to))
        nxt[(rid, k, lid)] = sorted({o for o in out if o is not None})
    dead = prune(nxt)
    if dead:
        log.info("traffic: %d of %d driving lanes lead only to dead ends; cars keep out", len(dead), len(lanes))
    junction_roads = {rid for rid, ev in roads.items() if ev.road.get("junction", "-1") != "-1"}
    return LaneGraph(roads, lanes, nxt, speed, junction_roads)


def prune(nxt: dict[LaneKey, list[LaneKey]]) -> set[LaneKey]:
    """Drop, in place, every way into a lane from which all ways end (a lane that tapers
    out, a road that ends, a turn pocket without a turn), so cars keep going. Returns the
    lanes cut off (they keep no way out)."""
    removed: set[LaneKey] = set()
    frontier = {k for k, v in nxt.items() if not v}
    while frontier:
        removed |= frontier
        frontier = set()
        for key, options in nxt.items():
            if key in removed:
                continue
            kept = [o for o in options if o not in removed]
            if len(kept) != len(options):
                nxt[key] = kept
                if not kept:
                    frontier.add(key)
    return removed


def lane_centre(g: LaneGraph, key: LaneKey, step: float) -> np.ndarray:
    """Points (n, 3) along a lane's centre on the road surface, in its direction of travel."""
    rid, k, lid = key
    ev = g.roads[rid]
    bounds = [float(s.get("s")) for s in ev.sections] + [ev.length]
    s0, s1 = bounds[k], bounds[k + 1]
    if s1 - s0 <= 1e-6:
        return np.zeros((0, 3))
    ss = samples(s0, s1, step)
    borders = lane_borders(ev, ev.sections[k], s0, ss)
    t_in, t_out, _ = borders[lid]
    pts = frame(ev, ss).at((t_in + t_out) / 2)
    return pts if direction(lid) > 0 else pts[::-1]


@dataclass
class Route:
    points: np.ndarray  # (n, 3)
    times: np.ndarray  # (n,) [s] when the car is at each point


def route(g: LaneGraph, start: LaneKey, offset: int, params: TrafficParams, rng: np.random.Generator,
          cache: dict[LaneKey, np.ndarray]) -> Route:
    """A car's drive from point offset of lane start, a random way at each junction, until
    duration or a dead end."""
    def centre(key: LaneKey) -> np.ndarray:
        if key not in cache:
            cache[key] = lane_centre(g, key, params.step)
        return cache[key]

    key = start
    pts = [centre(key)[offset:]]
    speeds = [np.full(len(pts[0]), g.speed[key[0]])]
    elapsed = _drive_time(pts[0], speeds[0])
    hops = 0
    while elapsed < params.duration and hops < 10_000:
        options = g.next.get(key, [])
        if not options:
            break
        key = options[int(rng.integers(len(options)))]
        c = centre(key)
        if len(c) and len(pts[-1]) and np.linalg.norm(c[0] - pts[-1][-1]) < 1e-3:
            c = c[1:]  # the joint, once
        pts.append(c)
        speeds.append(np.full(len(c), g.speed[key[0]]))
        joined = np.vstack([pts[-2][-1:], c]) if len(pts[-2]) else c
        elapsed += _drive_time(joined, np.full(len(joined), g.speed[key[0]]))
        hops += 1
    p, v = np.vstack(pts), np.concatenate(speeds)
    seg = np.linalg.norm(np.diff(p, axis=0), axis=1)
    times = np.concatenate([[0.0], np.cumsum(seg / np.maximum(v[1:], 0.1))])
    return Route(p, times)


def _drive_time(p: np.ndarray, v: np.ndarray) -> float:
    if len(p) < 2:
        return 0.0
    return float(np.sum(np.linalg.norm(np.diff(p, axis=0), axis=1) / np.maximum(v[1:], 0.1)))


def keyframes(r: Route, duration: float, rate: float) -> Keyframes:
    """Positions and rotations every 1 / rate seconds up to duration; a car that stopped
    stays where it stopped. Heading along the route, pitch with its slope (both from the
    direction to a point a few metres ahead), as glTF y-up quaternions."""
    times = np.arange(0.0, duration + 1e-9, 1.0 / rate)
    tt = np.minimum(times, r.times[-1])
    pos = np.column_stack([np.interp(tt, r.times, r.points[:, k]) for k in range(3)])
    # direction: from the route's tangent (central differences), interpolated in time
    tangent = np.gradient(r.points, axis=0) if len(r.points) > 1 else np.array([[1.0, 0.0, 0.0]])
    yaw_pts = np.unwrap(np.arctan2(tangent[:, 1], tangent[:, 0]))
    flat = np.hypot(tangent[:, 0], tangent[:, 1])
    pitch_pts = np.arctan2(tangent[:, 2], np.maximum(flat, 1e-9))
    yaw = np.interp(tt, r.times, yaw_pts)
    pitch = np.interp(tt, r.times, pitch_pts)
    return Keyframes(times, pos, quaternions(yaw, pitch))


def quaternions(yaw: np.ndarray, pitch: np.ndarray) -> np.ndarray:
    """glTF (y-up) rotations (k, 4) as (x, y, z, w) of cars turned by yaw about the vertical
    and nose up by pitch [rad]: yaw about +y, then pitch about the car's +z (its left side in
    z-up, which is glTF's z after the axis swap); consecutive quaternions in one hemisphere,
    so linear interpolation turns the short way."""
    cy, sy = np.cos(yaw / 2), np.sin(yaw / 2)
    cp, sp = np.cos(pitch / 2), np.sin(pitch / 2)
    # (0, sy, 0, cy) * (0, 0, sp, cp)
    q = np.column_stack([sy * sp, sy * cp, cy * sp, cy * cp])
    for k in range(1, len(q)):
        if np.dot(q[k], q[k - 1]) < 0:
            q[k] = -q[k]
    return q


def distances(r: Route, times: np.ndarray) -> np.ndarray:
    """How far the car has driven along its route at each time [m]."""
    driven = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(r.points, axis=0), axis=1))])
    return np.interp(times, r.times, driven)


def wheel_keys(r: Route, duration: float, rate: float, model_wheels: list[Wheel]) -> dict[str, Keyframes]:
    """Rotations of the wheels rolling along the route, by node name: angle = distance /
    radius about each wheel's axis, after its own rotation; keys every 1 / rate seconds or
    closer, so that no wheel turns more than MAX_TURN between keys. Wheels alike share keys."""
    if not model_wheels:
        return {}
    coarse = np.arange(0.0, duration + 1e-9, 1.0 / rate)
    d = distances(r, coarse)
    fastest = float(np.max(np.diff(d)) * rate) if len(d) > 1 else 0.0  # [m/s]
    smallest = min(w.radius for w in model_wheels)
    dt = min(1.0 / rate, MAX_TURN * smallest / fastest) if fastest > 0 else 1.0 / rate
    times = np.arange(0.0, duration + 1e-9, dt)
    d = distances(r, times)
    out: dict[str, Keyframes] = {}
    alike: dict[tuple, Keyframes] = {}
    for w in model_wheels:
        key = (round(w.radius, 4), *(round(v, 4) for v in w.axis), *(round(v, 4) for v in w.rest))
        if key not in alike:
            half = d / w.radius / 2
            spin = np.column_stack([np.outer(np.sin(half), w.axis), np.cos(half)])
            alike[key] = Keyframes(times, None, _multiply(spin, np.asarray(w.rest, float)))
        out[w.node] = alike[key]
    return out


def _multiply(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Quaternion products a b (rows (x, y, z, w); b one quaternion): b's rotation, then a's."""
    av, aw = a[:, :3], a[:, 3:]
    bv, bw = b[:3], b[3]
    return np.column_stack([aw * bv + bw * av + np.cross(av, bv), aw[:, 0] * bw - av @ bv])


def car_primitives(paint: str) -> list[Primitive]:
    """A low-poly car in its own frame (x forward, y left, z up, origin on the road under
    its middle): body, cabin (glass) and four wheels."""
    soup = Soup()
    x, y, z = np.eye(3)
    box(soup, paint, np.array([0.0, 0.0, 0.65]), [x, y, z], (2.2, 0.9, 0.35))
    box(soup, "car_glass", np.array([-0.2, 0.0, 1.22]), [x, y, z], (1.0, 0.8, 0.22))
    for wx in (-1.4, 1.4):
        for wy in (-0.8, 0.8):
            box(soup, "car_tyre", np.array([wx, wy, 0.32]), [x, y, z], (0.32, 0.12, 0.32))
    return soup.primitives()


def traffic_nodes(root: etree._Element, params: TrafficParams = TrafficParams(),
                  evals: Optional[dict[str, RoadEval]] = None) -> tuple[list[Node], list[Material]]:
    """params.cars cars as nodes with keyframes, and their materials; fewer if the
    network has too little room for them at params.spacing."""
    if params.cars == 0:
        return [], []
    g = lane_graph(root, evals, params.default_speed)
    rng = np.random.default_rng(params.seed)
    cache: dict[LaneKey, np.ndarray] = {}
    starts = [key for key in sorted(g.lanes) if key[0] not in g.junction_roads and g.next[key]]
    placed: list[np.ndarray] = []
    nodes: list[Node] = []
    # models on a stream of their own: the routes stay the same with or without them
    models = pick(load_vehicles(params.vehicles), params.vehicle_categories, params.cars,
                  np.random.default_rng([params.seed, MODEL_SALT]))
    paint_rng = np.random.default_rng([params.seed, PAINT_SALT])
    weights = np.array([w for _, w in BODY_PAINTS])
    paints = [BODY_PAINTS[int(i)][0] for i in paint_rng.choice(len(BODY_PAINTS), params.cars, p=weights / weights.sum())]
    loaded: dict[str, tuple[Model, list[Wheel]]] = {}
    for _ in range(params.cars * 50):
        if len(nodes) == params.cars or not starts:
            break
        key = starts[int(rng.integers(len(starts)))]
        if key not in cache:
            cache[key] = lane_centre(g, key, params.step)
        if len(cache[key]) < 2:
            continue
        offset = int(rng.integers(len(cache[key]) - 1))
        at = cache[key][offset]
        if any(np.linalg.norm(at - p) < params.spacing for p in placed):
            continue
        placed.append(at)
        r = route(g, key, offset, params, rng, cache)
        k = len(nodes)
        motion = keyframes(r, params.duration, params.rate)
        vehicle = models[k]
        if vehicle is None:
            nodes.append(Node(f"car_{k:03d}", car_primitives(f"car_paint_{k % len(PAINTS)}"), motion))
        else:
            if vehicle.name not in loaded:
                model = vehicle.load()
                loaded[vehicle.name] = model, wheels(model)
            model, model_wheels = loaded[vehicle.name]
            paint = {BODY: paints[k]} if paints[k] is not None else {}
            nodes.append(Node(f"car_{k:03d}_{vehicle.name}", [], motion, model, paint,
                              wheel_keys(r, params.duration, params.rate, model_wheels)))
    if len(nodes) < params.cars:
        log.warning("traffic: room for %d of %d cars at %.0f m spacing", len(nodes), params.cars, params.spacing)
    used = {p.material for n in nodes for p in n.primitives}
    materials = [Material(name, c, rough, metal) for name, (c, rough, metal) in CAR_MATERIALS.items()
                 if name in used]
    log.info("traffic: %d cars (%s), %.0f s, %d lanes in the lane graph", len(nodes),
             f"{len(loaded)} vehicle models" if loaded else "low-poly", params.duration, len(g.lanes))
    return nodes, materials
