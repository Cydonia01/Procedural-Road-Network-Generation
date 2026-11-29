# 3D scene

esmini draws only the roads. `kadmos/scene/` adds the ground, bridge
structures and simple buildings around them, as an OpenSceneGraph
file esmini loads as its `SceneGraphFile`. The ground and the structures
follow the built `.xodr` itself (what esmini draws), the buildings the
[fitted roads](geometry.md#fitted-roads), so nothing covers or floats over a
road.

```bash
python -m cli pipeline lsystem --set start=[0,0] --set extent=[1000,320] -o city
python -m cli pipeline lsystem --preset city --maps -o hills
python -m cli view out/<hash>/hills.xodr --scenegraph out/<hash>/hills_scene.osgt
```

`pipeline` writes the scene by default ([options](cli-reference.md#pipeline)):

| Run | Writes | Contents |
|--------|--------|----------|
| `pipeline` with an elevation map | `PREFIX_scene.osgt` | Ground and bridges, plus the buildings (`--no-buildings` leaves them out) |
| `pipeline` without one, or with `--no-ground` | `PREFIX_buildings.osgt` | Buildings only (`--no-buildings`: no scene) |
| `ground` command | `scene.osgt` | The same, from map files and a built `.xodr` ([CLI](cli-reference.md#ground)) |
| `pipeline --gltf`, `export-gltf` | `PREFIX.glb` | The same scene with our own road mesh, for Blender ([below](#blender-export-glb)) |

esmini takes a single SceneGraphFile, so ground and buildings share one
file. `view --scenegraph` shows it with the roads.

## Ground

`ground.py` and `surface.py`, parameters under `ground:`.

- **Road surfaces.** `surface.py` reads the built `.xodr`: for every road
  and connecting road, its outer edges every 2 m, with their heights from
  the elevation profile, the superelevation and any lane `<height>` (the
  generated roads have none). The strips between the edges (outside bridges)
  and the junction fills make up the footprint.
- **Mesh.** The elevation map becomes a grid every `cell_size` (20 m). A
  cell a road or the shoreline crosses is triangulated again (constrained
  Delaunay) over the part outside the roads; the other cells keep their two
  triangles. Points of a cell shared with its neighbour get one vertex.
- **Footprint cut.** No triangle lies over a road. The ground meets each road
  along its outer edge, `below_road` (0.03 m) below the edge's height, and
  reaches `under_road` (0.2 m) in under it, so no gap shows where esmini
  draws a curved edge as chords. With HD maps the outer edge is the
  driving lanes' (the roads have no side lanes), so the ground runs right up
  to the carriageway.
- **Side slopes.** Within `slope_reach` (40 m) of a road edge the ground
  stays within `side_slope` (0.5, i.e. 1:2) times the distance of the edge's
  height: an embankment where the road runs above the land, a cut where it
  runs below. Water is only ever lowered.
- **Bridges.** Land under a bridge is lowered to `under_bridge` (2 m) below
  the deck, never raised. It is not cut out.
- **Shoreline.** The water area is the union of the terrain map's water
  cells, rounded by a closing and an opening `shore_smoothing` cells wide,
  simplified and corner-cut, so the raster's stair steps become a smooth
  line. Cells it crosses are split along it: water colour on one side, land
  colour on the other. Land and vegetation still blend over a cell.
- **Check.** The pipeline logs how many samples of the driven surface (every
  2 m along each road, at a quarter, half and three quarters across) the
  ground covers (`poke_through`); a warning if any. A test holds it at 0.
- The `ground` command needs the `.xodr` (`--xodr`) to cut the ground;
  without it the mesh follows the elevation map only.

## Structures

`structures.py`, parameters under `structures:` (`enabled: false` leaves
them out). esmini draws a bridge as a road surface in the air.

- **Decks.** Under each `<objects><bridge>` stretch, a deck `deck_depth`
  (1 m) thick, its sides rising `parapet` (1 m) above the road's outer edges.
- **Piers.** Every `pier_spacing` (30 m) along a longer bridge, a pier
  `pier_size` (1.5 m) thick and half the deck wide, from below the ground to
  the deck; none on another road, none where the deck is less than 1 m above
  the ground.

## Junction surface

`junctions.py`, parameters under `scene:`. Parts of a junction that no lane
covers (corners no turn follows, slivers between turning lanes) are found by
the builder and listed in the sidecar as `junction_fills`. When the pipeline
writes a scene (ground or buildings), it draws them as flat triangles
on the junction plane, `fill_below` (0.02 m) under the lanes and reaching
`fill_grow` (0.05 m) in under them, since their outline is simplified by up to
5 cm. The colour is `asphalt_color` (the mean of esmini's `resources/models/asphalt.jpg`).
`junction_fill: false` leaves them out of the scene. The `.xodr` always
describes the same areas as `<object type="patch">` ([OpenDRIVE](opendrive.md)),
which esmini draws on top in a plain, lighter grey; making that look match
is open.

## Buildings

`buildings.py`, parameters under `buildings:`.

1. **Blocks** are the bounded faces of the road graph (shapely
   `polygonize`), drawn along the fitted roads, so buildings follow the
   curves.
2. **Footprint.** A block minus every road widened by its half width plus
   `setback` (7 m): a strip of ground between the road edge and the
   buildings. Dead-end roads inside a block stay clear too. With HD maps
   the half width includes the road's [median](geometry.md#cross-sections).
   A left-turn pocket widens its approach by a lane, from the junction trim
   over the pocket length and taper.
3. **Rounded corners.** Convex corners are rounded by `corner_radius` (6 m),
   so buildings keep clear of turning paths.
4. **Parcels** (`parcels.py`, `parcels: true`). Each block area is split by
   recursive oriented-box splits (Vanegas et al. 2012): lengthwise in the
   middle while a piece is deeper than `depth` allows (two rows back to
   back), then across, at a seeded 40–60 %, while it is wider than the
   `frontage` maximum. Parcels without street frontage (at least half the
   least frontage on the area's outline) stay empty as courtyards.
5. **One building per parcel,** inset `inset` (1.5 m) on every side with
   sharp corners; under `min_area` (150 m²) none. No building on water, in
   parks or in forest (terrain map).
6. **Height** between `min_height` and `max_height` (12–60 m): with a
   population map it grows with the density under the building, reaching
   `max_height` at `height_density` (10 000 people/km²), with a seeded
   log-normal spread; otherwise random. `parcels: false` gives the older
   one building per block area, at a random height.
7. **Extruded.** The roof is triangulated by ear clipping (Delaunay for
   holes), and the walls get outward normals.
8. **With maps,** a building stands on the ground. Its base is 1 m below the
   lowest ground under it, and its height counts from the highest. Footprints
   touching water are dropped.

## Blender export (.glb)

esmini builds its road mesh from the `.xodr` itself, so the `.osgt` holds no
roads. For Blender, `pipeline --gltf` (or `export-gltf` on a built `.xodr`)
writes one binary glTF 2.0 file with the roads and the scene meshes:

```bash
python -m cli pipeline lsystem --preset hill_town --maps --gltf -o hills
python -m cli export-gltf out/<hash>/hills.xodr --map-file elevation=out/<hash>/hills_elevation.npz \
    --map-file terrain=out/<hash>/hills_terrain.npz --graph out/<hash>/hills.json --buildings
```

Blender: *File → Import → glTF 2.0*, or the scene script below. A city is
several kilometres wide: raise the view's *Clip End*.

### Textures

Without textures every material is a plain colour. To get real surfaces,
download the texture library once per checkout:

```bash
python scripts/fetch_textures.py            # into assets/textures/ (git-ignored, about 30 MB)
```

The script needs only Python's standard library, so it runs on the host
too. It downloads two kinds of files, and records each one's source and
licence in `assets/textures/manifest.json`:

- **Surfaces** from [ambientCG](https://ambientcg.com) (CC0): asphalt,
  concrete, paving, grass, ground, a facade and roof gravel. Each comes with
  its colour, OpenGL normal and roughness maps, and its real size.
- **German sign images** from Wikimedia Commons (public domain as official
  works): one PNG per sign type the builder writes, and every speed limit
  from 10 to 130 km/h.

From then on every `.glb` embeds the images of the materials the manifest
names (`gltf.textures`; `$KADMOS_TEXTURES` overrides it, `off` for plain
colours):

- Surfaces are tiled at their real size: UVs are in metres, and
  KHR_texture_transform scales them by 1 / tile.
- A sign with an image gets one face over its whole plate showing it,
  with transparent texels cut out.

Any glTF viewer then shows the textured scene. Each `.glb` grows by about
26 MB of images.

### Scene script

```bash
blender -b --python scripts/blender_scene.py -- NET.glb --blend NET.blend [--render NET.png]
        [--engine eevee|cycles] [--samples N] [--size W H] [--camera=X,Y,Z,TX,TY,TZ]
        [--follow N] [--frame F] [--fps 24]
```

Use `flatpak run org.blender.Blender` for `blender` with the Flatpak, and
give absolute paths, because the sandbox does not see `/tmp`. Leave out
`-b` to stay in the UI.

The script imports the `.glb` and adds what glTF has no place for:

- a sun and a sky;
- a camera, looking at the whole network from the south-west, or from
  `--camera` (position and target in the `.glb`'s coordinates [m]);
- clip distances that fit the city, and every 3D view in Material Preview
  (Blender's default Solid shading shows grey clay, without textures or
  colours);
- render settings.

It then saves a `.blend` and/or renders one image. Cycles renders without a
GPU; EEVEE needs one.

### Cars

`--cars N` (with `export-gltf`, or `pipeline --gltf`) adds N cars that drive
through the city as glTF animations (`traffic.py`, parameters under
`traffic:`). They are for presentation only, like the cars of esmini's
viewer: each follows lane centres and takes a random way at each junction,
and does not see other cars, signals or right of way.

- **Lane graph.** Built from the `.xodr`'s links: lane links between lane
  sections, road links with their contact points, and junction connections
  onto connecting roads. Right-hand traffic: lanes with negative ids run in
  +s. Lanes from which every way ends (a lane that tapers out, a road that
  ends, a turn pocket without a turn) are cut off, so cars keep driving.
- **Routes.** Cars start on driving lanes outside junctions, at least
  `traffic.spacing` (30 m) apart. Each drives at its road's `<speed>` for
  `traffic.duration` (120 s), keyed `traffic.rate` (10) times a second,
  heading and pitch along its lane. Routes are deterministic for `--seed`.
- **Models.** Real vehicles from
  [openx-assets](https://github.com/vevalabs/openx-assets): 28 cars, 6 vans
  and 3 trucks in their own materials. Download them once per checkout:

  ```bash
  python scripts/fetch_vehicles.py    # into assets/vehicles/ (git-ignored, 40 MB)
  ```

  The script downloads release `20261015` (`openx-assets-glb.zip`), checks
  it against a pinned sha256, and writes `manifest.json` with each model's
  name, category, length, licence and copyrights.
  - Each car gets a seeded random model of `traffic.vehicle_categories`
    (`car`, `van`). The routes don't depend on the models.
  - The models are already in the car frame (x forward, origin on the
    ground). Each one is imported into the `.glb` once, and its node tree
    hangs under every car object that uses it (`car_NNN_<model>`).
  - **Body colours.** Each car gets a seeded random paint, in about the
    shares seen on real roads: white, black, silver and grey most often,
    then blue, red, green and beige, and sometimes the model's own colour.
    The paint is the model's `Body` material. For each colour the `.glb`
    holds a copy of it (`Body_<rrggbb>`) and of the meshes that use it;
    their vertex data stays shared. The colours don't change the routes or
    the models.
  - **Wheels.** The wheels (`Grp_Wheel_[Steering_]Rotating_<axle>_<side>`)
    roll with the distance the car has driven: angle = distance / radius,
    the radius being the hub's height. Their keys are close enough that a
    wheel never turns more than 1.5 rad between two, so the interpolation
    always turns it forwards. That makes about 2 MB of keys for 20 cars
    over 120 s. Like any film, a playback at 24 frames per second can show
    fast wheels turning slowly or backwards (the wagon-wheel effect).
  - Without the models (`traffic.vehicles`; `$KADMOS_VEHICLES`, `off`), the
    cars are low-poly boxes in six colours (`car_NNN`).
- **Credits.** The models are `MPL-2.0 AND CC-BY-4.0`; most derive from
  Sketchfab works under CC BY 4.0. **Credit their authors wherever you show
  renders or videos.**
  - The `.glb` carries the credits of the models it uses, in
    `asset.copyright` and the scene extras (`kadmos_credits`).
  - The scene script prints them and keeps them in a text block named
    *Credits* in the `.blend`.
  - The licence texts are in `assets/vehicles/LICENSES/`.

In Blender:

- **Space** plays the animation, looping; the scene script sets the
  timeline to its length.
- The viewport stays yours: orbit, pan, or fly / walk mode (Shift+\`).
- `--follow N` adds a camera riding behind car N (Numpad 0 looks through
  it). Use `--frame F` to render that moment.

```bash
python -m cli pipeline lsystem --preset hill_town --maps --gltf --cars 20 -o hills
flatpak run org.blender.Blender --python $PWD/scripts/blender_scene.py -- $PWD/out/<hash>/hills.glb --follow 0
```

### What the .glb holds

- **Roads** (`roads.py`). Every lane of every road is a strip between its
  inner and outer border. It is sampled every `gltf.step` (2 m) and at both
  ends of each lane section. It follows the reference line, lane offset,
  widths, elevation, superelevation and lane `<height>`, as `surface.py`
  does for the ground. Lanes of type `none` are left out. UVs are (s, t) in
  metres, so a tiling texture keeps its scale along and across the road.
- **Junctions.** Connecting roads overlap by design. Drawn one by one,
  their coinciding surfaces flicker and shade each other in a renderer. So
  each junction's connecting-road lanes are merged into one flat surface on
  the plane through them, with UVs (x, y). Hairline gaps between lanes are
  closed. Junctions are planar to a few millimetres; one further than 5 cm
  from a plane keeps its strips. The junction fills join the roads.
- **Marks** (`marks.py`, `gltf.marks`). Every lane `<roadMark>` lies on its
  lane's outer border, or on the lane offset for the centre lane. It runs
  from its sOffset to the next mark or the end of the section:
  - Each `<type>/<line>` is one line (tOffset, width, dash `length` and
    `space`, sOffset).
  - A mark without lines is one line, solid or broken (3 m / 9 m), or two
    lines for double types.
  - Type `none` draws nothing.
  - Marking objects (`<object type="roadMark">`: stop and yield lines, turn
    arrows) draw each `<marking>` as a line of its width through the
    corners it references, dashed by `lineLength` / `spaceLength`.

  Marks lie `gltf.mark_lift` (0.02 m) above the road surface, with UVs
  (s, t).
- **Signs and lights** (`signals.py`, `gltf.signals`). Every `<signal>`
  stands at its (s, t) on the road surface, facing the traffic it is for
  (orientation `+`: drivers going in +s), turned further by hOffset.
  - A sign has a post, and a plate of its width and height from `zOffset`
    up, in its shape: octagon (206), triangles (205, 301, 103, 105),
    diamonds (306, 307), circles (274, 209, 214, 215), or a square.
  - The plate has a rim, a face and a grey back. The face's material is
    named after the sign (`sign_DE_274_80`, `sign_DE_206`, ...) and has UVs
    0..1 across the plate. With the sign's image ([textures](#textures)), one
    face covers the plate and shows it.
  - A light (dynamic signal) has a post, a dark housing and three lamps
    (red, amber, green), all plain colours.
- **Nodes.** `roads`, `marks`, `signals`, `ground`, `structures` and
  `buildings`, one object each in Blender. Each node has one primitive per
  material.
- **Ground, structures, buildings.**
  - The ground is split per triangle into `ground_land`,
    `ground_vegetation` (mostly vegetation colour) and `water` (a smooth,
    reflecting blue), with UVs (x, y).
  - Untextured land and vegetation keep the terrain colours as vertex
    colours.
  - Buildings are split into `building_wall` and `building_roof`. Walls
    get UVs along the facade and up from its base, so a facade texture
    stands upright on the ground. Roofs and anything else facing up get
    (x, y).
  - Structures (`concrete`) get UVs the same way.
- **Materials.** Every material is named, so it can be textured or replaced
  in Blender:
  - `lane_<type>` for each lane type in `gltf.lane_colors` (`driving`,
    `median`, ...); other types use `lane_other`.
  - `mark_white`, `mark_yellow`, ... for the marks.
  - `pole`, `sign_back`, `sign_rim_*`, `sign_<country>_<type>...`,
    `light_housing` and `light_red` / `_amber` / `_green` for the signals.
  - `ground_land`, `ground_vegetation`, `water`, `concrete`,
    `building_wall` and `building_roof` for the scene.

  Colours are given as displayed (sRGB) and written linear, as glTF
  requires. UVs follow glTF, where v runs down the image.
- **Axes.** glTF is y-up. Points are written as (x, z, −y) after subtracting
  an origin near the network's centre, which keeps float32 vertices precise
  on big maps. Blender's importer turns the scene back to z-up, in OpenDRIVE
  axes around that origin. The origin is stored in the scene's extras
  (`kadmos_origin`, [m]) and logged.

`gltf.py` is a small writer of its own (numpy and `struct`, no glTF
library).

## Formats

- **`.osgt`** (OpenSceneGraph ASCII, z-up; `osgt.py`): what esmini loads.
  - esmini's bundled OSG can't read `.obj`.
  - esmini loads scene graphs only when it has a window (`view`).
- **`.glb`** (binary glTF 2.0, y-up; `gltf.py`): the whole scene with the
  roads, for Blender ([above](#blender-export-glb)).
- **`.obj` + `.mtl`** (y-up by default, `buildings.y_up`): buildings only, for
  Blender, MeshLab and similar tools.
