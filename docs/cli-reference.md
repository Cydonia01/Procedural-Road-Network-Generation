# CLI reference

Every command runs as `python -m cli <command> [options]` from the repo root.
`python -m cli <command> --help` is the authoritative list and shows the
defaults in effect. Exit code `0` means success, and `1` means a validation,
check or simulation failed.

| Command | Purpose |
|---------|---------|
| **Generate** | |
| [`generators`](#generators-maps) | List generators, presets and parameters |
| [`generate`](#generate) | Generator → RoadGraph JSON |
| [`pipeline`](#pipeline) | Generate → plot → `.xodr` → validate → lane plot, scene and drive-check, plus optional maps |
| **Input maps** | |
| [`maps`](#generators-maps) | List map generators, presets and parameters |
| [`map`](#map) | One input map (`.npz` + `.png`) |
| [`plot-map`](#plot-map-plot-graph-plot-xodr) | Map `.npz` → image |
| **Graph steps** | |
| [`align`](#align-drape-separate) | Cap bend radii where a fitted curve would leave legal ground |
| [`drape`](#align-drape-separate) | Heights from an elevation map into a RoadGraph |
| [`separate`](#align-drape-separate) | Overpasses where roads cross without a junction |
| [`annotate`](maps.md#annotate-profiles-and-control-from-the-maps) | HD maps: cross-section profiles and junction control from the population (and style) map |
| [`plot-graph`](#plot-map-plot-graph-plot-xodr) | RoadGraph JSON → image |
| [`plot-xodr`](#plot-map-plot-graph-plot-xodr) | `.xodr` → image of its lanes by type |
| **OpenDRIVE and checks** | |
| [`build-xodr`](#build-xodr) | RoadGraph JSON → `.xodr` + validation |
| [`drive-check`](#drive-check) | Drive every junction movement and lane with esmini's RoadManager |
| [`metrics`](#metrics) | Geometry and network metrics, build-failure sweep |
| **Scene and simulation** | |
| [`ground`](#ground) | 3D ground mesh (`.osgt`) from maps |
| [`export-gltf`](#export-gltf) | The `.xodr`'s lanes and the scene as one `.glb` for Blender |
| [`view`](#view) | Open an `.xodr` in esmini's `odrviewer` |
| **Runs** | |
| [`history`, `replay`, `run`](#run-folders-history-replay-run) | List, rerun or define recorded runs |

## Global options

These go **before** the command, e.g. `python -m cli -v pipeline ...`:

| Option | Meaning |
|--------|---------|
| `-v, --verbose` | Debug logging |
| `--config FILE` | YAML file overriding default parameters ([below](#parameters-and---config)) |
| `--note TEXT` | Description stored in the run's `run.yaml` |
| `--no-history` | Don't record the run: no `out/<hash>/` folder, and `-o` is a path |

| Environment variable | Meaning |
|----------------------|---------|
| `ESMINI_HOME` | esmini root containing `bin/` (fallback `./esmini`) |
| `OPENDRIVE_XSD` | ASAM OpenDRIVE XSD for the schema check |
| `KADMOS_HISTORY` | Root of the run folders (default `out`); `off` disables recording |
| `KADMOS_VEHICLES` | Vehicle models for the `.glb` cars (default `traffic.vehicles`, `assets/vehicles`); `off` for low-poly cars ([cars](scene.md#cars)) |
| `KADMOS_TEXTURES` | Texture library the `.glb` embeds (default `gltf.textures`, `assets/textures`); `off` for plain colours ([textures](scene.md#textures)) |

## Parameters and `--config`

Every default lives in [`kadmos/defaults.yaml`](../kadmos/defaults.yaml),
one section per component. Examples: `generators.<name>`,
`maps.<kind>.<name>`, `drape`, `design`, `opendrive`, `hdmap`,
`cross_section`, `turn_lanes`, `road_marks`, `junction_control`, `traffic_lights`, `annotate`, `pipeline`, `scene`, `ground`, `structures`, `buildings`, `gltf`, `traffic`, `trees`, `esmini`.

Parameters are layered. Each layer overrides the one before it:

1. `defaults.yaml`;
2. the preset (`--preset NAME`, or `preset:` in a params or config file); every
   preset lives in [`kadmos/presets.yaml`](../kadmos/presets.yaml), keyed like
   `defaults.yaml`, and lists only what differs from the defaults;
3. the `--config FILE` given before the command;
4. the `--params FILE.yaml` given to a generator or map;
5. command-line flags, `--set KEY=VALUE` and `--map-set KIND.KEY=VALUE`.

A `--config` file uses the nesting of `defaults.yaml` and only needs the keys
it changes:

```yaml
seed: 42
generators:
  lsystem:
    preset: manhattan_like
    lane_width: 3.25
maps:
  grid: {cell_size: 5.0}
  terrain:
    noise: {water_fraction: 0.25}
buildings:
  max_height: 40.0
```

A `--params` file holds a generator's (or map generator's) fields directly,
or `preset:` plus a `params:` mapping:

```yaml
preset: manhattan_like
params:
  extent: [750, 560]
  angle_jitter_deg: 1.5
```

- `--set` values are parsed as YAML, so `--set origin=[10,20]` works.
- YAML lists become tuples where the dataclass expects tuples.
- Unknown keys are an error in every layer.

All layers end up in the run's config: the `config` part of
[`run.yaml`](#run-folders-history-replay-run), which holds only the
differences from `defaults.yaml`.

## Outputs

In a recorded run (the default), every output goes into the run's folder
`out/<hash>/`, and `-o` and the output arguments are **file names**. A path
there is an error. With `--no-history`, no folder is made and outputs go
where `-o` says.

To read an earlier run's output, give its path in that run's folder, e.g.
`--map-file terrain=out/0bafbe99d5d4/coast_terrain.npz`.

## generators, maps

```bash
python -m cli generators      # road generators, presets, every parameter with its default
python -m cli maps            # the same for map generators
```

## generate

```bash
python -m cli generate <lsystem|junction> [options] [-o OUT.json]     # default: <name>[_<preset>]_s<seed>.json
```

| Option | Meaning |
|--------|---------|
| `--seed N` | Random seed (default 0) |
| `--preset NAME` | Start from a named parameter set |
| `--params FILE.yaml` | Parameter file |
| `--set KEY=VALUE` | Override one parameter (repeatable) |
| `--map-file KIND=FILE.npz` | Input map to grow on (`terrain`, `elevation`, `population`, `style`). Repeatable. Only `lsystem` reads maps |
| `--flat` | No heights, even with an elevation map |
| `--hd`, `--no-hd` | Drape and grade-separate with the roads' HD widths, medians included (default `hdmap.enabled`, on), as `pipeline` does; `--no-hd` uses the driving lanes only |

Generator parameters have no flags of their own. Use `--set`, e.g. `--set
extent=[500,240] --set boundary=ring`. The parameters are listed in
[lsystem](lsystem.md) and [Generators](generators.md).

Before the graph is written, three steps run ([Heights](heights.md)):

- with any maps, it is aligned;
- with an elevation map, it is also draped (unless `--flat`);
- roads that cross without a junction are always grade-separated.

## pipeline

```bash
python -m cli pipeline <generator> [generator options] [pipeline options] [-o PREFIX]
```

Takes every `generate` option. It writes `PREFIX.json`, `.png`, `.xodr` and
`.roadmap.json`, runs all [validators](validation.md), and logs the time of
each stage. Default prefix: `<name>[_<preset>]_s<seed>`.

By default it also draws the lane plot (`PREFIX_hd.png`, HD maps only),
writes the buildings and, when there is an elevation map, the ground
(`PREFIX_scene.osgt`; without one `PREFIX_buildings.osgt`), and runs the
drive-check. The config section `pipeline:` (`buildings`, `ground`,
`lane_plot`, `drive_check`, all `true`; `gltf`, `false`) sets these
defaults, and each has a `--x` / `--no-x` switch below. These three read only the built `.xodr` and the
graph, so they run side by side, each in a forked process
(`cli.run_side_by_side`; one after another where the platform has no `fork`):
the run takes as long as the slowest of them, usually the drive-check. Their
log lines interleave; the step "after the xodr" times the three together, and
the stage summary at the end gathers their checks.

| Option | Meaning |
|--------|---------|
| `--allow-traps` | Report traffic traps and unreachable roads as warnings, not errors |
| `--xsd FILE` | OpenDRIVE XSD (default `$OPENDRIVE_XSD`) |
| `--junction-margin M` | Extra junction clearance [m] (default 2) |
| `--hd`, `--no-hd` | HD-map content on or off (default `hdmap.enabled`, on; `--no-hd` writes the plain driving-lane network, byte for byte what the builder wrote before HD maps): roads get [medians](geometry.md#cross-sections) (`cross_section` section) and [left-turn pockets](opendrive.md#lane-use-pockets-and-banned-turns-hd-maps) (`turn_lanes` section), [HD road marks](opendrive.md#road-marks-hd-maps) (`road_marks` section) and [junction control](opendrive.md#junction-control-and-right-of-way-hd-maps) with signs and stop lines (`junction_control` section) and [traffic lights](opendrive.md#traffic-lights-and-controllers-hd-maps) (`traffic_lights` section); with maps, [`annotate`](maps.md#annotate-profiles-and-control-from-the-maps) sets profiles and control first; and edges too short for the wider junctions are fixed before the build: turn pockets that would make them too short are left out ([repair](generators.md#repair-edges-too-short-for-their-junctions)) |
| `--cross-section PROFILE` | Default profile (area type) with HD maps: `urban`, `suburban`, `rural` or `none` (no medians) (default `cross_section.profile`, `urban`); edges with their own `cross_section` keep it |
| `--maps` | Build all map kinds the generator reads, with the generators named in `maps.pipeline`, and grow on them. Writes `PREFIX_<kind>.npz` / `.png` |
| `--terrain`, `--elevation`, `--population`, `--style NAME` | Build one kind with generator `NAME` (overrides `--maps` for that kind) |
| `--map-set KIND.KEY=VALUE` | Override one map parameter, e.g. `--map-set terrain.rivers=2`. Repeatable |
| `--map-file KIND=FILE.npz` | Load one kind from a file; wins over a generator for that kind |
| `--buildings`, `--no-buildings` | Buildings ([scene](scene.md)): in `PREFIX_scene.osgt` with the ground, else in `PREFIX_buildings.osgt` (default `pipeline.buildings`, on) |
| `--ground`, `--no-ground` | `PREFIX_scene.osgt`: the ground cut around the roads and bridges, plus the buildings (default `pipeline.ground`, on when there is an elevation map; asking `--ground` without one is an error) |
| `--gltf`, `--no-gltf` | `PREFIX.glb` for Blender: the lanes, marks, signs and lights of the built `.xodr`, the junction fills, and the ground, structures and buildings of the scene ([Blender export](scene.md#blender-export-glb)) (default `pipeline.gltf`, off) |
| `--cars N` | With `--gltf`: N cars driving through the `.glb`, animated ([cars](scene.md#cars)) (default `traffic.cars`, 0) |
| `--drive-check`, `--no-drive-check` | Run [drive-check](#drive-check), if there are no errors so far (default `pipeline.drive_check`, on) |
| `--lane-plot`, `--no-lane-plot` | With HD maps, draw the built lanes to `PREFIX_hd.png` ([plot-xodr](#plot-map-plot-graph-plot-xodr); about 5 s on a city) (default `pipeline.lane_plot`, on) |

## map

```bash
python -m cli map <terrain|elevation|population|style> <generator> [options] [-o PREFIX]
```

Writes `PREFIX.npz` and `PREFIX.png`. Default prefix:
`<kind>_<name>[_<preset>]_s<seed>`.

| Option | Meaning |
|--------|---------|
| `--seed`, `--preset`, `--params`, `--set` | As for `generate` |
| `--origin X Y`, `--size W H`, `--cell-size M` | Grid: lower-left corner, size and cell size [m] (default `maps.grid`: 0 0, 3000 3000, 10) |
| `--on KIND=FILE.npz` | Build on an earlier kind, e.g. `map elevation fbm --on terrain=coast.npz`. Repeatable; not for `terrain`. Resampled if on another grid |
| `--graph FILE.json` | Draw this RoadGraph on the preview |

## plot-map, plot-graph, plot-xodr

```bash
python -m cli plot-map INPUT.npz [OUTPUT.png] [--graph FILE.json]     # default: <input>.png
python -m cli plot-graph INPUT.json [OUTPUT.png] [--node-ids]          # default: <input>.png
python -m cli plot-xodr INPUT.xodr [OUTPUT.png] [--step M]             # default: <input>.lanes.png
```

`plot-xodr` draws a built `.xodr`'s lanes, connecting roads included, as
polygons coloured by OpenDRIVE lane type, sampled every `--step` metres
(default 2), from the file alone (`kadmos/opendrive/plot.py`). Road marks
are drawn in white on the lane borders, broken ones dash by dash and double
ones thicker; curb marks are left out, since the curb lane is drawn. Stop and
yield lines, signs (by code) and, from the sidecar, a glyph per junction for
its control kind are drawn on top.

## align, drape, separate

`generate` and `pipeline` run these steps automatically. The commands run
them on an existing graph. Each step is explained in [Heights](heights.md).

```bash
python -m cli align NET.json --map-file terrain=T.npz [--map-file elevation=E.npz] [-o OUT.json]   # NET.aligned.json
python -m cli drape NET.json --map-file elevation=E.npz [--map-file terrain=T.npz] [-o OUT.json]   # NET.draped.json
python -m cli separate NET.json [-o OUT.json]                                                      # NET.separated.json
```

`drape` needs an elevation map. A terrain map adds bridges. Their parameters
are the config sections `align:`, `drape:` and `grade_separation:`.

## build-xodr

```bash
python -m cli build-xodr INPUT.json [OUTPUT.xodr] [--xsd FILE] [--junction-margin M] [--hd | --no-hd] [--cross-section PROFILE]   # default: <input>.xodr
```

`--hd` / `--no-hd` and `--cross-section` as for [pipeline](#pipeline).

Builds and validates. Traffic connectivity problems are only warnings here,
since hand-made test graphs often have dead ends.

## drive-check

```bash
python -m cli drive-check NETWORK.xodr      # needs NETWORK.roadmap.json next to it
```

See [Validation → Drive-check](validation.md#drive-check).

## metrics

```bash
python -m cli metrics A.xodr [B.xodr ...] [--hd | --no-hd] [--graph A.json ...] [--json OUT.json]
python -m cli metrics --sweep N [--first-seed 0] [--generator lsystem] [--preset city] [--hd | --no-hd] [--jobs N]
```

- Geometry metrics of each `.xodr`.
- With HD maps (`--hd`, default `hdmap.enabled`, on; `--no-hd` leaves it out) each report adds its HD-map content: lane km per road km by lane type, road
  marks by type and colour (and any on connecting roads), signals and
  objects by type, per km and per junction, controllers and junction
  priority records; from the `.roadmap.json`, where present, the junction
  control mix, signal plans, lane-use records and banned movements.
- `--graph` (repeatable) adds the network metrics of a RoadGraph.
- `--sweep N` generates N networks, as `pipeline --maps` would, and counts the
  ones the builder rejects. With HD maps they are built after `annotate` and
  the cross-section fit, as in `pipeline`; with `--no-hd` as in `pipeline --no-hd`. `--jobs N`
  builds N at a time (default 0: one per CPU).

The report is informational: the command succeeds whatever the numbers are.
Thresholds are in `defaults.yaml` under `metrics` and `network_metrics`. The
metrics are explained in
[Validation → Metrics](validation.md#geometry-metrics).

## ground

```bash
python -m cli ground [OUT.osgt] --map-file elevation=E.npz [--map-file terrain=T.npz] \
    [--xodr NET.xodr] [--graph NET.json --buildings] [--seed N]               # default: scene.osgt
```

A ground mesh from the maps. `--xodr` (built from a draped network) cuts the
ground around its roads and its sidecar's junction fills, and adds bridge
decks and piers; `--buildings` adds the `--graph`'s
buildings. Parameters go in `ground:` and `structures:`. See [3D scene](scene.md).

## export-gltf

```bash
python -m cli export-gltf NET.xodr [-o OUT.glb] [--map-file elevation=E.npz --map-file terrain=T.npz] \
    [--graph NET.json --buildings] [--seed N] [--cars N]                      # default: NET.glb
```

The lanes, marks, signs and lights of a built `.xodr` and its sidecar's
junction fills as one binary glTF for Blender. With an elevation map, it adds the ground (cut around the
roads, so the network must be draped) and the bridge structures.
`--buildings` adds the `--graph`'s buildings. Parameters go in `gltf:`
(sampling step, lane colours, `marks`, `mark_lift`, `signals`, `textures`: the
library from `scripts/fetch_textures.py`, embedded when there), `ground:`, `structures:` and `buildings:`.
`--cars N` adds N animated cars ([cars](scene.md#cars); `traffic:` section,
routes from `--seed`). With the ground, trees stand on its vegetation
([trees](scene.md#trees); `trees:` section, `enabled: false` for none;
placed from `--seed`).
See [Blender export](scene.md#blender-export-glb).

## view

```bash
python -m cli view NETWORK.xodr [--density CARS_PER_100M] [--scenegraph FILE.osgt] [--duration S]
python -m cli view NETWORK.xodr --screenshot OUT.png [--camera X,Y,Z[,H,P]] [--at S] [--scenegraph FILE.osgt]
```

| Option | Meaning |
|--------|---------|
| `--density` | Random cars per 100 m of lane (default 1) |
| `--scenegraph FILE.osgt` | Ground and/or buildings to show with the roads |
| `--duration S` | Close after S seconds (default: stays open) |
| `--screenshot OUT.png` | Render one still image instead of opening the viewer (no cars) |
| `--camera X,Y,Z[,H,P]` | Screenshot camera position [m], heading and pitch [rad]; default straight down over the whole network |
| `--at S` | Screenshot time [s] (default 0.3) |

The viewer needs a display. In Docker, use the `gui` or `gui-mac` service
([Docker](docker.md)). `--screenshot` doesn't: it renders with esmini (a
scenario without vehicles, a fixed custom camera, `--capture_screen`), under
`xvfb-run` when there is no display, so it works in the `dev` service.
`view` is not recorded as a run.

## Run folders (history, replay, run)

Every command that **succeeds** gets its own folder `out/<hash>/` (the root
is `history.dir`, overridden by `$KADMOS_HISTORY`). It holds everything the
command wrote, plus `run.yaml`:

- A failing command runs in a temporary folder and leaves nothing behind.
- Listing commands (`generators`, `maps`, `history`) and `view` are not recorded.
- Each successful command logs its folder, e.g.
  `INFO kadmos.cli: run 3fa2c81b9d04: out/3fa2c81b9d04`.

```yaml
# out/3fa2c81b9d04/run.yaml
hash: 3fa2c81b9d04
note: my run
recorded: '2026-10-25T18:00:00+00:00'
cli: python -m cli pipeline lsystem --preset city --maps --seed 7 -o city
command: [pipeline, lsystem]
args: {maps: true, output: city, seed: 7}      # arguments that differ from their defaults
config:                                        # parameters that differ from defaults.yaml
  generators:
    lsystem: {preset: city}
```

The hash covers `command`, `args` and `config` only. The same run therefore
always gets the same folder, however it was typed: flag order, an explicit
default, `--set` versus `--config`, `-v` or a different `--note`. Running the
same inputs again replaces the folder and keeps its note. A `--params` file's
content is copied into `config`, so the run no longer depends on the file.

```bash
python -m cli history [--grep TEXT]     # runs, oldest first, with note and command
python -m cli replay HASH [--show]      # rerun (a unique prefix of 4+ digits is enough)
python -m cli HASH                      # the same
python -m cli run out/HASH/run.yaml     # the same, from the file
python -m cli run my_run.yaml           # a run file written by hand
```

- **Replay** uses today's code and defaults with the run's non-default
  arguments and parameters, so its result follows the pipeline as the code
  changes. `--show` only prints the command and the folder.
- **Input files.** A command reads its input files from where they are now,
  so replay the runs that write them first.
- **Run files.** Only `command` is required. `args` uses argument names as in
  `run.yaml`, and `config` uses the nesting of `defaults.yaml`. Copying a
  `run.yaml` and editing it is the easiest way to make a new run:

```yaml
command: pipeline lsystem
args: {maps: true, allow_traps: true}
config:
  seed: 4
  generators:
    lsystem: {preset: city, branch_prob: 0.8}
  maps:
    terrain: {noise: {rivers: 2}}
```

The example runs are listed in [runs/README.md](../runs/README.md).
