# Procedural-Road-Network-Generation

**KADMOS** is a Python pipeline that procedurally generates road networks
and writes them as ASAM OpenDRIVE (`.xodr`) with HD-map content, checked by
validators and by driving them with [esmini](https://github.com/esmini/esmini)'s
RoadManager, and viewable in esmini and Blender. All networks are generated;
OpenStreetMap is not used. It is a CMPE 492 project at Boğaziçi University
by Mehmet Ali Özdemir and Musa Kaan Güney, advised by Doğan Ulus.

```
Input maps (terrain, elevation, population, style; procedural or from images)
   |
Generator -> RoadGraph (JSON) -> refine -> OpenDRIVE builder -> .xodr -> validators, drive-check
             (align, drape, separate, annotate)                     -> esmini view (ground, buildings)
                                                                    -> Blender (.glb: textures, trees, cars)
```

The generated `.xodr` is the product; the esmini and Blender views are for
presenting it.

## What it can generate

- **Cities** (`lsystem`, after Parish & Müller): grids, Manhattan-style one-way
  grids with a ring road, curved and organic streets, radial (Paris),
  contour-following and suburban patterns blended per district, cul-de-sacs,
  staggered and many-leg junctions, roundabouts, freeways with overpasses
  and diamond interchanges.
- **Terrain:** networks grow on generated or real maps. Highways head for
  population, bridge rivers and go around steep hills, and streets stop at
  water, parks and steep slopes. Roads follow the terrain in height.
- **Drivable geometry:** curvature-continuous roads sized for their design
  speed (AASHTO), banking, lane tapers, sloped junctions. These are checked by
  validators and by driving every lane and junction movement with esmini's
  RoadManager.
- **3D view:** ground and buildings for the esmini view, built by default,
  and a Blender export (`export-gltf`) with textures, trees and animated
  cars driving the lanes; `bash runs/blender_examples.sh` builds ready
  Blender scenes of the example runs.

## Quick start

```bash
docker compose build && docker compose run --rm dev      # or a native install, see below
pytest
python -m cli pipeline lsystem --set start=[0,0] --set extent=[750,240] --seed 1 -o first
python -m cli pipeline lsystem --preset city --maps -o hills
```

Each run writes into its own folder `out/<hash>/` and logs where.
[Getting started](docs/getting-started.md) covers a native install, viewing
results in the esmini GUI and what each output file is.

## Documentation

Start at the **[documentation index](docs/README.md)**, which finds the right
page by task or by source folder. The main pages:

| Page | Covers |
|------|--------|
| [Getting started](docs/getting-started.md) | Install, first run, viewing results |
| [Architecture](docs/architecture.md) | Pipeline, design rules, module map, output files |
| [CLI reference](docs/cli-reference.md) | Every command, parameters and `--config`, run folders |
| [Example runs](runs/README.md) | Recorded commands for every stage, replayable by hash |
| [3D scene](docs/scene.md) | Ground and buildings for esmini, the Blender export |
| [Development](docs/development.md) | Tests, coding rules, project history, known issues |

## Project documents

| Document | |
|----------|-|
| [Final report](report/final-report.pdf) | What was built in the second half, design decisions, evaluation |
| [Midterm report](report/midterm-report.pdf) | Architecture and first results |
| [Poster](poster.pdf) | A0 project poster |
| [Demo video](https://drive.google.com/file/d/1BuXiYhFAF63m5ru9JVeXNUYV27Wv3Sq0/view?usp=sharing) | Five minutes: the poster and a Blender demo |

## Layout

```
cli.py          command-line entry point (python -m cli ...)
kadmos/         the package (module map: docs/architecture.md#module-map)
  defaults.yaml every default parameter
tests/          pytest suite and RoadGraph fixtures
docs/           documentation
runs/           example runs and their inputs, Blender scenes of them
scripts/        asset downloads (textures, vehicle models) and the Blender scene script
report/         midterm and final reports (PDF)
docker/         dev container entry point
```
