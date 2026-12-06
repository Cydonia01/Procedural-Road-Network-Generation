"""Junction construction: one single-lane connecting road per lane movement.

Conventions (right-hand traffic):
- A road whose reference line ends at the junction (contact "end") brings
  traffic in on its right lanes (-1, -2, ...) and takes it out on its left
  lanes (1, 2, ...). Contact "start" is the mirror image.
- Lane lists are ordered from the center line outward, i.e. from the driver's
  leftmost lane to the rightmost lane.
- A connecting road's reference line is the lane center path; its single
  lane -1 is centered on it with a laneOffset of half the lane width.

Lane splits (stage C5, JunctionArt stage 3): where a straight exit has more
lanes than its entry, the outermost incoming lane also feeds the extra
outgoing lanes, so every outgoing lane is fed (not at ramp nodes, where the
extra lanes are left to the merging ramp).

Ramp nodes (stage C9, Node.kind "ramp"): where interchange ramps leave or
join a highway, a junction keeps only straight-through movements, right
exits and right merges: no left turn across the centre line, and no
movement from one ramp (one-way road) to another. Only turns within
RAMP_STRAIGHT of straight ahead count as straight there, so a ramp joining
at 15-25 deg merges into the outermost lane as a right turn.

Lane use (stage B8, lane_use): which movement kinds each incoming lane
feeds. A left-turn pocket (a lane of kind "pocket" in RoadEnd.cross, from
the turn lanes of the cross-section) feeds only the left turns (and a
U-turn); the other lanes then feed no left turn. Banned turns (B8,
plan_movements' banned: pairs of road ends) are left out of an approach's
exits. Without pockets and bans the movements are those of before stage B.

U-turns (stage C7, JunctionParams.u_turns, off by default): at a junction of
three or more roads, the innermost incoming lane of a road may turn back
into the first outgoing lane of the same road whose centre is at least
2 * u_turn_radius away, so only wide roads get one (with 3.5 m lanes, three
or more lanes each way). Elsewhere roundabouts and cul-de-sac bulbs turn
traffic around.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Literal, Optional

import numpy as np
from scenariogeneration import xodr

from kadmos.config import DEFAULTS, section
from kadmos.geometry import design as design_lib
from kadmos.geometry.clothoid import g2_hermite
from kadmos.geometry.design import DesignParams
from kadmos.geometry.planar import (
    Poly3Curve,
    Pose,
    hermite_poly3,
    segment_start,
    wrap_angle,
)
from kadmos.geometry.primitives import Piece
from kadmos.geometry.vertical import JunctionPlane, path_profiles

Contact = Literal["start", "end"]
MovementKind = Literal["straight", "left", "right", "uturn"]
PathKind = Literal["line", "clothoid", "poly3"]

_D = {k: v for k, v in section(DEFAULTS, "opendrive").items() if k != "junction_margin"}


@dataclass(frozen=True)
class JunctionParams:
    u_turns: bool = _D["u_turns"]  # U-turn movements where the road is wide enough
    u_turn_radius: float = _D["u_turn_radius"]  # [m] tightest U-turn: lane centres 2x this apart
    lane_bulge: float = _D["lane_bulge"]  # [m] a connecting lane is this much wider mid-way (0 at its ends)

    def __post_init__(self) -> None:
        if self.u_turn_radius <= 0 or self.lane_bulge < 0:
            raise ValueError("u_turn_radius must be positive and lane_bulge >= 0")

# |heading change| below this counts as straight.
STRAIGHT_THRESHOLD = math.pi / 4
RAMP_STRAIGHT = math.radians(5.0)  # ... at ramp nodes
ROAD_TYPE = xodr.RoadType.town

_CONTACT = {"start": xodr.ContactPoint.start, "end": xodr.ContactPoint.end}


@dataclass(frozen=True)
class RoadEnd:
    """One normal road's end at a junction.

    Its driving lanes are -1 .. -right_lanes and 1 .. left_lanes at lane_width
    each, unless lane_t gives them explicitly (stage B: a median or a turn
    pocket shifts the ids, and widths may differ): driving lane id -> its
    centre's offset t from the reference line at the contact point.
    """

    edge_id: int
    road_id: int
    contact: Contact
    pose: Pose  # reference line pose at the contact point, heading along +s
    right_lanes: int
    left_lanes: int
    lane_width: float
    speed_limit: float
    lane_t: tuple[tuple[int, float], ...] = ()
    # Stage B: every lane at the contact point as (id, kind, inner t, outer t); () = driving
    # lanes only.
    cross: tuple[tuple[int, str, float, float], ...] = ()
    # A unit offset across the road surface at the contact point, pitched by the grade and
    # rolled by the superelevation, as (along the heading, left of it) in plan view; (0, 1)
    # on a flat road. OpenDRIVE measures lane offsets t across that surface.
    tilt: tuple[float, float] = (0.0, 1.0)

    @property
    def key(self) -> tuple[int, str]:
        return self.road_id, self.contact

    @property
    def pocket_lanes(self) -> list[int]:
        """Incoming left-turn pocket lanes (wider than 0 at the contact point)."""
        incoming = set(self.in_lanes)
        return [x[0] for x in self.cross if x[1] == "pocket" and x[0] in incoming and abs(x[3] - x[2]) > 1e-6]

    def _ids(self, right: bool) -> list[int]:
        if self.lane_t:
            return sorted((lane for lane, _ in self.lane_t if (lane < 0) == right), key=abs)
        return [-i for i in range(1, self.right_lanes + 1)] if right else list(range(1, self.left_lanes + 1))

    @property
    def in_lanes(self) -> list[int]:
        return self._ids(right=self.contact == "end")

    @property
    def out_lanes(self) -> list[int]:
        return self._ids(right=self.contact != "end")

    def lane_offset(self, lane_id: int) -> float:
        """Offset t [m] of a driving lane's centre from the reference line (left positive)."""
        if self.lane_t:
            return dict(self.lane_t)[lane_id]
        return math.copysign((abs(lane_id) - 0.5) * self.lane_width, lane_id)

    @property
    def heading_in(self) -> float:
        """Travel heading of traffic arriving at the junction."""
        return self.pose.hdg if self.contact == "end" else wrap_angle(self.pose.hdg + math.pi)

    @property
    def heading_out(self) -> float:
        """Travel heading of traffic leaving the junction."""
        return wrap_angle(self.heading_in + math.pi)

    def lane_pose(self, lane_id: int, incoming: bool) -> Pose:
        """Lane center at the contact point (t across the tilted surface), heading in the
        travel direction."""
        t, (along, left) = self.lane_offset(lane_id), self.tilt
        c, s = math.cos(self.pose.hdg), math.sin(self.pose.hdg)
        x, y = self.pose.x + t * (along * c - left * s), self.pose.y + t * (along * s + left * c)
        return Pose(x, y, self.heading_in if incoming else self.heading_out)


@dataclass(frozen=True)
class Movement:
    junction_id: int
    connecting_road: int
    kind: MovementKind
    turn_angle: float  # heading change [rad], counter-clockwise positive, in (-pi, pi]
    from_edge: int
    from_road: int
    from_lane: int
    to_edge: int
    to_road: int
    to_lane: int
    path: PathKind = "line"  # connecting-road shape: line, clothoid, or poly3 (G1 fallback)


def classify(heading_in: float, heading_out: float) -> MovementKind:
    diff = wrap_angle(heading_out - heading_in)
    if abs(diff) < STRAIGHT_THRESHOLD:
        return "straight"
    return "left" if diff > 0 else "right"


def classify_exits(turns: dict[int, float], threshold: float = STRAIGHT_THRESHOLD) -> dict[int, MovementKind]:
    """Kinds for all exits of one incoming road, given their turn angles.

    At most one exit is "straight": the one with the smallest turn, if within
    STRAIGHT_THRESHOLD. With five or more arms several exits can lie within
    the threshold; the others are left or right by the sign of their turn.
    """
    kinds: dict[int, MovementKind] = {k: ("left" if t > 0 else "right") for k, t in turns.items()}
    if turns:
        best = min(turns, key=lambda k: (abs(turns[k]), k))
        if abs(turns[best]) < threshold:
            kinds[best] = "straight"
    return kinds


def lane_pairs(kind: MovementKind, in_lanes: list[int], out_lanes: list[int],
               split: bool = False) -> list[tuple[int, int]]:
    if not in_lanes or not out_lanes:
        return []
    if kind == "straight":
        return straight_pairs(in_lanes, out_lanes, split)
    if kind == "right":
        return [(in_lanes[-1], out_lanes[-1])]
    return [(in_lanes[0], out_lanes[0])]


def straight_pairs(in_lanes: list[int], out_lanes: list[int],
                   split: bool = False) -> list[tuple[int, int]]:
    """Lane-to-lane straight movements, centre outward. With more outgoing than
    incoming lanes and split, the outermost incoming lane also feeds the extra
    ones (it fans out to the outer lanes); without split they stay unfed."""
    pairs = list(zip(in_lanes, out_lanes))
    if not split or len(out_lanes) <= len(in_lanes):
        return pairs
    return pairs + [(in_lanes[-1], lane) for lane in out_lanes[len(in_lanes):]]


def continuation_pairs(in_lanes: list[int], out_lanes: list[int]) -> list[tuple[int, int]]:
    """Lane mapping where the road simply continues (a two-arm junction).

    Every incoming lane gets a connection, so no lane dead-ends: lanes pair up
    from the center outward, and surplus incoming lanes merge into the
    outermost outgoing lane.
    """
    if not out_lanes:
        return []
    return [(lane, out_lanes[min(k, len(out_lanes) - 1)]) for k, lane in enumerate(in_lanes)]


def fill_pair(
    k: int, in_lanes: list[int], options: dict[MovementKind, list[int]]
) -> tuple[MovementKind, int] | None:
    """A movement for incoming lane index k (0 = leftmost) that has none yet.

    Without this, lanes that are straight-only would dead-end where the road
    cannot continue straight (e.g. a multi-lane one-way avenue at a T). The
    lane goes straight if possible; otherwise its half of the road decides
    the turn direction, falling back to the other side. Lanes are matched
    from the turn side, merging into the outermost lane when they run out.
    Returns (kind, out lane) or None if the lane has no exit at all.
    """
    n = len(in_lanes)
    order: list[MovementKind] = ["straight"]
    order += ["left", "right"] if k < n / 2 else ["right", "left"]
    for kind in order:
        if kind not in options:
            continue
        out = options[kind]
        if kind == "right":
            from_right = n - 1 - k
            return kind, out[len(out) - 1 - min(from_right, len(out) - 1)]
        return kind, out[min(k, len(out) - 1)]
    return None


def u_turn_lane(a: RoadEnd, radius: float) -> Optional[tuple[int, int]]:
    """(in lane, out lane) of a U-turn back onto road a, or None if it is too narrow:
    from the innermost incoming lane into the first outgoing lane whose centre is
    at least 2 * radius away."""
    if not a.in_lanes or not a.out_lanes:
        return None
    lane = a.in_lanes[0]
    for out in a.out_lanes:
        if abs(a.lane_offset(lane) - a.lane_offset(out)) >= 2 * radius - 1e-9:
            return lane, out
    return None


def plan_movements(junction_id: int, ends: list[RoadEnd], first_road_id: int,
                   params: JunctionParams = JunctionParams(), ramp: bool = False,
                   banned: frozenset = frozenset()) -> list[Movement]:
    """All lane movements through a junction, excluding U-turns, with road ids assigned.

    With exactly two arms the junction is just a bend or a lane-count change,
    so every lane continues regardless of the turn angle. With more arms the
    standard rules apply (right turns from the rightmost lane, left turns from
    the leftmost, straight lane-to-lane), and any incoming lane still without
    a movement is given one by fill_pair. A left-turn pocket takes the left
    turns; banned: (from road end key, to road end key) pairs left out.
    """
    movements: list[Movement] = []
    continuation = len(ends) == 2
    for a in ends:
        pocket = [] if continuation else a.pocket_lanes
        through = [lane for lane in a.in_lanes if lane not in pocket]
        pairs: dict[int, list[tuple[int, int]]] = {}
        kinds: dict[int, MovementKind] = {}
        options: dict[MovementKind, list[int]] = {}
        option_end: dict[MovementKind, int] = {}
        turns = {
            idx: wrap_angle(b.heading_out - a.heading_in)
            for idx, b in enumerate(ends)
            if a.edge_id != b.edge_id and b.out_lanes and (a.key, b.key) not in banned
        }
        exit_kinds = classify_exits(turns, RAMP_STRAIGHT if ramp else STRAIGHT_THRESHOLD)
        if ramp:  # no left turns, no ramp to ramp
            one_way = a.right_lanes == 0 or a.left_lanes == 0
            turns = {idx: t for idx, t in turns.items() if exit_kinds[idx] != "left"
                     and not (one_way and (ends[idx].right_lanes == 0 or ends[idx].left_lanes == 0))}
        for idx, b in enumerate(ends):
            if idx not in turns:
                continue
            kind = exit_kinds[idx]
            kinds[idx] = kind
            if continuation:
                pairs[idx] = continuation_pairs(a.in_lanes, b.out_lanes)
            elif pocket and kind == "left":
                pairs[idx] = lane_pairs(kind, pocket, b.out_lanes)
            else:
                # No lane split at a ramp node: the acceleration lane is the entry ramp's.
                pairs[idx] = lane_pairs(kind, through, b.out_lanes, split=not ramp)
            if kind not in options:
                options[kind], option_end[kind] = b.out_lanes, idx

        covered = {lane for ps in pairs.values() for lane, _ in ps}
        fill_options = {k: v for k, v in options.items() if k != "left"} if pocket else options
        if not fill_options:  # every exit is a left turn: the through lanes take it too
            fill_options = options
        for k, lane in enumerate(through):
            if lane in covered:
                continue
            fill = fill_pair(k, through, fill_options)
            if fill is not None:
                kind, out_lane = fill
                pairs[option_end[kind]].append((lane, out_lane))

        uturn = u_turn_lane(a, params.u_turn_radius) if params.u_turns and not continuation else None
        if uturn is not None:
            pairs[ends.index(a)] = [uturn]
            kinds[ends.index(a)], turns[ends.index(a)] = "uturn", math.pi
        for idx, b in enumerate(ends):
            for in_lane, out_lane in sorted(set(pairs.get(idx, [])), key=lambda p: (abs(p[0]), abs(p[1]))):
                movements.append(
                    Movement(
                        junction_id=junction_id,
                        connecting_road=first_road_id + len(movements),
                        kind=kinds[idx],
                        turn_angle=round(turns[idx], 6),
                        from_edge=a.edge_id,
                        from_road=a.road_id,
                        from_lane=in_lane,
                        to_edge=b.edge_id,
                        to_road=b.road_id,
                        to_lane=out_lane,
                    )
                )
    if not ramp:  # at a ramp node the merging ramp feeds the extra lanes
        movements += _feed_unfed_lanes(ends, movements, first_road_id)
    return movements


def _feed_unfed_lanes(ends: list[RoadEnd], movements: list[Movement], first_road_id: int) -> list[Movement]:
    """Movements into outgoing lanes no movement feeds: each such lane is fed by the
    movement into the nearest fed lane of the same road (same incoming lane and kind),
    e.g. a turn into a 4-lane one-way road reaches its middle lanes too. Without them
    those lanes started at the junction with nothing in front of them (a square stub)."""
    fed: dict[int, dict[int, Movement]] = {}
    for m in movements:
        if m.kind != "uturn":
            fed.setdefault(m.to_edge, {}).setdefault(m.to_lane, m)
    extra: list[Movement] = []
    for b in ends:
        into = fed.get(b.edge_id)
        if not into:
            continue
        order = list(b.out_lanes)
        for k, lane in enumerate(order):
            if lane in into:
                continue
            near = min(into, key=lambda x: (abs(order.index(x) - k) if x in order else 1 << 30, abs(x)))
            src = into[near]
            extra.append(replace(src, connecting_road=first_road_id + len(movements) + len(extra),
                                             to_lane=lane))
    return extra


def lane_use(movements: list[Movement]) -> dict[tuple[int, int], dict[int, list[str]]]:
    """(road, side: -1 arriving at the road's end, +1 at its start) -> incoming lane -> the
    movement kinds it feeds, sorted; from a junction's movements."""
    out: dict[tuple[int, int], dict[int, set[str]]] = {}
    for m in movements:
        out.setdefault((m.from_road, -1 if m.from_lane < 0 else 1), {}).setdefault(m.from_lane, set()).add(m.kind)
    return {k: {lane: sorted(kinds) for lane, kinds in sorted(v.items(), key=lambda kv: abs(kv[0]))}
            for k, v in out.items()}


def build_junction(
    junction_id: int, ends: list[RoadEnd], first_road_id: int, plane: Optional[JunctionPlane] = None,
    params: JunctionParams = JunctionParams(), ramp: bool = False, paths: Optional[dict] = None,
    banned: frozenset = frozenset(),
) -> tuple[xodr.Junction, list[xodr.Road], list[Movement]]:
    """Junction, connecting roads and movements; with plane, connecting roads lie on it
    (height, grade and superelevation); ramp: an interchange ramp node. paths, if given,
    gets each connecting road's lane-centre path as (n, 2) points (right of way, B5)."""
    by_edge = {e.edge_id: e for e in ends}
    junction = xodr.Junction(f"junction_{junction_id}", junction_id)
    roads: list[xodr.Road] = []
    movements = plan_movements(junction_id, ends, first_road_id, params, ramp, banned)
    built = []
    for m in movements:
        a, b = by_edge[m.from_edge], by_edge[m.to_edge]
        road, path = _connecting_road(m, a, b, plane, params.lane_bulge)
        kind = path.kind
        if paths is not None:
            ss = np.linspace(0.0, path.length, max(2, int(np.ceil(path.length / PATH_STEP)) + 1))
            paths[m.connecting_road] = np.array([path.point(float(s))[:2] for s in ss])
        roads.append(road)
        m = replace(m, path=kind)
        built.append(m)
        conn = xodr.Connection(m.from_road, m.connecting_road, xodr.ContactPoint.start)
        conn.add_lanelink(m.from_lane, -1)
        junction.add_connection(conn)
    return junction, roads, built


PATH_STEP = 1.0  # sampling of a turn path handed out for right of way [m]


def _connecting_road(m: Movement, a: RoadEnd, b: RoadEnd, plane: Optional[JunctionPlane] = None,
                     bulge: float = 0.0) -> tuple[xodr.Road, TurnPath]:
    """The connecting road of movement m from a to b. Its lane widens from a's lane width
    to b's, plus bulge [m] mid-way (4 bulge s (L - s) / L^2, half on each side): side by side
    connecting lanes are fitted separately and drift apart by a few cm between their
    shared end points; the bulge makes them overlap there instead of leaving a gap."""
    path = turn_path(a.lane_pose(m.from_lane, incoming=True), b.lane_pose(m.to_lane, incoming=False))
    planview = xodr.PlanView()
    for geometry, pose in path.geometries:
        planview.add_fixed_geometry(geometry, pose.x, pose.y, pose.hdg)
    length = path.length

    w0, w1 = a.lane_width, b.lane_width
    dw = (w1 - w0) / length
    k = 4.0 * bulge / length  # width w0 + dw s + k s - k s^2 / L
    center = xodr.Lane()
    section = xodr.LaneSection(0, center)
    lane = xodr.Lane(xodr.LaneType.driving, a=w0, b=dw + k, c=-k / length)
    lane.add_link("predecessor", m.from_lane)
    lane.add_link("successor", m.to_lane)
    section.add_right_lane(lane)
    lanes = xodr.Lanes()
    lanes.add_lanesection(section)
    lanes.add_laneoffset(xodr.LaneOffset(0, w0 / 2, (dw + k) / 2, -k / length / 2))

    road = xodr.Road(
        m.connecting_road,
        planview,
        lanes,
        road_type=m.junction_id,
        name=f"j{m.junction_id}_{m.kind}_{m.from_road}_{m.from_lane}_{m.to_road}_{m.to_lane}",
    )
    road.add_predecessor(xodr.ElementType.road, m.from_road, _CONTACT[a.contact])
    road.add_successor(xodr.ElementType.road, m.to_road, _CONTACT[b.contact])
    road.add_type(ROAD_TYPE, speed=turn_speed(path, min(a.speed_limit, b.speed_limit)), speed_unit="m/s")
    if plane is not None:
        elevation, superelevation = path_profiles(path.point, path.length, path.breaks, plane)
        for rec in elevation:
            road.add_elevation(*rec)
        for rec in superelevation:
            road.add_superelevation(*rec)
    return road, path


POLY3_SAMPLES = 65  # curvature samples of a paramPoly3 fallback


@dataclass(frozen=True)
class TurnPath:
    """A connecting road's reference line (its lane centre)."""

    geometries: list[tuple[xodr.geometry._BaseGeometry, Pose]]
    length: float
    max_curvature: float  # [1/m]
    kind: PathKind
    pieces: Optional[list[Piece]] = None  # line / clothoid paths
    poly: Optional[Poly3Curve] = None  # the paramPoly3 fallback, from geometries[0]'s pose

    @property
    def breaks(self) -> list[float]:
        """Station where each geometry starts."""
        if self.pieces is None:
            return [0.0]
        return list(np.cumsum([0.0] + [p.length for p in self.pieces[:-1]]))

    def point(self, s: float) -> tuple[float, float, float, float]:
        """(x, y, heading, curvature) at station s."""
        if self.pieces is not None:
            for piece in self.pieces:
                if s <= piece.length + 1e-9 or piece is self.pieces[-1]:
                    ds = min(max(s, 0.0), piece.length)
                    x, y = piece.xy(ds)
                    return float(x), float(y), float(piece.heading(ds)), float(piece.curvature(ds))
                s -= piece.length
        start = self.geometries[0][1]
        u, v = self.poly.u, self.poly.v
        p = min(max(s / self.length, 0.0), 1.0)
        pu, pv = (sum(c * p ** k for k, c in enumerate(w)) for w in (u, v))
        du, dv = (sum(k * c * p ** (k - 1) for k, c in enumerate(w) if k) for w in (u, v))
        ddu, ddv = 2 * u[2] + 6 * u[3] * p, 2 * v[2] + 6 * v[3] * p
        cos, sin = math.cos(start.hdg), math.sin(start.hdg)
        kappa = (du * ddv - dv * ddu) / math.hypot(du, dv) ** 3
        return (start.x + pu * cos - pv * sin, start.y + pu * sin + pv * cos,
                start.hdg + math.atan2(dv, du), kappa)


def piece_geometry(piece: Piece) -> xodr.geometry._BaseGeometry:
    """The OpenDRIVE geometry of a line / arc / spiral piece."""
    if piece.kind == "line":
        return xodr.Line(piece.length)
    if piece.kind == "arc":
        return xodr.Arc(piece.k0, length=piece.length)
    return xodr.Spiral(piece.k0, piece.k1, length=piece.length)


def turn_path(start: Pose, end: Pose) -> TurnPath:
    """Lane-centre path through a junction from start to end.

    A <line> when end lies straight ahead with the same heading. Otherwise
    three clothoids (G2 Hermite interpolation, kadmos.geometry.clothoid) with
    zero curvature at both ends, matching the straight road ends there, so
    curvature is continuous into and out of the junction. If the solver
    finds no good path, a cubic Hermite paramPoly3 (G1 only) is the fallback.
    """
    pose, length = segment_start((start.x, start.y), (end.x, end.y))
    if (
        abs(wrap_angle(end.hdg - start.hdg)) < 1e-9
        and abs(wrap_angle(pose.hdg - start.hdg)) < 1e-9
    ):
        return TurnPath([(xodr.Line(length), start)], length, 0.0, "line", [Piece(start, length)])
    pieces = g2_hermite(start, 0.0, end, 0.0)
    if pieces is not None:
        return TurnPath([(piece_geometry(p), p.start) for p in pieces], sum(p.length for p in pieces),
                        max(max(abs(p.k0), abs(p.k1)) for p in pieces), "clothoid", pieces)
    curve = hermite_poly3(start, end)
    geometry = xodr.ParamPoly3(*curve.u, *curve.v, prange="normalized", length=curve.length)
    return TurnPath([(geometry, start)], curve.length, _poly3_max_curvature(curve), "poly3", poly=curve)


def _poly3_max_curvature(curve) -> float:
    p = np.linspace(0.0, 1.0, POLY3_SAMPLES)
    u, v = curve.u, curve.v
    du, dv = u[1] + 2 * u[2] * p + 3 * u[3] * p * p, v[1] + 2 * v[2] * p + 3 * v[3] * p * p
    ddu, ddv = 2 * u[2] + 6 * u[3] * p, 2 * v[2] + 6 * v[3] * p
    return float(np.max(np.abs(du * ddv - dv * ddu) / np.hypot(du, dv) ** 3))


def turn_speed(path: TurnPath, limit: float, design: DesignParams = DesignParams()) -> float:
    """Posted speed of a connecting road [m/s]: the roads' limit, or the advisory
    speed of the turn's tightest radius where that is lower (flat junction)."""
    if path.max_curvature < 1e-9:
        return limit
    radius = 1.0 / path.max_curvature
    if design_lib.max_speed(radius, 0.0, design) >= limit:
        return limit
    return min(limit, design_lib.advisory_speed(radius, 0.0, design))
