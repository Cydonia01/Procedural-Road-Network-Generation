# Example runs

Twenty cities, each the final product: the presets on different seeds and
with their main parameters changed. Each is one `pipeline` run with HD maps
(medians, road marks, signs, lights, turn lanes), buildings, a ground mesh
where the city is grown on input maps, and a drive-check. Each opens in odrviewer.
Made by [`examples.sh`](examples.sh); this page is written from the run
folders by [`make_readme.py`](make_readme.py).

```bash
bash runs/examples.sh            # generate all, then view each (needs a desktop session)
NO_GUI=1 bash runs/examples.sh   # generate only
bash runs/examples.sh view       # view only
```

For Blender, [`blender_examples.sh`](blender_examples.sh) makes each example
a scene ready to present: it downloads the textures, sky and vehicle models
when missing, generates the city if it has no run yet, exports it with 20
driving cars and trees, and saves `out/blender/<name>.blend` with sky,
textures and camera ([3D scene → Blender](../docs/scene.md#example-scenes)).

```bash
bash runs/blender_examples.sh hill_town            # one example (names as above), or all without names
OPEN=1 bash runs/blender_examples.sh hill_town     # then open it in Blender (Space plays the cars)
FOLLOW=3 CARS=40 bash runs/blender_examples.sh city   # 40 cars, the camera behind car 3
```

Every successful `python -m cli` command gets its own folder `out/<hash>/`
(git-ignored) with its outputs and `run.yaml`, which shows the command and
the parameters that differ from `kadmos/defaults.yaml`. See
[CLI reference → history](../docs/cli-reference.md#run-folders-history-replay-run).

```bash
python -m cli history        # all runs: hash, note, command
python -m cli HASH           # run one again
```

In Docker, prefix commands with `docker compose run --rm -T dev`, or
`docker compose run --rm gui` for views (see
[docs/docker.md](../docs/docker.md)). A view stays open until you close the
window and is not recorded as a run.

## Cities

- `5ab814f818a2` Mixed-density city on generated maps: highways, ring roads, river, hills

  ```bash
  python -m cli pipeline lsystem --preset city --maps --seed 7 -o city
  python -m cli view out/5ab814f818a2/city.xodr --scenegraph out/5ab814f818a2/city_scene.osgt   # look at it
  ```

- `92c59af7b533` Manhattan grid: alternating one-way avenues and streets, ring road

  ```bash
  python -m cli pipeline lsystem --preset manhattan_like --seed 1 -o manhattan
  python -m cli view out/92c59af7b533/manhattan.xodr --scenegraph out/92c59af7b533/manhattan_scene.osgt   # look at it
  ```

- `7fab2c945c70` Paris: star of avenues, rings, grid outside

  ```bash
  python -m cli pipeline lsystem --preset paris -o paris
  python -m cli view out/7fab2c945c70/paris.xodr --scenegraph out/7fab2c945c70/paris_scene.osgt   # look at it
  ```

- `268166b6c479` Suburb: cul-de-sac bulbs, suburban cross-section

  ```bash
  python -m cli pipeline lsystem --preset suburb --seed 1 --cross-section suburban -o suburb
  python -m cli view out/268166b6c479/suburb.xodr --scenegraph out/268166b6c479/suburb_scene.osgt   # look at it
  ```

- `edb73c707dcf` Mixed city: style-map districts on generated maps

  ```bash
  python -m cli pipeline lsystem --preset mixed_city --maps --seed 1 -o mixed_city
  python -m cli view out/edb73c707dcf/mixed_city.xodr --scenegraph out/edb73c707dcf/mixed_city_scene.osgt   # look at it
  ```

- `ccf2517c30bf` Hill town: contour streets on hilly maps

  ```bash
  python -m cli pipeline lsystem --preset hill_town --maps --seed 1 -o hill_town
  python -m cli view out/ccf2517c30bf/hill_town.xodr --scenegraph out/ccf2517c30bf/hill_town_scene.osgt   # look at it
  ```

- `faff0bc7b820` City with freeways and overpasses

  ```bash
  python -m cli pipeline lsystem --preset city --maps --seed 1 --set highway_crossings=separated -o freeways
  python -m cli view out/faff0bc7b820/freeways.xodr --scenegraph out/faff0bc7b820/freeways_scene.osgt   # look at it
  ```

- `286a8d098a10` Freeway corridor with a diamond interchange, lane adds and drops

  ```bash
  python -m cli pipeline lsystem --preset highway_corridor --maps --seed 1 -o highway_corridor
  python -m cli view out/286a8d098a10/highway_corridor.xodr --scenegraph out/286a8d098a10/highway_corridor_scene.osgt   # look at it
  ```

- `d1dbd2e38b12` City on other maps (seed 42): its own highways, river and hills

  ```bash
  python -m cli pipeline lsystem --preset city --maps --seed 42 -o city_s42
  python -m cli view out/d1dbd2e38b12/city_s42.xodr --scenegraph out/d1dbd2e38b12/city_s42_scene.osgt   # look at it
  ```

- `73b55b08f5b3` City with the rural cross-section: wider medians, rural speeds and signs

  ```bash
  python -m cli pipeline lsystem --preset city --maps --seed 5 --cross-section rural -o city_rural
  python -m cli view out/73b55b08f5b3/city_rural.xodr --scenegraph out/73b55b08f5b3/city_rural_scene.osgt   # look at it
  ```

- `c07b330aceca` Denser city: streets branch more often (branch_prob 0.8)

  ```bash
  python -m cli pipeline lsystem --preset city --maps --seed 9 --set branch_prob=0.8 -o city_dense
  python -m cli view out/c07b330aceca/city_dense.xodr --scenegraph out/c07b330aceca/city_dense_scene.osgt   # look at it
  ```

- `7e7f87212059` City with larger blocks (200 x 120 m)

  ```bash
  python -m cli pipeline lsystem --preset city --maps --seed 3 --set block_size=[200,120] -o city_big_blocks
  python -m cli view out/7e7f87212059/city_big_blocks.xodr --scenegraph out/7e7f87212059/city_big_blocks_scene.osgt   # look at it
  ```

- `87c8f88f583c` Paris on another seed: a different star and rings

  ```bash
  python -m cli pipeline lsystem --preset paris --seed 7 -o paris_s7
  python -m cli view out/87c8f88f583c/paris_s7.xodr --scenegraph out/87c8f88f583c/paris_s7_scene.osgt   # look at it
  ```

- `10746926dd28` Organic town: the grid bent by smooth noise

  ```bash
  python -m cli pipeline lsystem --preset organic_town --seed 3 -o organic_town
  python -m cli view out/10746926dd28/organic_town.xodr --scenegraph out/10746926dd28/organic_town_scene.osgt   # look at it
  ```

- `f308e92b0fd0` Skewed grid: streets cross the avenues at 60-90 deg, in patches

  ```bash
  python -m cli pipeline lsystem --preset skewed_grid --seed 5 -o skewed_grid
  python -m cli view out/f308e92b0fd0/skewed_grid.xodr --scenegraph out/f308e92b0fd0/skewed_grid_scene.osgt   # look at it
  ```

- `02483e8cfc47` Suburb without HD maps: the plain driving-lane network

  ```bash
  python -m cli pipeline lsystem --preset suburb --seed 7 --no-hd -o suburb_plain
  python -m cli view out/02483e8cfc47/suburb_plain.xodr --scenegraph out/02483e8cfc47/suburb_plain_scene.osgt   # look at it
  ```

- `002de1a2ea9c` Mixed city with three rivers and their bridges

  ```bash
  python -m cli pipeline lsystem --preset mixed_city --maps --seed 11 --map-set terrain.rivers=3 -o mixed_rivers
  python -m cli view out/002de1a2ea9c/mixed_rivers.xodr --scenegraph out/002de1a2ea9c/mixed_rivers_scene.osgt   # look at it
  ```

- `910b1929a11a` Hill town on other maps (seed 7)

  ```bash
  python -m cli pipeline lsystem --preset hill_town --maps --seed 7 -o hill_town_s7
  python -m cli view out/910b1929a11a/hill_town_s7.xodr --scenegraph out/910b1929a11a/hill_town_s7_scene.osgt   # look at it
  ```

- `fa00449f1b1f` Freeway corridor on other maps (seed 42): seed point moved off a river

  ```bash
  python -m cli pipeline lsystem --preset highway_corridor --maps --seed 42 -o highway_corridor_s42
  python -m cli view out/fa00449f1b1f/highway_corridor_s42.xodr --scenegraph out/fa00449f1b1f/highway_corridor_s42_scene.osgt   # look at it
  ```

- `ed52944af861` Manhattan grid on another seed

  ```bash
  python -m cli pipeline lsystem --preset manhattan_like --seed 7 -o manhattan_s7
  python -m cli view out/ed52944af861/manhattan_s7.xodr --scenegraph out/ed52944af861/manhattan_s7_scene.osgt   # look at it
  ```
