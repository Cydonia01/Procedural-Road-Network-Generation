"""Open a KADMOS .glb in Blender with light, sky and a camera; save a .blend and/or render.

    blender -b --python scripts/blender_scene.py -- NET.glb [--blend OUT.blend] [--render OUT.png]
            [--engine eevee|cycles] [--samples N] [--size W H] [--camera=X,Y,Z,TX,TY,TZ]
            [--follow N] [--frame F] [--fps 24] [--textures DIR]
    blender --python scripts/blender_scene.py -- NET.glb          # the same, left open in the UI

(Flatpak: ``flatpak run org.blender.Blender`` for ``blender``; paths absolute,
the sandbox does not see /tmp.)

The .glb carries everything else: geometry in OpenDRIVE axes around the
origin in its extras (``kadmos_origin``), materials with their embedded
textures (scripts/fetch_textures.py, then `export-gltf` / `pipeline --gltf`).
This script adds what glTF has no place for:

- the sky: the HDR panorama scripts/fetch_textures.py downloaded (``sky`` in
  its manifest, --textures, default the repository's assets/textures), which
  lights the scene; without it Blender's own sky and a sun,
- variation that breaks the tiling of ground, road, concrete and roof
  textures: each image is mixed with a second, larger and turned copy of
  itself and darkened or lightened in patches tens of metres wide (noise in
  world coordinates),
- small waves on the water (a noise bump),
- the trees as one object per kind: the importer makes every instance of the
  .glb's trees_<kind> nodes (EXT_mesh_gpu_instancing) an object of its own,
  thousands of them, which slows the viewport down; they are replaced by a
  point cloud (position, turn, scale per tree) instancing the kind's mesh
  with Geometry Nodes,
- a camera looking at the whole network from the south-west, or from --camera
  (position and target in the .glb's coordinates [m]),
- clip distances fitting a city several kilometres wide, in the camera and in
  every 3D view, and those views in Material Preview (Solid shading shows no
  textures) without relationship lines (each instanced tree is a child of
  its kind's empty) and with nothing selected,
- the render settings (engine, samples, size),
- the vehicle models' credits (their licence asks for them) printed and kept
  in a text block "Credits",
- with cars in the .glb (``--cars``): the timeline over their animation
  (Space plays it, looping), and with --follow N a camera riding behind car N
  (the scene camera; Numpad 0 looks through it). The viewport camera stays
  free: orbit, pan, or fly / walk (Shift+`).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Optional

CHASE_OFFSET = (-12.0, 0.0, 4.5)  # follow camera behind and above the car, in its frame [m]
SKY_TYPES = ("MULTIPLE_SCATTERING", "NISHITA", "SINGLE_SCATTERING", "HOSEK_WILKIE")
ENGINES = {"eevee": ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"), "cycles": ("CYCLES",)}
TEXTURES = Path(__file__).resolve().parents[1] / "assets" / "textures"
TILED = ("ground_", "lane_", "concrete", "building_roof")  # materials whose tiling is broken up
SECOND_SCALE, SECOND_TURN = 0.37, 0.7  # the second copy: UVs times this, turned by this [rad]
BLEND_PATCH, SHADE_PATCH = 45.0, 18.0  # size of the noise patches mixing / shading [m]
SHADE_RANGE = (0.85, 1.12)  # brightness of the shading patches
WAVE_SCALE, WAVE_BUMP = 1.5, 0.12  # water ripples: noise scale [1/m], bump strength


def parse_args(argv: list[str]) -> argparse.Namespace:
    """The script's own arguments: those after "--" on Blender's command line."""
    own = argv[argv.index("--") + 1:] if "--" in argv else []
    p = argparse.ArgumentParser(prog="blender_scene.py", description=__doc__.splitlines()[0])
    p.add_argument("glb", help=".glb written by export-gltf or pipeline --gltf")
    p.add_argument("--blend", help="save the scene as this .blend")
    p.add_argument("--render", help="render one image to this .png")
    p.add_argument("--engine", choices=sorted(ENGINES), default="eevee", help="render engine (default %(default)s)")
    p.add_argument("--samples", type=int, default=64, help="render samples (default %(default)s)")
    p.add_argument("--size", type=int, nargs=2, default=(1920, 1080), metavar=("W", "H"),
                   help="render size [px] (default 1920 1080)")
    p.add_argument("--camera", help="X,Y,Z,TX,TY,TZ: camera position and target [m] (default: overview)")
    p.add_argument("--follow", type=int, metavar="N",
                   help="camera behind car N (cars: export-gltf / pipeline --gltf with --cars)")
    p.add_argument("--frame", type=int, default=1, help="frame --render shows (default %(default)s)")
    p.add_argument("--fps", type=int, default=24, help="playback frames per second (default %(default)s)")
    p.add_argument("--textures", default=str(TEXTURES),
                   help="texture library with the sky (scripts/fetch_textures.py; default %(default)s)")
    args = p.parse_args(own)
    if args.camera is not None:
        values = [float(v) for v in args.camera.split(",")]
        if len(values) != 6:
            p.error("--camera expects X,Y,Z,TX,TY,TZ")
        args.camera = values
    return args


def overview(lo: tuple[float, float, float], hi: tuple[float, float, float]) -> list[float]:
    """Camera position and target [m] seeing a bounding box from the south-west, 35 degrees
    down: target its centre, distance about its diagonal."""
    cx, cy, cz = ((a + b) / 2 for a, b in zip(lo, hi))
    size = max(math.hypot(hi[0] - lo[0], hi[1] - lo[1]), 1.0)
    d = 0.8 * size
    pitch, bearing = math.radians(35), math.radians(45)
    flat = d * math.cos(pitch)
    return [cx - flat * math.cos(bearing), cy - flat * math.sin(bearing), cz + d * math.sin(pitch), cx, cy, cz]


def sky_file(folder: str) -> Optional[Path]:
    """The sky panorama of the texture library in folder, if it has one."""
    manifest = Path(folder) / "manifest.json"
    if not manifest.is_file():
        return None
    entry = json.loads(manifest.read_text()).get("sky")
    path = Path(folder) / entry["file"] if entry else None
    return path if path is not None and path.is_file() else None


def _socket(sockets, identifier: str):
    return next(s for s in sockets if s.identifier == identifier)


def break_tiling(material) -> bool:
    """Mix the image feeding the material's base colour with a larger, turned copy of itself
    (noise patches decide which shows) and shade it in patches; False if it has none."""
    tree = material.node_tree
    if tree is None:
        return False
    bsdf = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    image, todo = None, [bsdf.inputs["Base Color"]] if bsdf is not None else []
    while todo and image is None:  # upstream from the base colour to its image
        for link in todo.pop().links:
            if link.from_node.type == "TEX_IMAGE" and link.from_node.image is not None:
                image = link.from_node
            else:
                todo.extend(link.from_node.inputs)
    if image is None:
        return False
    nodes, links = tree.nodes, tree.links
    targets = [link.to_socket for link in image.outputs["Color"].links]
    uv = image.inputs["Vector"].links[0].from_socket if image.inputs["Vector"].links else None
    if uv is None:
        coords = nodes.new("ShaderNodeUVMap")
        uv = coords.outputs["UV"]
    turn = nodes.new("ShaderNodeMapping")
    turn.inputs["Scale"].default_value = (SECOND_SCALE, SECOND_SCALE, 1.0)
    turn.inputs["Rotation"].default_value = (0.0, 0.0, SECOND_TURN)
    turn.inputs["Location"].default_value = (0.31, 0.17, 0.0)
    links.new(uv, turn.inputs["Vector"])
    second = nodes.new("ShaderNodeTexImage")
    second.image, second.interpolation = image.image, image.interpolation
    links.new(turn.outputs["Vector"], second.inputs["Vector"])
    position = nodes.new("ShaderNodeNewGeometry").outputs["Position"]

    def patches(size: float, lo: float, hi: float):
        noise = nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 1.0 / size
        noise.inputs["Detail"].default_value = 3.0
        links.new(position, noise.inputs["Vector"])
        ramp = nodes.new("ShaderNodeMapRange")
        ramp.inputs["From Min"].default_value, ramp.inputs["From Max"].default_value = 0.4, 0.6
        ramp.inputs["To Min"].default_value, ramp.inputs["To Max"].default_value = lo, hi
        links.new(noise.outputs["Fac"], ramp.inputs["Value"])
        return ramp.outputs["Result"]

    mix = nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    links.new(patches(BLEND_PATCH, 0.0, 1.0), _socket(mix.inputs, "Factor_Float"))
    links.new(image.outputs["Color"], _socket(mix.inputs, "A_Color"))
    links.new(second.outputs["Color"], _socket(mix.inputs, "B_Color"))
    shade = nodes.new("ShaderNodeHueSaturation")
    links.new(_socket(mix.outputs, "Result_Color"), shade.inputs["Color"])
    links.new(patches(SHADE_PATCH, *SHADE_RANGE), shade.inputs["Value"])
    for target in targets:
        links.new(shade.outputs["Color"], target)
    return True


def add_waves(material) -> None:
    """Small ripples on a material (the water): a noise bump on its normal."""
    tree = material.node_tree
    bsdf = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None) if tree else None
    if bsdf is None:
        return
    noise = tree.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = WAVE_SCALE
    noise.inputs["Detail"].default_value = 6.0
    tree.links.new(tree.nodes.new("ShaderNodeNewGeometry").outputs["Position"], noise.inputs["Vector"])
    bump = tree.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = WAVE_BUMP
    tree.links.new(noise.outputs["Fac"], bump.inputs["Height"])
    tree.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])


def instance_trees(scene) -> int:
    """Replace the importer's objects of each trees_<kind> node (an empty with one child
    object per tree, all sharing a mesh) by one point cloud instancing that mesh with
    Geometry Nodes; returns how many tree objects went."""
    import bpy

    kinds: dict = {}
    for obj in scene.objects:
        parent = obj.parent
        if obj.type == "MESH" and parent is not None and parent.type == "EMPTY" and parent.name.startswith("trees_"):
            kinds.setdefault(parent, []).append(obj)
    removed = 0
    for parent, trees in kinds.items():
        name = parent.name.split(".")[0]
        model = bpy.data.objects.new(f"{name}_model", trees[0].data)  # the shape, hidden
        scene.collection.objects.link(model)
        model.hide_set(True)
        model.hide_render = True
        points = bpy.data.meshes.new(name)
        points.from_pydata([tuple(t.matrix_world.translation) for t in trees], [], [])
        for attr, values in (("rot", [tuple(t.matrix_world.to_euler()) for t in trees]),
                             ("scl", [tuple(t.matrix_world.to_scale()) for t in trees])):
            layer = points.attributes.new(attr, "FLOAT_VECTOR", "POINT")
            layer.data.foreach_set("vector", [v for row in values for v in row])
        cloud = bpy.data.objects.new(name, points)
        scene.collection.objects.link(cloud)
        group = bpy.data.node_groups.new(f"{name} instances", "GeometryNodeTree")
        group.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        group.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        nodes, links = group.nodes, group.links
        given, out = nodes.new("NodeGroupInput"), nodes.new("NodeGroupOutput")
        info = nodes.new("GeometryNodeObjectInfo")
        info.inputs["Object"].default_value = model
        place = nodes.new("GeometryNodeInstanceOnPoints")
        links.new(given.outputs[0], place.inputs["Points"])
        links.new(info.outputs["Geometry"], place.inputs["Instance"])
        for attr, socket in (("rot", "Rotation"), ("scl", "Scale")):
            read = nodes.new("GeometryNodeInputNamedAttribute")
            read.data_type = "FLOAT_VECTOR"
            read.inputs["Name"].default_value = attr
            links.new(read.outputs["Attribute"], place.inputs[socket])
        links.new(place.outputs["Instances"], out.inputs[0])
        cloud.modifiers.new("trees", "NODES").node_group = group
        bpy.data.batch_remove([*trees, parent])
        removed += len(trees)
    return removed


def main(argv: Optional[list[str]] = None) -> None:
    import bpy
    from mathutils import Vector

    args = parse_args(sys.argv if argv is None else argv)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=args.glb)
    scene = bpy.context.scene
    trees = instance_trees(scene)
    meshes = [o for o in scene.objects if o.type == "MESH"]
    if not meshes:
        raise SystemExit(f"{args.glb}: no meshes")
    corners = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
    lo = tuple(min(c[k] for c in corners) for k in range(3))
    hi = tuple(max(c[k] for c in corners) for k in range(3))
    size = max(hi[0] - lo[0], hi[1] - lo[1], 1.0)

    # sky: the HDR panorama (it carries the sun), else Blender's sky and a sun
    world = bpy.data.worlds.new("kadmos sky")
    world.use_nodes = True
    nodes = world.node_tree.nodes
    background = nodes["Background"]
    hdri = sky_file(args.textures)
    if hdri is not None:
        env = nodes.new("ShaderNodeTexEnvironment")
        env.image = bpy.data.images.load(str(hdri))
        world.node_tree.links.new(env.outputs["Color"], background.inputs["Color"])
        background.inputs["Strength"].default_value = 1.0
    else:
        sky = nodes.new("ShaderNodeTexSky")
        available = {item.identifier for item in sky.bl_rna.properties["sky_type"].enum_items}
        sky.sky_type = next(t for t in SKY_TYPES if t in available)
        if hasattr(sky, "sun_disc"):
            sky.sun_disc = False
        if hasattr(sky, "sun_elevation"):
            sky.sun_elevation = math.radians(40)
        world.node_tree.links.new(sky.outputs["Color"], background.inputs["Color"])
        background.inputs["Strength"].default_value = 0.7
        sun = bpy.data.objects.new("sun", bpy.data.lights.new("sun", "SUN"))
        sun.data.energy = 4.0
        sun.data.angle = math.radians(1.0)
        sun.rotation_euler = (math.radians(50), 0.0, math.radians(40))
        scene.collection.objects.link(sun)
    scene.world = world

    # materials: tiling broken up, waves on the water
    varied = [m.name for m in bpy.data.materials if m.name.startswith(TILED) and break_tiling(m)]
    if "water" in bpy.data.materials:
        add_waves(bpy.data.materials["water"])

    # camera
    x, y, z, tx, ty, tz = args.camera or overview(lo, hi)
    cam = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    cam.location = (x, y, z)
    cam.rotation_euler = (Vector((tx, ty, tz)) - cam.location).to_track_quat("-Z", "Y").to_euler()
    cam.data.lens = 35
    cam.data.clip_start, cam.data.clip_end = 0.1, 4 * size
    scene.collection.objects.link(cam)
    scene.camera = cam
    for screen in bpy.data.screens:
        for area in screen.areas:
            for space in area.spaces:
                if space.type == "VIEW_3D":
                    space.clip_start, space.clip_end = 0.1, 4 * size
                    space.shading.type = "MATERIAL"  # textures and colours; Solid shows grey clay
                    # instanced trees are children of one empty per kind: no dashed line to it from each
                    space.overlay.show_relationship_lines = False

    # the cars' animation: the timeline covers it, looping when played (Space)
    scene.render.fps = args.fps
    ends = [a.frame_range[1] for a in bpy.data.actions]
    if ends:
        scene.frame_start, scene.frame_end = 1, int(math.ceil(max(ends)))
    if args.follow is not None:
        name = f"car_{args.follow:03d}"
        car = next((o for o in scene.objects if o.name == name or o.name.startswith(name + "_")), None)
        if car is None:  # car_NNN, or car_NNN_<vehicle model>
            raise SystemExit(f"{args.glb}: no {name} (export with --cars)")
        follow = bpy.data.objects.new("follow camera", bpy.data.cameras.new("follow camera"))
        follow.parent = car
        follow.location = CHASE_OFFSET
        follow.rotation_euler = (Vector((6.0, 0.0, 1.0)) - Vector(CHASE_OFFSET)).to_track_quat("-Z", "Y").to_euler()
        follow.data.lens = 28
        follow.data.clip_start, follow.data.clip_end = 0.1, 4 * size
        scene.collection.objects.link(follow)
        scene.camera = follow
    scene.frame_set(args.frame)
    for obj in scene.objects:  # the importer leaves everything selected (orange outlines)
        obj.select_set(False)

    # render settings
    for engine in ENGINES[args.engine]:  # render engines register at run time: try their names
        try:
            scene.render.engine = engine
            break
        except TypeError:
            continue
    if args.engine == "cycles":
        scene.cycles.samples = args.samples
    elif hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = args.samples
    scene.render.resolution_x, scene.render.resolution_y = args.size
    print(f"kadmos scene: {len(meshes)} objects, {size:.0f} m wide, engine {scene.render.engine}, "
          f"origin {list(scene.get('kadmos_origin', []))}, sky {hdri or 'Blender sky'}, "
          f"tiling broken up in {len(varied)} materials, {trees} trees instanced")
    credits = list(scene.get("kadmos_credits", []))
    if credits:  # the vehicle models' licence asks for them wherever the models are shown
        text = bpy.data.texts.new("Credits")
        text.write("Vehicle models (credit the authors when showing renders):\n" + "\n".join(credits) + "\n")
        print("vehicle model credits (also in the text block 'Credits'):\n  " + "\n  ".join(credits))

    if args.blend:
        bpy.ops.wm.save_as_mainfile(filepath=args.blend)
        print(f"saved {args.blend}")
    if args.render:
        scene.render.filepath = args.render
        bpy.ops.render.render(write_still=True)
        print(f"rendered {args.render}")


if __name__ == "__main__":
    main()
