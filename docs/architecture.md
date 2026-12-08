# Architecture

KADMOS generates road networks. A network starts as a generator's abstract
graph and ends as an esmini-ready OpenDRIVE file, the product, and optionally
a 3D scene (ground and buildings) for viewing it in esmini.

## Pipeline

```mermaid
flowchart LR
    MP["Map generators<br/>terrain → elevation →<br/>population → style"] -->|MapSet| G
    MF[(".npz<br/>--map-file")] -->|MapSet| G
    G["Generator<br/>lsystem"] -->|RoadGraph| H["Heights<br/>align, drape,<br/>grade separation"]
    MP -.-> H
    H -->|RoadGraph| J[(".json")]
    J --> B["OpenDRIVE<br/>builder"]
    B --> X[(".xodr +<br/>.roadmap.json")]
    X --> V{"validators<br/>drive-check"}
    J --> SC["Ground +<br/>buildings"] --> OS[(".osgt")]
    X --> SC
    SC --> GLB[(".glb<br/>Blender")]
    MP -.-> SC
    X --> E["esmini view<br/>(presentation)"]
    OS -.-> E
```

| Stage | Input → output | Code | Docs |
|-------|----------------|------|------|
| Maps | params + grid + seed → `MapLayer` (`.npz` + `.png`) | `kadmos/maps/` | [Input maps](maps.md) |
| Generate | params + seed (+ `MapSet`) → `RoadGraph` | `kadmos/generators/` | [lsystem](lsystem.md), [Generators](generators.md) |
| Align | `RoadGraph` + maps → bend radius caps | `kadmos/maps/align.py` | [Heights](heights.md#1-align-bends-that-leave-legal-ground) |
| Drape | `RoadGraph` + elevation (+ terrain) → heights, bridges | `kadmos/maps/drape.py` | [Heights](heights.md#2-drape-heights-from-the-elevation-map) |
| Separate | `RoadGraph` → overpasses where roads cross without a junction | `kadmos/geometry/grade_separation.py` | [Heights](heights.md#3-grade-separation-overpasses) |
| Annotate (HD maps) | `RoadGraph` + population (+ style) → cross-section profiles, junction control | `kadmos/maps/annotate.py` | [Input maps](maps.md#annotate-profiles-and-control-from-the-maps) |
| Build | `RoadGraph` → `.xodr` + `.roadmap.json` | `kadmos/opendrive/` (shape from `kadmos/geometry/`) | [OpenDRIVE builder](opendrive.md), [Road geometry](geometry.md) |
| Validate | `RoadGraph` / `.xodr` → errors | `kadmos/validate/` | [Validation](validation.md) |
| Drive-check | `.xodr` + sidecar → pass/fail per movement and lane | `kadmos/sim/drive_check.py` | [Validation](validation.md#drive-check) |
| Scene | `.xodr` + `RoadGraph` + maps → ground, structures, junction surface and buildings `.osgt`; with the roads `.glb` (Blender) | `kadmos/scene/` | [3D scene](scene.md) |

`python -m cli pipeline` runs the stages in this order; the lane plot, the scene
and the drive-check, which read only the built `.xodr` and the graph, run side by
side ([pipeline](cli-reference.md#pipeline)). Every stage also has
its own command ([CLI reference](cli-reference.md)), and is checked right after
it runs ([stage checks](validation.md#stage-checks)).

### How maps enter

Maps are inputs to a generator, never to the builder:

1. A generator that reads maps (`uses_maps = True`; only `lsystem` so far)
   reports its area with `map_bounds(params)`.
2. The CLI builds the requested maps on a grid covering that area plus
   `maps.grid.margin`, or loads them with `--map-file`.
3. The maps are built in a fixed order, terrain → elevation → population →
   style. Each one sees the earlier ones, so the stack agrees with itself.
4. The generator gets them as one `MapSet` (any layer may be missing).

A generator without `uses_maps` gets no maps. Maps requested for it are built
afterwards around the finished network, for reference only. Without maps,
`lsystem` produces exactly the same graph as before maps existed.

### How heights travel

The builder knows nothing about maps. Heights reach it through the RoadGraph:
the drape writes `Node.z`, `Edge.profile` and `Edge.bridges`.
The builder fits them into `<elevationProfile>`, `<superelevation>` and
`<bridge>`. A graph without heights gives a flat `.xodr`.
Details are in [Heights](heights.md).

## Design rules

1. **The RoadGraph is the only interface between generation and OpenDRIVE.**
   Generators never import OpenDRIVE code. The builder doesn't know which
   generator made the graph. A new generator therefore gets `.xodr` output,
   validation and scenarios for free. Road *shape* lives in the neutral
   `kadmos/geometry/` package, which both sides may use.
2. **Map kinds form a linear pipeline and are pluggable.** A map generator
   reads only earlier kinds, never a RoadGraph, and gives its standalone
   result without them. Each kind has its own registry. An `image`
   generator or `--map-file` can replace any procedural one.
3. **Every stage runs from the CLI and can be tested on its own.** Stages
   exchange files (`.json`, `.npz`, `.xodr`, `.roadmap.json`, `.osgt`).
4. **Output is deterministic.** The same parameters and seed give
   byte-identical files.
   - Randomness comes only from `numpy.random.default_rng(seed)`, with draws in
     a fixed order. Optional features draw from their own sub-streams, so
     turning one on leaves the rest of a network unchanged.
   - Map generators salt the seed with their kind and name.
   - XML timestamps are fixed to 1970-01-01.
5. **Pluggable components share one pattern:**
   - an ABC plus a `register` decorator;
   - a frozen params dataclass whose defaults come from
     `kadmos/defaults.yaml`, with presets from `kadmos/presets.yaml`;
   - a CLI subcommand ([Development](development.md#adding-a-component)).
6. **External tools stay external.** esmini is found through `ESMINI_HOME`
   (fallback `./esmini`) in `kadmos/sim/esmini.py`, never by a hard-coded
   path. `scenariogeneration` is only used inside the builders, so it can be
   replaced. Its geometry auto-adjustment and slow pretty-printer are
   bypassed, and XML is indented with `ET.indent`: one space per level with
   HD maps (indentation was a third of the file), four without. Decimals are
   written with 10 significant digits (see [OpenDRIVE output](opendrive.md)).
7. **Conventions:**
   - OpenDRIVE 1.6, right-hand traffic;
   - SI units (m, rad, m/s);
   - lane ids negative on the right of the reference line and positive on the left;
   - roads stop at the junction boundary, and connecting roads cover the junction interior.

## Module map

```
cli.py                     command-line entry point: one cmd_* per command
kadmos/
  defaults.yaml            every default parameter
  presets.yaml             every preset, keyed like defaults.yaml
  config.py                loads defaults.yaml and presets.yaml, merges --config, builds params dataclasses
  history.py               run folders out/<hash>/, replay, run.yaml
  graph/
    model.py               Node, Edge, RoadGraph
    io.py                  JSON read/write (schema_version 1)
    plot.py                top-down plot (matplotlib, no display needed)
  maps/
    model.py               GridSpec, MapLayer (sampling, .npz I/O), MapSet
    base.py                MapGenerator ABC, per-kind registry, make_map
    noise.py               Perlin, fBm, ridged multifractal, domain warp
    terrain.py             water / land / vegetation (noise, image)
    elevation.py           heightmaps (fBm + thermal erosion, image)
    population.py          density (polycentric Clark model, image)
    style.py               street pattern per district (zones, image)
    image.py               PNG / JPEG / .npy rasters onto a grid
    plot.py                map previews, optionally with roads
    align.py               radius caps for bends whose curve leaves legal ground
    drape.py               heights and bridges for a RoadGraph
    annotate.py            HD maps: cross-section profiles and junction control from the maps
  generators/
    base.py                RoadNetworkGenerator ABC, registry, params loading
    lsystem.py             city growth after Parish & Müller (grid and field goals, maps)
    patterns.py            street pattern fields: grid, radial, organic, contour, suburb
    hierarchy.py           road hierarchy: strokes ranked by length x betweenness -> lanes
    repair.py              fixes edges too short for their junctions
    transforms/            graph → graph passes: culdesac, stagger, roundabout, interchange (diamond)
  geometry/                neutral road shape (no OpenDRIVE imports)
    planar.py              poses, straight segments, Hermite paramPoly3
    junction_space.py      junction trims: where roads stop at a node
    cross_section.py       profiles (area types), medians per road class; turn pockets
    design.py              design-speed rules: radii, advisory speeds, spirals, tapers
    primitives.py          line / arc / spiral pieces, alignments
    clothoid.py            G2 clothoid transitions
    chains.py              runs of edges through bends: one road each
    alignment.py           fitted reference lines (single source of road shape)
    profiles.py            lane widths and tapers, speeds, heights, bridges along a road
    vertical.py            elevation fits, junction planes, banking
    grade_separation.py    overpasses where roads cross without a junction
  opendrive/
    __init__.py            HDMAP_VERSION, written to the sidecar with HD maps on
    builder.py             OpenDriveBuilder: roads, junction wiring, sidecar
    junctions.py           movement planning and connecting roads
    lanes.py               lane sections (lane types) and road marks
    marks.py               HD road marks: German catalogue, no-lane-change zones (stage B)
    control.py             junction control kinds, approach roles, conflicts and right of way (stage B)
    furniture.py           stop and yield lines, signs and lights; speed and curve signs (stage B)
    lights.py              traffic-light phase groups and fixed-time plans (stage B)
    hdmap.py               HdMapParams: the builder's HD-map settings (stage B)
    plot.py                plot-xodr: a built .xodr's lanes coloured by type, and its marks
  validate/
    stages.py              checks after every pipeline stage (maps, graph stages, scene)
    connectivity.py        traffic traps and reachability (RoadGraph)
    topology.py            ids and links (.xodr)
    continuity.py          lane position, heading, height, grade, curvature continuity (.xodr)
    dynamics.py            lateral acceleration at the posted speed (.xodr)
    clearance.py           vertical clearance where roads cross (.xodr)
    lane_count.py          at most 2 driving lanes each way off highways (.xodr + sidecar)
    hdmap.py               HD-map content: marks, signals, objects, approaches, priorities, lights (.xodr)
    schema.py              XSD validation (optional)
  metrics/
    geometry.py            curvature and lateral-acceleration statistics of an .xodr
    network.py             layout and junction variety of a RoadGraph
    hdmap.py               HD-map content of an .xodr: lane types, marks, signals, objects, controllers
    sweep.py               build-failure sweep over seeds
  sim/
    esmini.py              locating esmini binaries and libraries
    drive_check.py         driving every movement and lane with esmini's RoadManager
    screenshot.py          still images rendered by esmini (view --screenshot), headless via xvfb-run
  scene/
    surface.py             road surfaces of the built .xodr (outer edges with heights, bridges)
    ground.py              ground mesh from the maps, cut around the road surfaces, smooth shoreline
    structures.py          bridge decks and piers
    buildings.py           extruded building blocks
    junctions.py           junction surface no lane covers, drawn in asphalt
    parcels.py             blocks split into parcels, one building each, heights from population
    osgt.py                OpenSceneGraph ASCII writer
    roads.py               road mesh of the .xodr (a strip per lane, UVs (s, t); junctions merged flat) for the .glb
    marks.py               lane marks and marking objects (stop lines, arrows) of the .xodr for the .glb
    signals.py             signs and traffic lights of the .xodr as simple models for the .glb
    gltf.py                binary glTF 2.0 writer (y-up, origin near the centre)
    export.py              the scene and the roads as one .glb (nodes, materials, UVs)
    textures.py            the texture library (scripts/fetch_textures.py) the .glb embeds
    traffic.py             cars for the .glb: lane graph of the .xodr, routes, glTF animation keys, paints, wheels
    vehicles.py            the vehicle model library (openx-assets, scripts/fetch_vehicles.py) the cars use, their wheels
    trees.py               low-poly trees on the ground's vegetation (forest, parks) for the .glb, instanced
scripts/                   standalone tools: fetch_textures.py (texture library, run once),
                           blender_scene.py (a .glb in Blender with sun, sky, camera, car timeline; .blend, render)
                           fetch_vehicles.py (openx-assets vehicle models, run once)
assets/textures/           texture library from fetch_textures.py (git-ignored)
assets/vehicles/           vehicle models from fetch_vehicles.py, with their licences (git-ignored)
tests/                     pytest suite; fixtures/ and data/ hold RoadGraph JSONs
runs/                      example runs (examples.sh, generated README) and inputs
```

## Output files

All generated files go under `out/` (git-ignored), one folder `out/<hash>/`
per successful command
([run folders](cli-reference.md#run-folders-history-replay-run)). With
`-o net`:

| File | Written by | Contents |
|------|------------|----------|
| `net.json` | `generate`, `pipeline` | RoadGraph ([format](road-graph.md#json-format)) |
| `net.png` | `pipeline`, `plot-graph` | Top-down plot: highways orange, avenues red, streets blue, one-way arrows |
| `net.xodr` | `build-xodr`, `pipeline` | OpenDRIVE 1.6 road network |
| `net.roadmap.json` | same | Edge → road and node → junction ids, every junction movement ([sidecar](opendrive.md#the-roadmapjson-sidecar)) |
| `net_hd.png` | `pipeline` (HD maps on; `--no-lane-plot` leaves it out), `plot-xodr` | The built lanes coloured by type, with their marks ([plot-xodr](cli-reference.md#plot-map-plot-graph-plot-xodr)) |
| `net_<kind>.npz`, `.png` | `pipeline --maps`, `map` | Input map and its preview with the roads ([maps](maps.md)) |
| `net_buildings.osgt` | `pipeline` without a ground (`--no-buildings` leaves it out) | Buildings for esmini ([scene](scene.md)) |
| `net_scene.osgt` | `pipeline` with an elevation map (`--no-ground` leaves it out), `ground` | Ground mesh, bridge structures, junction surface, buildings |
| `net.glb` | `pipeline --gltf`, `export-gltf` | Roads (a strip per lane), junction surface, marks, signs and lights, ground, structures, buildings for Blender ([Blender export](scene.md#blender-export-glb)) |
| `run.yaml` | every recorded command | The command and every parameter that differs from the defaults |
