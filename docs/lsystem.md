# lsystem: city generator

`kadmos/generators/lsystem.py` grows a city's roads with the loop from
Parish & Müller, *Procedural Modeling of Cities* (2001). It is the only city
generator. It covers plain and Manhattan-style grids, curved and organic
streets, blended street patterns, cul-de-sacs, roundabouts, and freeways on
input maps. Every feature beyond the plain grid is off by default and draws
from its own random sub-stream, so enabling one leaves the rest of a network
unchanged.

The generator interface and how parameters are set are described in
[Generators](generators.md). The resulting graph is described in
[RoadGraph](road-graph.md).

```bash
python -m cli pipeline lsystem --set start=[0,0] --set extent=[2250,720]
python -m cli pipeline lsystem --preset manhattan_like --seed 1
python -m cli pipeline lsystem --preset paris
python -m cli pipeline lsystem --preset mixed_city --maps
python -m cli pipeline lsystem --preset highway_corridor --maps
```

## Presets

One preset per street pattern, plus the cities for input maps. A preset is
only a named set of parameters: any other layout is the same parameters set
with `--set` or a `--params` file ([Generators](generators.md)).

| Preset | Pattern | Goal | What it grows |
|--------|---------|------|---------------|
| `manhattan_like` | grid | grid | Midtown: 10 avenues 250 m apart and 30 streets 80 m apart, both alternating one-way (2 lanes each), rotated 29°, 11.2 m/s (25 mph), a ring road |
| `paris` | radial | field | A six-spoke star with rings, a grid outside, up to 7 roads at a node |
| `organic_town` | organic | field | Organic 0.8, staggered crossings, some roundabouts |
| `hill_town` | contour | field | Contour streets that follow the slopes everywhere (no style map), slightly bowed. For `--maps` |
| `suburb` | suburb | field | Suburb pattern only, 30 km/h streets, bulbs at 90 % of dead ends, some roundabouts |
| `skewed_grid` | skew | field | Streets meet avenues at 60–90°, in patches |
| `city` | noisy grid | grid | 3000 × 2400 m noisy grid, `min_angle_deg` 40 so streets can leave curved highways, lanes from demand. For `--maps` |
| `highway_corridor` | noisy grid | grid | `city` with straight freeways, diamond interchanges every 1000 m, lane adds and drops. For `--maps` |
| `mixed_city` | all | field | Districts of every pattern from a style map, connectors, staggers, roundabouts, lanes from demand. For `--maps` |

Layouts without a preset of their own:

| Layout | Parameters |
|--------|------------|
| Exact 10 × 10 lattice from a corner | `--set start=[0,0] --set extent=[2250,720]` (default 250 × 80 m blocks) |
| Plain grid of `n_x` × `n_y` lines | `--set start=[0,0] --set extent=[W,H]` with `grid_extent(n_x, n_y, block_size)` |
| Noisy grid without maps | `--preset city` (without `--maps`) |
| Curved streets | `--preset organic_town`, or any preset with `--set curve_tortuosity=1.05` |

The [dead-end pass](#dead-ends-and-road-bodies) removes almost all traffic
traps; for the rest, or with `--set dead_ends=false`, pass `--allow-traps`
([Validation](validation.md#traffic-connectivity)).

## How growth works

Everything happens in a local frame with the lower-left corner of `extent` at
the origin. The result is rotated by `rotation_deg` and moved to `origin` at
the end.

**Main loop.** Proposed segments wait in a priority queue ordered by time,
with a FIFO tie-break for determinism. Each popped proposal passes through
the **local constraints**, which may shorten, redirect or reject it:

1. **Bounds:** endpoints outside the area are dropped.
2. **Intersect:** a segment crossing a road stops at the first crossing,
   which becomes a junction (the crossed road is split).
3. **Snap:** an end within `snap_radius` of a node ends on that node. An end
   within `snap_radius` of a road ends on the road (split).
4. **Acceptability:** a segment is rejected if any of these fail:
   - it is at least the minimum length and doesn't duplicate a road;
   - it is at least `min_angle_deg` from every road at either end;
   - it crosses no other road;
   - the split pieces stay at least `min_segment_length`.

An accepted segment with a free end asks the **global goal** for follow-ups:

- **`grid`** (default): continue straight (time + 1) and, with probability
  `branch_prob`, branch perpendicular both ways (time + `branch_delay`).
  Headings are pulled back to the grid axes on every step, so
  `angle_jitter_deg` adds noise without drift.
- **`field`**: follow a blend of street patterns
  ([below](#pattern-fields-global_goal-field)).

On a population map, **highways** (`highway_*`) grow first. Spatial hashing
keeps neighbour queries fast. Growth stops after `max_segments`. Lanes and
speeds come afterwards from the [road hierarchy](#road-hierarchy).

At the end, the graph passes through the enabled
[transforms](generators.md#graph-transforms) and the
[repair](generators.md#repair-edges-too-short-for-their-junctions).

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `global_goal` | `grid` | `grid` or `field` |
| `extent`, `origin`, `rotation_deg` | (1000, 600), (0, 0), 0 | Area size [m] and placement |
| `start` | (0.5, 0.5) | Seed point, as a fraction of `extent` |
| `block_size` | (250, 80) | Segment length along local x / y [m] |
| `branch_prob`, `branch_delay` | 1.0, 3 | Branching chance and queue delay |
| `angle_jitter_deg`, `length_jitter` | 0, 0 | Heading noise (std, deg) and relative length noise |
| `snap_radius`, `min_segment_length`, `min_angle_deg` | 15, 30, 30 | Local constraints [m, m, deg] |
| `max_segments` | 20000 | Safety cap |
| `lane_width` | 3.5 | Lane width of arterials, collectors and the ring road [m] |
| `minor_lane_width` | 3.0 | Lane width of local roads [m] |

## Road hierarchy

A road's lanes follow the job it does in the network (`kadmos/generators/hierarchy.py`, step `hierarchy: strokes`):

1. **Strokes.** Edges are joined into continuous roads. At a node with two
   roads, both belong to the same road, however sharp the bend. At a node with
   three or more, arms pair up straightest first while they turn less than
   `stroke_max_deflection_deg`.
2. **Rank.** Each stroke scores Σ edge length × edge betweenness: the share
   of shortest paths (by length) through the edge, sampled from
   `betweenness_samples` seeded source nodes.
3. **Classes.** The best strokes are **arterials** until they hold
   `arterial_share` of the road length, then **collectors** up to
   `collector_share` more; the rest are **local** roads. Highways and the
   ring road keep their own lanes and take no part.
4. **Lanes from demand** (`demand_lanes`, on in the `city` and `mixed_city`
   presets). Within collectors, strokes are sorted by
   demand: the length-weighted mean over their edges of betweenness ×
   population density (sampled on the population map; betweenness alone
   without one). The busiest get `busy_collector_lanes` until they hold
   `busy_share` of the collectors' length. Demand changes lanes only, not the
   class; arterials keep 2 + 2 (3 + 3 main roads looked too wide).

Every edge of a stroke gets its class, lanes, lane width and speed, so lane
counts change only at junctions with three or more roads. Arterials and
collectors are `avenue` edges (priority, centre line), local roads
`street` edges with narrower lanes (`minor_lane_width`). With HD maps,
arterials (2 + 2) get a 2 m median, highways (3 + 3, wider lanes) a 3 m one
([cross-sections](geometry.md#cross-sections)).

| Level | Class | Lanes | Lane width | Speed |
|-------|-------|-------|------------|-------|
| Highway (fixed) | `highway` | 3 + 3 | 3.75 m | 80 km/h, freeways 100 km/h |
| Arterial, ring road | `avenue` | 2 + 2 | 3.5 m | 50 km/h |
| Collector | `avenue` | 1 + 1 (busiest 2 + 2) | 3.5 m | 45 km/h |
| Local | `street` | 1 + 1 | 3.0 m | 40 km/h |

The busiest lanes apply with `demand_lanes` only. One-way edges
(`oneway_pattern`) keep their direction with all lanes forward (the level's
lanes, also on a busy stroke), and asymmetric lane tuples are oriented along
the stroke.

Only highways have more than 2 lanes each way. `LSystemParams` rejects a
`major_lanes`, `minor_lanes`, `collector_lanes`, `busy_collector_lanes` or
`ring_lanes` entry above 2, and with an `alternating` one-way pattern also a
`major_lanes`, `minor_lanes` or `collector_lanes` sum above 2 (a one-way road
gets all its level's lanes); the [lane-count
check](validation.md#lane-counts) guards the `.xodr`.

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `major_lanes`, `major_speed` | (2, 2), 13.9 | Arterials [m/s] |
| `collector_lanes`, `collector_speed` | (1, 1), 12.5 | Collectors [m/s] |
| `minor_lanes`, `minor_speed` | (1, 1), 11.1 | Local roads [m/s] |
| `stroke_max_deflection_deg` | 35 | Arms of one road at a junction turn less than this [deg] |
| `arterial_share`, `collector_share` | 0.15, 0.25 | Shares of the road length |
| `betweenness_samples` | 200 | Sampled source nodes; 0 = exact |
| `demand_lanes` | false | Lanes from demand (step 4) |
| `busy_collector_lanes` | (2, 2) | Lanes of the busiest collectors |
| `busy_share` | 0.3 | Share of the collectors' length that is busy |

## Grids

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `oneway_pattern` | (none, none) | (avenues, streets): `none` or `alternating` |
| `boundary` | `none` | `ring`: a two-way ring road around the area |
| `ring_offset`, `ring_lanes` | 60, (2, 2) | Ring distance outside the area [m], and its lanes |

- **Grid lines.** Each proposal carries the index of its grid line.
  Continuations keep it, and a branch takes the index of the line through its
  node, counted in block sizes from the seed point's line (index 0).
- **One-way (`alternating`).** Even lines run along the axis and odd lines
  against it. A one-way road puts *all* its lanes forward (the sum of the lane
  tuple). A lane tuple with a 0, such as `(2, 0)`, is one-way even under
  `none`.
- **Ring.** Every road ending within the largest block size of the area's
  edge continues straight out to the ring, so traffic never dead-ends at the
  grid's edge. An extension is left out if it would:
  - cross a road; or
  - end closer than `min_segment_length` to a ring corner or to the previous
    extension.

  The ring ignores input maps.
- **Sizes as counts.** `grid_extent(n_x, n_y, block_size)` gives the extent
  of a grid of `n_x` avenues and `n_y` streets grown from `start: [0, 0]`.

```bash
python -m cli pipeline lsystem --set start=[0,0] --set extent=[1500,560] \
    --set rotation_deg=15 --set angle_jitter_deg=2 --set boundary=ring
```

## Bowed streets

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `curve_tortuosity` | 1.0 | Target length / chord of a street; 1 = straight |

With `curve_tortuosity` > 1 (Aliaga et al.), each street between two nodes
gets a **bow node** placed sideways at its middle, so that length / chord
reaches the target. The bow must cross no road, keep `snap_radius` from
other nodes and stay on legal ground. It works with both goals. Streets that
follow the terrain or wander organically come from the field goal's
`contour`, `organic` and `suburb` patterns ([below](#pattern-fields-global_goal-field)).

The builder turns these bend nodes into smooth curves
([Road geometry](geometry.md#fitted-roads)).

## Pattern fields (`global_goal: field`)

`kadmos/generators/patterns.py`, after Chen et al. (2008, sec. 5) and
Parish & Müller's pattern rules (sec. 3.2.2).

Each pattern gives, at every point, a direction field as a symmetric tensor.
Avenues follow its major direction, and streets the minor one, 90° to it.
Tensors don't care about a road's direction, so patterns blend as a weighted
sum without wrap-around artefacts.

| Pattern | Directions |
|---------|------------|
| `grid` | One direction everywhere (`grid_angle_deg` from the local axes); New York |
| `radial` | Avenues towards the nearest centre (spokes), streets around it (rings); Paris |
| `organic` | The grid turned by smooth Perlin noise, up to `organic_max_deg`, bends of `organic_scale` |
| `contour` | Avenues along the terrain contour, weighted by slope (full from 8 %), grid on flat ground; San Francisco |
| `suburb` | Like organic but curvier, with `suburb_block_size`, `suburb_branch_prob` and `suburb_end_prob` |

**Weights** come from one of two sources:

- `pattern_weights`, where the radial weight falls off as a Gaussian of
  `radial_radius` around `radial_center`; or
- on input maps, a [style map](maps.md#style-zones-street-patterns-per-district),
  where neighbouring districts blend over `style_blend_width`, each grid at
  its district's angle. With `style_map: false` the pipeline builds no style
  map and `pattern_weights` hold everywhere (`hill_town`: contour only).

**How it grows:**

- **Streamlines.** A segment's heading is the field direction at its
  midpoint, the one closest to the proposal's heading. Using the midpoint
  keeps rings round.
  - A continuation turns at most as far as its bend's design radius allows.
  - A branch starts along the other direction.
  - Lengths and the branch probability are the patterns' blended values.
- **Stars.** Every radial centre in the area (radial weight ≥ 0.5) gets
  `radial_spokes` avenues: a star junction (étoile).
- **Skew** (Chen's rotation field). Streets turn away from 90° to the
  avenues by 0 to `skew_deg`, in patches of `skew_scale`, which gives Y and K
  junctions.
- **Organic knob** `organic` ∈ [0, 1]. It moves that share of the grid weight
  to the organic pattern. Headings within (1 − `organic`) · `snap_deg` of the
  plain field snap to it (TownSim's snap knob). So 0 keeps exact grids, and 1
  is fully organic.
- Without a style map, the field needs only `start` and `extent`, so it
  works without maps.

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `pattern_weights` | (1, 0, 0, 0, 0) | grid, radial, organic, contour, suburb (without a style map) |
| `grid_angle_deg` | 0 | Grid turn from the local axes [deg] |
| `radial_center`, `radial_radius`, `radial_spokes` | (0.5, 0.5), 0, 6 | Centre (fraction of extent), Gaussian radius [m] (0 = none), star avenues |
| `organic`, `organic_max_deg`, `organic_scale` | 0, 45, 600 | Knob, largest turn [deg], bend size [m] |
| `skew_deg`, `skew_scale` | 0, 1500 | Largest street skew [deg], patch size [m] |
| `snap_deg` | 15 | Snap window at `organic` 0 [deg] |
| `suburb_block_size`, `suburb_branch_prob`, `suburb_end_prob` | (120, 60), 0.6, 0.25 | Suburb pattern's block size, branching, and chance a street ends at a node |
| `style_blend_width` | 300 | District blend width [m] |
| `style_map` | true | On input maps, read the style map; false: `pattern_weights` everywhere |

## Dead ends and road bodies

Local constraints that look at a road's width, not only its centre line, and
a clean-up of dead ends after growth (Parish & Müller's "extend" rule).

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `body_check` | true | Keep road bodies apart while growing |
| `side_width` | 2.5 | Room assumed beside each non-highway road's driving lanes while growing [m] |
| `min_block_depth` | 15 | Extra gap between near-parallel roads [m] |
| `parallel_deg` | 20 | Roads closer than this in heading are near-parallel [deg] |
| `dead_ends` | true | Extend, trim or bulb the dead ends after growth |
| `dead_end_reach` | 1.5 | An extension reaches this many (largest) block lengths |
| `dead_end_trim` | 1.0 | Stubs shorter than this many (smallest) block lengths go |

- **Bodies.** While growing, classes are not known yet, so every road but a
  highway or the ring is taken as a local road: half width = its driving
  lanes plus `side_width`; highways get their lanes plus 3 m.
  - A proposal passing within `snap_radius` of an existing node ends at that
    node (before a later crossing), so no road passes a dead end at a few
    centimetres.
  - A proposal whose body comes closer than the two half widths to a road it
    does not join is dropped; near-parallel roads need `min_block_depth` more.
  - The minimum angle at a node grows with the widths: two bodies must part
    within `min_segment_length` of the node.
- **Dead ends** (after growth and the connectors, every road but highways;
  suburb streets, meant to end, stay):
  1. **Extend** straight on up to `dead_end_reach` block lengths to the first
     road, else to the nearest node within 60° of straight on, if the
     segment passes the local constraints and the maps (water, vegetation,
     grade).
  2. **Trim** a road shorter than `dead_end_trim` block lengths back to its
     junction. A road cut off by the edge of the area (it cannot go on
     `min_segment_length` without leaving it) goes back to its junction
     whatever its length, in suburbs too, unless `boundary: ring` collects it.
  3. **Bulb**: every dead end left gets a [cul-de-sac bulb](#connectivity-and-cul-de-sacs)
     where one fits (all classes but highways).
  4. **Cut**: a dead end still left (no room for a bulb, or a highway
     stopping inside the area) goes back to its junction, unless that would
     leave the junction with two roads that do not run on as one (a class or
     lane change, a one-way ramp); those few stay as traps.
- **Exits:** dead ends whose road would leave the area within the largest
  block size (in practice, highways running off the map) are listed in
  `metadata.exits`; they stay, and the [traffic check](validation.md#traffic-connectivity)
  does not count them as traps. Each runs on straight to the edge of the
  area; one that can't (water, it would need a bridge, or a road in the way)
  is cut back like any other dead end, or stays an exit if the cut must keep it.
  A highway that can't stays an exit where it is: cutting it back would turn the
  highway behind it into an avenue up to the next junction, still crossing the
  streets it passed over without a junction.
- The map presets `city`, `hill_town` and `highway_corridor` turn on the
  connector pass (`detour_ratio: 2.5`).

## Connectivity and cul-de-sacs

Two knobs between a well-connected grid and a tree of cul-de-sacs:

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `detour_ratio` | 0 (off) | Connect nodes whose trip over the network is more than this × their distance; ≥ 1 |
| `connect_radius` | 300 | How far a connector may reach [m] |
| `culdesac_prob` | 0 | Chance of a turn-around bulb at a street's dead end |
| `suburb_culdesac_prob` | 0.7 | The same in suburbs, weighted by the suburb share |
| `culdesac_radius`, `culdesac_speed` | 15, 8.3 | Bulb radius [m] and speed [m/s] |

- **Connectors** (Lechner et al. 2003). After growth, nodes look for a
  partner to join, dead ends first and then the rest in random order.
  - The partner is the nearest node within `connect_radius` that is more than
    `detour_ratio` times farther over the network than in a straight line.
  - The new segment must pass the local constraints and the maps.
  - A ratio near 1 closes almost every gap, and a large one closes only the
    worst detours.
- **Cul-de-sac bulbs** (`transforms/culdesac.py`). A street's dead end
  becomes a teardrop.
  - **Shape.** The end node joins a one-lane, one-way loop of 6 nodes, driven
    counter-clockwise (right turn in, island on the left). The two loop arms
    leave at 120°, a symmetric Y junction. Cars can turn around, so the dead
    end is no longer a trap.
  - **Room.** If something lies within the bulb (plus a lane and 2 m), the end
    node moves back along the street by one radius. This repeats up to three
    times while 30 m of street remain; otherwise the dead end stays.
  - Bulbs must lie inside the area and on legal ground.

## Junction variety

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `stagger_prob` | 0 | Chance a 4-way crossing becomes two offset T junctions |
| `stagger_offset` | 35 | Distance between the two T junctions [m] |
| `max_degree` | 5 | Most roads the repair may join when it merges two nodes |

- **Many legs.**
  - Stars at radial centres; with `max_degree` 7 the repair keeps 6- and 7-leg
    junctions.
  - 5-leg junctions where connectors or snaps join an existing junction.
  - Skew from `skew_deg`.
- **Staggered crossings** (`transforms/stagger.py`). One arm of a crossing
  road moves `stagger_offset` along the through road (the pair with more
  lanes), which is split there. This is undone where the moved arm would:
  - cross a road;
  - meet another road closer than `min_angle_deg`; or
  - leave less than 10 m of road between the two T junctions after their trims.

## Roundabouts

`transforms/roundabout.py`, radii after the FHWA roundabout guide.

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `roundabout_prob` | 0 | Chance a 3–5-way junction becomes a roundabout, where it fits |
| `roundabout_radius` | 25 | Single-lane ring, centre line [m] |
| `roundabout_radius_avenue` | 32 | Two-lane ring, when an avenue or a 4-lane road meets the junction [m] |
| `roundabout_speed` | 8.3 | On the ring [m/s] |

**Shape.** The junction node is replaced by a one-way ring driven
counter-clockwise:

- each road is cut back to an entry node on the ring;
- there is a bend node at least every 60° between entries;
- entries are 3-way junctions, so traffic turns right onto the ring and right
  off it, and a U-turn is a lap.

**Candidates** need their roads at least 50° apart and no highway.

**Fit.** A roundabout is only built where all of it fits:

- every road keeps 5 m after both its trims;
- every ring arc keeps 5 m between its entries' trims;
- no ring bend becomes a junction when fitted with the builder's alignment
  (inner lane radius under `min_lane_radius`). Otherwise the radius is tried
  25 % larger once;
- the ring, plus its lanes and 3 m, touches no other road and stays inside the
  area and on legal ground.

## Growing on input maps

With a `MapSet` (`pipeline --maps` or `--map-file`), growth follows the
paper's global goals and local constraints (sec. 3.2–3.3). Each map is
optional, and without maps the output is exactly the growth above. The
`grid` goal ignores a style map.

**Phase 1: highways.** This phase runs only with a population map and
`highways: true`. The seed shoots 16 rays and starts two highways: one in the
most populated direction, and one in the best direction at least 90° away.
At each free highway end:

1. **Global goal (population).** A fan of `highway_rays` directions within
   ±`highway_max_turn_deg` of the heading is ranked by Σ population /
   distance over `highway_ray_samples` samples up to `highway_ray_length`
   (the paper's Figure 4).
2. **Local constraints**, checked in rank order. The first direction that
   passes wins:
   - **water:** a segment may cross one stretch of water up to
     `max_bridge_length`. It is stretched to the far shore, and its edge is
     listed in `metadata["bridges"]`;
   - **grade:** at most `highway_max_grade` (or `max_grade`) on land;
     bridges are level;
   - **density:** the first segment of a highway (from the seed point or a
     branch) must end where `highway_min_density` people live. A running
     highway goes on through empty land and forest to the area edge, water
     it cannot bridge, or a hill too steep to climb, so it never ends inside
     the area just because nobody lives ahead;
   - **detour:** if nothing in the fan passes, directions up to
     ±`highway_max_detour_deg` are tried, smallest turn first. The highway
     goes around a lake or along a hill (the paper's "rotate the segment
     within a maximal angle");
   - then the usual intersect, snap and angle checks. A highway that meets
     another road stops there.
3. **Follow-ups.**
   - The highway continues (time + 1).
   - On each side it branches into a new highway with `highway_branch_prob`
     (time + `highway_branch_delay`).
   - With `branch_prob` it spawns a street along the grid axis (or field
     direction) closest to its normal. That street waits for phase 2.

**Phase 2: streets.** Normal growth, seeded at the start point and at every
street a highway spawned, with extra checks:

- **terrain:** a street entering water (or vegetation, with
  `avoid_vegetation`) is cut back to the last legal sample, if at least
  `prune_factor` of its length (and `min_segment_length`) remains. Otherwise
  it is dropped. A pruned street doesn't continue but may branch, so streets
  line the shore. A segment that snaps across water is rejected too;
- **population:** streets stop where the density is below
  `street_min_density`;
- **grade:** no 25 m stretch steeper than `max_grade`. Shorter bumps count as
  graded away.

If the seed point lies in water or vegetation, it moves to the nearest legal
cell with room around it (80 % legal ground within a block length), else to
the nearest legal cell: on a river bank the first streets would run into the
water, and with freeways no street could start anywhere else. Maps are sampled every half of the finest cell size.

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `highways` | true | Grow highways first (needs a population map) |
| `highway_length` | 150 | Segment length [m] |
| `highway_rays`, `highway_max_turn_deg`, `highway_max_detour_deg` | 7, 25, 60 | Direction fan and detour [deg]; turn ≤ detour < 90 |
| `highway_ray_length`, `highway_ray_samples` | 800, 8 | Population rays [m] |
| `highway_branch_prob`, `highway_branch_delay` | 0.1, 6 | New highways per side and segment |
| `highway_min_density` | 1500 | Highways start and branch only where this many live [people/km²] |
| `highway_lanes`, `highway_lane_width` | (3, 3), 3.75 | Lanes and lane width [m] |
| `highway_speed`, `freeway_speed` | 22.2, 27.8 | Speed of at-grade highways, and of freeways (`highway_crossings: separated`) [m/s] |
| `max_bridge_length` | 250 | Longest water crossing [m] |
| `highway_spacing` | 0 (300 in `city`, `mixed_city`, `highway_corridor`) | A new highway segment keeps this far from a near-parallel highway beside it (within `parallel_deg`, overlapping it along its direction, not joined to it); 0 = off [m] |
| `street_min_density` | 500 | Streets stop below this [people/km²] |
| `avoid_vegetation` | true | Streets stay out of parks and forest |
| `prune_factor` | 0.4 | Share of a street that must remain after pruning |
| `max_grade` | 0.15 | Max rise / run over 25 m; 0 = no limit |

```bash
python -m cli pipeline lsystem --preset city --maps \
    --map-set terrain.coast_strength=0.8 --map-set population.n_centers=4 --set max_grade=0.2
```

### Freeways and interchanges

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `highway_crossings` | `at_grade` | `at_grade`: streets meet highways at junctions. `separated`: highways are freeways |
| `highway_max_grade` | 0 | Steepest highway over 25 m; 0 = `max_grade` |
| `interchanges` | false | Diamond interchanges on freeways (needs `separated`) |
| `interchange_spacing` | 1200 | Least distance between interchanges [m] |
| `highway_lane_change_prob` | 0 | Chance a highway stretch gets one more lane each way: a lane add and a lane drop |

- **Freeways** (`separated`). Streets ignore highways in the intersect,
  snap and crossing checks, so they pass under them without a junction.
  - Streets cross at least 30° from parallel and never end within a highway's
    corridor (half width plus `snap_radius`).
  - Highways spawn no streets, so streets reach them only at the seed point
    and at interchanges.
  - The crossings become overpasses after the drape
    ([grade separation](heights.md#3-grade-separation-overpasses)).
- **Interchanges.** Slots are chosen after the highways grow and before the
  streets.
  - **Where:** along straight highway stretches (within 20 m of a straight
    line), `interchange_spacing` apart, inside the area, on legal ground, away
    from other highways and the seed point.
  - **Reserved space:** each slot gets a crossing avenue under the highway and
    a zone streets may not enter. Streets start from the avenue's ends, so the
    city reaches the freeway through the interchanges.
  - **Building:** after growth, a [diamond](generators.md#interchanges) is
    built at each slot. Highways stop where they meet, so they never cross
    each other and need no highway-to-highway interchange.

```bash
python -m cli pipeline lsystem --preset city --maps --set highway_crossings=separated
```
