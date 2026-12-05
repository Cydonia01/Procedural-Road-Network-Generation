# Development

## Tests

```bash
docker compose run --rm -T dev python -m pytest -q -m "not slow"   # daily run (~740 tests, under a minute)
docker compose run --rm -T dev python -m pytest -q                 # whole suite, before a merge (~1.5 min)
docker compose run --rm -T dev python -m pytest tests/test_junctions.py -k acute
docker compose run --rm -T dev ruff check                          # lint (mypy kadmos is available too)
```

`pyproject.toml` configures pytest (`testpaths = ["tests"]`, repo root on
the path, deprecation noise filtered, the markers). `tests/conftest.py`
turns run recording and the pipeline's default outputs off. Tests marked
`slow` grow, build or drive a whole network (seconds each); the daily run
leaves them out, and the whole suite runs them before a merge.

Tests that need esmini's RoadManager library use the `needs_rm` mark from
`tests/shared.py` and skip themselves when it isn't found, so a green run
without esmini doesn't cover the drive-check.

**Writing tests.** Test a function on the smallest input that shows the
behaviour: a fixture, a `tests/grids.py` grid, or a smaller `extent` where
the size of the network isn't the point. Networks several tests need come
from `tests/shared.py` (`grown(preset, seed, maps=...)`, grown once per
session on the maps `pipeline --maps` builds); don't grow a preset again
in a new file. The CLI pipeline is tested end to end once, in
`test_cli_pipeline.py`: add an assertion there for a new output or flag
rather than another `pipeline` run. Invalid-parameter cases go in the
table of their params class (`test_lsystem.py::test_invalid_params` for
`LSystemParams`).

| Area | Test files |
|------|------------|
| RoadGraph, config, CLI runs | `test_graph.py`, `test_config.py`, `test_registry.py`, `test_history.py`, `test_cli_pipeline.py`, `test_pipeline_defaults.py` |
| Input maps | `test_maps.py`, `test_style.py` |
| lsystem | `test_lsystem.py`, `test_lsystem_grid.py`, `test_lsystem_maps.py`, `test_curved_growth.py`, `test_patterns.py`, `test_culdesac.py`, `test_lsystem_identity.py` |
| Other generators, transforms, repair | `test_junction_generator.py`, `test_roundabout.py`, `test_interchange.py`, `test_repair.py` |
| Road geometry | `test_geometry.py`, `test_alignment.py`, `test_chain_roads.py`, `test_turns.py` |
| Heights | `test_align.py`, `test_elevation.py`, `test_banking.py`, `test_grade_separation.py` |
| OpenDRIVE builder | `test_opendrive.py`, `test_junctions.py`, `test_junction_variety.py`, `test_hdmap_default.py` |
| Validators and metrics | `test_validators.py`, `test_metrics.py`, `test_network_metrics.py`, `test_hdmap_metrics.py` |
| Scene | `test_buildings.py` |

`test_lsystem_identity.py` guards a project rule: with new features at
their defaults, the existing lsystem presets (with and without input maps)
must grow exactly the networks recorded in `tests/lsystem_identity.py`. It
fingerprints the generator's output, before align, drape and the HD fit.
New lsystem features must therefore default to off. Re-record
(`python -m tests.lsystem_identity`) only for an intended change.

### Fixtures

All fixtures are [RoadGraph JSON](road-graph.md#json-format):

- `tests/data/`: minimal graphs, `three_nodes.json` and single roads with
  different lane layouts (`road_1_1`, `road_2_0`, `road_2_2`);
- `tests/fixtures/`: junction shapes, namely `single_T`, `acute_T`,
  `angled_Y`, `single_4way`, `skewed_4way`, `4way_oneway`,
  `4way_avenue_x_street`, `star_5way` and `mixed_5way`.

Add a fixture whenever you fix a junction bug.

## Coding rules

The full rules are in [`CLAUDE.md`](../CLAUDE.md). In short:

- Python 3.10+, type hints everywhere, dataclasses for models (frozen for
  params), `Optional[...]`.
- Small, pure functions, no global state, deterministic output for a seed.
- Log with `logging.getLogger(__name__)`, never `print` (except listing
  commands). Keep comments short, with units in brackets (`[m]`, `[m/s]`).
- Every new module gets tests.
- Respect the [architecture rules](architecture.md#design-rules):
  - generators output only RoadGraphs, and the builder reads only RoadGraphs;
  - esmini is found only through `kadmos/sim/esmini.py`.
- Update the matching doc page, the CLI reference and the README with every
  new command or module. Record each plan and its decisions in a dated written plan.

## Adding a component

Generators, map generators and graph transforms all follow one pattern:

1. **Params.** A frozen params dataclass validated in `__post_init__`, with
   its defaults in `kadmos/defaults.yaml`. A test checks that the dataclass
   defaults match the YAML, so add new parameters in both places.
2. **Presets** in `kadmos/presets.yaml`, read into a `PRESETS` dict with
   `config.presets(...)`.
3. **Registration.** An ABC subclass registered with a decorator (`@register`,
   `@register_map`), and its module imported in the package `__init__.py`.
4. **Determinism.** Deterministic for a seed. New optional features draw from
   their own random sub-stream and default to off.
5. **CLI.** A CLI subcommand, a pipeline flag where it fits, and a doc
   section.

Step-by-step guides:

- [Adding a generator](generators.md#adding-a-generator)
- [Adding a map generator](maps.md#adding-a-map-generator)
- [Graph transforms](generators.md#graph-transforms)

## Project history

The project was built in phases from a written set of phase prompts. Each
phase had acceptance checks before the next one started. Later stages were
each planned in a dated written plan, with the prompts that led to it and the
decisions taken.

| Phase | Content | Main code |
|-------|---------|-----------|
| 0 | Setup and RoadGraph | `graph/` |
| 1 | Single road → OpenDRIVE → esmini | `opendrive/builder.py`, `lanes.py`, `validate/` |
| 2 | Junctions | `opendrive/junctions.py`, `geometry/junction_space.py`, `sim/drive_check.py` |
| 3–4 | Manhattan grid generator (later folded into lsystem): one-way, multi-lane, ring road, connectivity | `validate/connectivity.py` |
| 5 | Agent scenarios (removed in the polish stage) | — |
| 7 | Pluggable generators and 3D | `generators/base.py`, `lsystem.py`, `scene/` |
| 8–9 | Input maps and map-driven growth: highways, bridges, terrain, density and grade constraints | `maps/`, `lsystem.py` |
| Stage A | Geometry accuracy: fitted curves, design speeds, banking, junction planes, clothoid turns, repair, curved growth | `geometry/`, `metrics/`, `maps/align.py`, `generators/repair.py`, `validate/dynamics.py` |
| Run folders | One hashed `out/<hash>/` per run, `run.yaml`, replay | `history.py`, `config.py` |
| Stage C | Long-tail diversity: network metrics, manhattan → lsystem, pattern fields, style maps, cul-de-sacs, junction variety, `junction` generator, roundabouts, overpasses, tunnels, interchanges | `metrics/network.py`, `patterns.py`, `maps/style.py`, `generators/transforms/`, `junction.py`, `geometry/grade_separation.py`, `validate/clearance.py` |
| Stage B | HD-map completeness, on by default (`--no-hd` gives the plain network): cross-sections with side lanes, curb returns and corner roads, German road marks, junction control and right of way, signs and stop lines, traffic lights with fixed-time plans (also in OpenSCENARIO), crosswalks, speed and curve signs, lane use and arrows, turn pockets, banned turns, the HD repair (bare road ends), the `annotate` step | `geometry/cross_section.py`, `opendrive/marks.py`, `control.py`, `furniture.py`, `lights.py`, `hdmap.py`, `plot.py`, `maps/annotate.py`, `validate/hdmap.py`, `metrics/hdmap.py` |
| Stage R | Refinement for natural networks: road hierarchy from strokes, width-aware growth and body-overlap check, dead-end pass, ground that stays under the roads, junction surface drawn in the scene, naturalness metrics | `generators/hierarchy.py`, `lsystem.py`, `validate/clearance.py`, `scene/ground.py`, `scene/junctions.py`, `metrics/network.py` |
| Polish R4 (2026-11-13) | Ground cut around the built `.xodr`'s roads, smooth shoreline, side slopes, bridge decks, piers and tunnel portals | `scene/surface.py`, `scene/ground.py`, `scene/structures.py` |
| Road classes (2026-11-17) | Highways 3 + 3 lanes at 3.75 m, freeways (`separated`) 100 km/h, 2 m medians on arterials and 3 m on highways, local roads 3.0 m lanes against 3.5 m on collectors; connecting roads start at the lane centres measured across the tilted road surface (an outer-lane gap of up to 1 cm on sloped junctions) | `defaults.yaml`, `lsystem.py`, `hierarchy.py`, `opendrive/junctions.py`, `opendrive/builder.py` |
| Lanes from demand, open registry (2026-11-22) | The busiest collectors get 2 + 2 lanes (busy arterials had 3 + 3 until 2026-12-05, dropped as too wide), by betweenness × population density (`demand_lanes`, on in `city` and `mixed_city`); a generator needs no `defaults.yaml` section, and a test runs a minimal non-lsystem generator through `pipeline` | `hierarchy.py`, `lsystem.py`, `generators/base.py`, `config.py`, `cli.py` |
| Junction generator removed (2026-11-17) | The `junction` generator (one junction or interchange per seed) and the cloverleaf template went: lsystem grows every network, its diamonds cover interchanges, and the junction-variety tests drive the unusual shapes in esmini | `generators/`, `transforms/interchange.py`, `runs/examples.sh` |
| Polish N1–N4 (2026-11-13) | Side lanes removed (parking, bike lanes, shoulders, curbs, sidewalks, corner roads, curb returns, crosswalks, pedestrian phases; roads keep driving lanes, pockets and medians; buildings `setback` 7 m), presets moved to `kadmos/presets.yaml`, `pipeline` builds buildings, ground, lane plot and drive-check by default, Copilot instructions merged into `CLAUDE.md` | `geometry/cross_section.py`, `opendrive/`, `generators/repair.py`, `config.py`, `presets.yaml`, `cli.py` |
| Tunnels removed (2026-11-29) | The tunnel feature (C8: `tunnels`, `tunnel_min_cover`, `max_tunnel_length`, `drape.tunnel_cover`, `Edge.tunnels`, `<tunnel>` records, scene portals) went: off by default, in no preset, and not needed for the product. Bridges, overpasses and interchanges stay; a graph JSON with tunnel spans no longer loads | `lsystem.py`, `maps/drape.py`, `graph/`, `opendrive/builder.py`, `scene/` |
| Quality review (2026-12-05) | Cities of every preset checked in esmini screenshots. Fixed: speed signs valid for a lane that had ended (failed runs), bridge clearance over the whole crossing, steps where two overpasses' raised roads meet, highway_corridor seeds without streets (seed point moved to roomy land), esmini hanging on road lengths a hair above a whole metre; scene junction fill over the olive patch objects and flat ground without maps; connecting lanes bulge so side-by-side ones overlap, right-turn room in the junction trims; round bulbs, 10 m least road between junctions, `highway_spacing`; main roads back to 2 + 2 lanes | `furniture.py`, `grade_separation.py`, `clearance.py`, `lsystem.py`, `builder.py`, `junctions.py`, `junction_space.py`, `scene/`, `alignment.py`, `repair.py` |

Phase 6 (a scalability benchmark) was removed, and the `simulate` command
and its esmini runner, then the `scenario` command, went in the polish stage:
the generated `.xodr` is the product, and `view` is the presentation.

## Known issues and open ideas

- **The schema check needs the ASAM XSD,** which can't be redistributed.
- **Old hashes.** Hashes quoted in the written plans before 2026-10-25 come from the old
  run history (`runs/history.json`, removed; it is in git history). Results
  quoted for runs before stage A were measured on the old (version 1)
  geometry.
- **Drape has no grade limit.** lsystem keeps grades under `max_grade` while
  growing, but networks grown without maps (or with `max_grade: 0`) can get
  steep roads on hilly maps; the drape warns about them (`drape.max_grade`).
- **Sharp right turns fold.** Around corners sharper than 60° (turns of
  120–160°) the junction trims leave no room for a right turn of
  `MIN_TURN_RADIUS`, which would need 12–28 m more trim; the turn's inner
  lane edge can fold back on itself there (a few per map city).
- **Map pipeline order.** Terrain can't see elevation; instead the `fbm`
  elevation raises hills under parks and forest (`forest_relief`).

### esmini load time

esmini 3.9's RoadManager does most of its work while loading: it computes
OSI points along every lane (`SetLaneOSIPoints`, 1 m steps that shrink
where the surface's pitch or roll changes). On large HD networks that is
the bulk of a drive-check or viewer start. Measured in stage B9, while the
roads still had side lanes (`city` then about 57 s, `mixed_city` about
170 s; without them about 10–12 s each, December 2026):

- **Corner roads** (side lanes around junction corners, since removed with
  the side lanes) were 5 % of `city`'s lane length but 27 s of its load.
- **Road order:** esmini finds roads by id with a linear scan, so the load
  depends on where roads stand in the file. Long normal roads first (as
  built) is about the best order; reversed it takes about twice as long.
- **The same load varies** on some files by up to three times between runs,
  all of it CPU time inside esmini (not the Docker VM: no swapping, no
  memory or CPU pressure). Address-space randomisation could not be ruled
  out: Docker's default seccomp profile does not allow `setarch -R`.
- **Not done:** profiling esmini's load needs a build of its RoadManager
  with profiling (gprof); esmini runs under Rosetta on Apple Silicon, so
  sampling profilers do not see its code.
