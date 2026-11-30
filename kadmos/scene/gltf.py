"""Binary glTF 2.0 (.glb) writer, for Blender and other 3D tools.

A scene is a list of Nodes (roads, ground, buildings, ...), each a list of
Primitives: indexed triangles with positions, normals, optional UVs and
vertex colours, and one Material by name. World coordinates are OpenDRIVE's
(x east, y north, z up); glTF is y-up, so every point is written as
(x, z, -y) after subtracting an origin near the network's centre, which keeps
float32 vertices precise on big maps. Blender's importer turns the scene
back to z-up, so the network appears in OpenDRIVE axes around the origin;
the origin itself is kept in the scene's extras ("kadmos_origin").

Plain numpy and struct: no glTF library needed.
"""

from __future__ import annotations

import json
import logging
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

import numpy as np

from kadmos.scene.osgt import IndexedMesh, Mesh

log = logging.getLogger(__name__)

RGB = tuple[float, float, float]
FLOAT, UINT = 5126, 5125  # glTF component types
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963
REPEAT, CLAMP = 10497, 33071  # sampler wrap modes
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


@dataclass(frozen=True)
class Material:
    """A PBR metallic-roughness material: a base colour (sRGB, as displayed; written
    linear), and image files embedded in the .glb when given: base colour, OpenGL normal
    map, roughness map (greyscale; read from its green channel, metallic stays 0). tile:
    what one image covers along u, v [m] (UVs are in metres: KHR_texture_transform scales
    them by 1 / tile); None: UVs 0..1 across the image (sign faces)."""

    name: str
    color: RGB = (0.8, 0.8, 0.8)
    roughness: float = 0.9
    metallic: float = 0.0
    texture: Optional[Path] = None
    normal_map: Optional[Path] = None
    roughness_map: Optional[Path] = None
    tile: Optional[tuple[float, float]] = None
    alpha_mask: bool = False  # transparent texels cut out (sign images)


@dataclass
class Primitive:
    """Indexed triangles (counter-clockwise seen from outside) in world coordinates (z-up)."""

    material: str
    positions: np.ndarray  # (n, 3)
    normals: np.ndarray  # (n, 3), unit length
    indices: np.ndarray  # (3 m,)
    uvs: Optional[np.ndarray] = None  # (n, 2)
    colors: Optional[np.ndarray] = None  # (n, 3) sRGB in [0, 1] (written linear)


@dataclass
class Keyframes:
    """A node's motion: at each time [s], its position (world, z-up) and its rotation as a
    quaternion (x, y, z, w) in glTF's y-up axes. Linear interpolation between keys. Without
    positions only the rotation is animated (a model's part: in its parent's frame)."""

    times: np.ndarray  # (k,), increasing
    positions: Optional[np.ndarray]  # (k, 3) or None
    rotations: np.ndarray  # (k, 4)


@dataclass(frozen=True)
class Model:
    """A glTF scene to place under nodes (a vehicle): its JSON and binary chunk, read with
    read_glb, in the node's frame; credit: its licence and copyrights, for the .glb's
    asset.copyright. One buffer (the binary chunk), as GLB files have."""

    key: str
    doc: dict
    blob: bytes
    credit: str = ""


@dataclass(frozen=True)
class Instances:
    """Copies of a node's primitives (in its own frame: z-up, origin at the base) standing at
    positions (world, z-up), turned by yaw about the vertical and scaled; written as one node
    with EXT_mesh_gpu_instancing."""

    positions: np.ndarray  # (n, 3)
    yaws: np.ndarray  # (n,) [rad]
    scales: np.ndarray  # (n,)


@dataclass
class Node:
    """Primitives in world coordinates; with motion, in the node's own frame (z-up, x
    forward) instead, placed by the keyframes. model: a glTF scene hung under the node
    (imported once per key, its meshes shared by every node that uses it). paint: base
    colours (sRGB) for model materials by name, a copy of each material per colour (the
    meshes using them copied too, their vertex data shared). parts: rotations of model
    nodes by name (Keyframes without positions), replacing their own. instances: the
    primitives (in the node's own frame) repeated at many places."""

    name: str
    primitives: list[Primitive] = field(default_factory=list)
    motion: Optional[Keyframes] = None
    model: Optional[Model] = None
    paint: dict[str, RGB] = field(default_factory=dict)
    parts: dict[str, Keyframes] = field(default_factory=dict)
    instances: Optional[Instances] = None


def from_mesh(mesh: Union[Mesh, IndexedMesh], material: str, planar_uv: bool = False) -> Primitive:
    """A Primitive from a scene mesh (.osgt); per-vertex or per-triangle colours become
    vertex colours, a single colour is left to the material. planar_uv: UVs = (x, y) [m]."""
    if isinstance(mesh, IndexedMesh):
        pos = np.asarray(mesh.vertices, float).reshape(-1, 3)
        nrm = np.asarray(mesh.normals, float).reshape(-1, 3)
        col = np.asarray(mesh.colors, float).reshape(-1, 3)
        idx = np.asarray(mesh.indices, np.uint32)
    else:
        pos = np.asarray(mesh.tris, float).reshape(-1, 3)
        nrm = np.repeat(np.asarray(mesh.normals, float).reshape(-1, 3), 3, axis=0)
        col = (np.repeat(np.asarray(mesh.colors, float).reshape(-1, 3), 3, axis=0)
               if isinstance(mesh.colors, list) else None)
        idx = np.arange(len(pos), dtype=np.uint32)
    return Primitive(material, pos, nrm, idx, pos[:, :2].copy() if planar_uv else None, col)


def scene_origin(nodes: list[Node]) -> np.ndarray:
    """Centre of the bounding box of every position (of nodes without motion or instances), rounded to
    whole metres."""
    pts = [p.positions for n in nodes if n.motion is None and n.instances is None for p in n.primitives
           if len(p.positions)]
    if not pts:
        return np.zeros(3)
    allp = np.vstack(pts)
    return np.round((allp.min(axis=0) + allp.max(axis=0)) / 2)


def linear(c: np.ndarray) -> np.ndarray:
    """sRGB colour values in [0, 1] -> linear, as glTF stores colours."""
    c = np.clip(np.asarray(c, float), 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _y_up(v: np.ndarray) -> np.ndarray:
    """z-up (x, y, z) -> y-up (x, z, -y), a proper rotation."""
    return np.column_stack([v[:, 0], v[:, 2], -v[:, 1]])


def write_glb(path: Union[str, Path], nodes: list[Node], materials: list[Material],
              origin: Optional[np.ndarray] = None) -> np.ndarray:
    """Write the nodes as one .glb; returns the origin subtracted (z-up world) [m].
    Primitives without triangles are left out; every material a primitive names must
    be in materials."""
    origin = scene_origin(nodes) if origin is None else np.asarray(origin, float)
    mat_index = {m.name: k for k, m in enumerate(materials)}
    blob = bytearray()
    views: list[dict] = []
    accessors: list[dict] = []
    images: list[dict] = []
    textures: list[dict] = []

    image_index: dict[Path, int] = {}
    texture_index: dict[tuple[int, bool], int] = {}
    samplers = [{"wrapS": REPEAT, "wrapT": REPEAT, "magFilter": 9729, "minFilter": 9987},
                {"wrapS": CLAMP, "wrapT": CLAMP, "magFilter": 9729, "minFilter": 9987}]
    transform_used = False

    def add_bytes(raw: bytes) -> int:
        while len(blob) % 4:
            blob.append(0)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(raw)})
        blob.extend(raw)
        return len(views) - 1

    def texture(path: Path, tile: Optional[tuple[float, float]]) -> dict:
        """A textureInfo for an image file (embedded once), repeating with tile, clamped without."""
        nonlocal transform_used
        path = Path(path)
        if path not in image_index:
            images.append({"bufferView": add_bytes(path.read_bytes()), "mimeType": MIME[path.suffix.lower()]})
            image_index[path] = len(images) - 1
        key = (image_index[path], tile is None)
        if key not in texture_index:
            textures.append({"source": key[0], "sampler": 1 if tile is None else 0})
            texture_index[key] = len(textures) - 1
        info: dict = {"index": texture_index[key]}
        if tile is not None:
            transform_used = True
            info["extensions"] = {"KHR_texture_transform": {"scale": [1.0 / tile[0], 1.0 / tile[1]]}}
        return info

    def add(data: np.ndarray, kind: str, target: int, bounds: bool = False) -> int:
        raw = np.ascontiguousarray(data).tobytes()
        while len(blob) % 4:
            blob.append(0)
        view = {"buffer": 0, "byteOffset": len(blob), "byteLength": len(raw)}
        views.append({**view, "target": target} if target else view)  # animation data: no target
        blob.extend(raw)
        acc = {"bufferView": len(views) - 1, "componentType": UINT if data.dtype == np.uint32 else FLOAT,
               "count": int(data.shape[0]), "type": kind}
        if bounds:
            acc["min"] = [float(v) for v in data.min(axis=0)]
            acc["max"] = [float(v) for v in data.max(axis=0)]
        accessors.append(acc)
        return len(accessors) - 1

    gl_meshes, gl_nodes = [], []
    channels: list[dict] = []
    anim_samplers: list[dict] = []
    roots: list[int] = []
    model_materials: list[dict] = []
    imported: dict[str, dict] = {}  # model key -> its mesh index map and node templates
    used_extensions: set[str] = set()
    credits: list[str] = []

    def import_model(model: Model) -> dict:
        """The model's buffer views, accessors, images, samplers, textures, materials and
        meshes appended once, re-indexed; returns its mesh map and scene roots."""
        d = model.doc
        if len(d.get("buffers", [])) > 1:
            raise ValueError(f"model {model.key}: more than one buffer")
        view_map = []
        for v in d.get("bufferViews", []):
            raw = model.blob[v.get("byteOffset", 0):v.get("byteOffset", 0) + v["byteLength"]]
            new = add_bytes(raw)
            views[new].update({k: v[k] for k in ("byteStride", "target") if k in v})
            view_map.append(new)
        acc_map = []
        for a in d.get("accessors", []):
            a = dict(a)
            if "bufferView" in a:
                a["bufferView"] = view_map[a["bufferView"]]
            if "sparse" in a:
                raise ValueError(f"model {model.key}: sparse accessors are not supported")
            accessors.append(a)
            acc_map.append(len(accessors) - 1)
        image_map = []
        for im in d.get("images", []):
            im = dict(im)
            if "bufferView" in im:
                im["bufferView"] = view_map[im["bufferView"]]
            images.append(im)
            image_map.append(len(images) - 1)
        sampler_map = []
        for sm in d.get("samplers", []):
            samplers.append(dict(sm))
            sampler_map.append(len(samplers) - 1)
        tex_map = []
        for t in d.get("textures", []):
            t = dict(t)
            if "source" in t:
                t["source"] = image_map[t["source"]]
            if "sampler" in t:
                t["sampler"] = sampler_map[t["sampler"]]
            textures.append(t)
            tex_map.append(len(textures) - 1)

        def retexture(value):
            """Texture indices in a material (textureInfo objects, also in extensions)."""
            if isinstance(value, dict):
                return {k: (tex_map[v] if k == "index" and isinstance(v, int) else retexture(v))
                        for k, v in value.items()}
            if isinstance(value, list):
                return [retexture(v) for v in value]
            return value

        mat_map = []
        for m in d.get("materials", []):
            model_materials.append(retexture(m))
            mat_map.append(len(materials) + len(model_materials) - 1)
        mesh_map = []
        for mesh in d.get("meshes", []):
            prims = []
            for p in mesh["primitives"]:
                p = dict(p)
                p["attributes"] = {k: acc_map[v] for k, v in p["attributes"].items()}
                if "indices" in p:
                    p["indices"] = acc_map[p["indices"]]
                if "material" in p:
                    p["material"] = mat_map[p["material"]]
                if "targets" in p:
                    p["targets"] = [{k: acc_map[v] for k, v in t.items()} for t in p["targets"]]
                prims.append(p)
            gl_meshes.append({**mesh, "primitives": prims})
            mesh_map.append(len(gl_meshes) - 1)
        used_extensions.update(d.get("extensionsUsed", []))
        if model.credit:
            credits.append(model.credit)
        return {"meshes": mesh_map, "materials": mat_map, "roots": d["scenes"][d.get("scene", 0)]["nodes"]}

    variants: dict[tuple, list[int]] = {}  # (model key, paint) -> mesh map

    def painted(model: Model, paint: dict[str, RGB]) -> list[int]:
        """The model's mesh map with paint: its materials of those names copied with the new
        base colour, the meshes using them copied onto the copies (accessors shared)."""
        base = imported[model.key]
        key = (model.key, tuple(sorted(paint.items())))
        if not paint:
            return base["meshes"]
        if key not in variants:
            swap = {}
            for i, src_mat in enumerate(model.doc.get("materials", [])):
                colour = paint.get(src_mat.get("name"))
                if colour is None:
                    continue
                k = base["materials"][i]
                src = model_materials[k - len(materials)]
                pbr = dict(src.get("pbrMetallicRoughness", {}))
                alpha = float(pbr.get("baseColorFactor", [1.0] * 4)[3])
                pbr["baseColorFactor"] = [*map(float, linear(colour)), alpha]
                tag = "".join(f"{round(255 * c):02x}" for c in colour)
                model_materials.append({**src, "name": f"{src_mat.get('name')}_{tag}", "pbrMetallicRoughness": pbr})
                swap[k] = len(materials) + len(model_materials) - 1
            mesh_map = []
            for k in base["meshes"]:
                prims = gl_meshes[k]["primitives"]
                if not any(p.get("material") in swap for p in prims):
                    mesh_map.append(k)
                    continue
                gl_meshes.append({**gl_meshes[k], "primitives": [
                    {**p, "material": swap[p["material"]]} if p.get("material") in swap else p for p in prims]})
                mesh_map.append(len(gl_meshes) - 1)
            variants[key] = mesh_map
        return variants[key]

    def instance(model: Model, index: int, meshes: list[int], named: dict[str, int]) -> int:
        """A copy of the model's node index (and its subtree) in gl_nodes, with meshes as the
        mesh map; its new index. named: copied node indices by name."""
        src = model.doc["nodes"][index]
        out = {k: src[k] for k in ("name", "translation", "rotation", "scale", "matrix") if k in src}
        if "mesh" in src:
            out["mesh"] = meshes[src["mesh"]]
        gl_nodes.append(out)
        k = len(gl_nodes) - 1
        if "name" in src:
            named.setdefault(src["name"], k)
        if src.get("children"):
            out["children"] = [instance(model, c, meshes, named) for c in src["children"]]
        return k

    animated: dict[int, dict[str, int]] = {}  # id(Keyframes) -> its samplers by path

    def animate(index: int, m: Keyframes) -> None:
        """Channels moving node index by m (samplers shared by nodes with the same m)."""
        if id(m) not in animated:
            times = add(np.asarray(m.times, np.float32).reshape(-1, 1), "SCALAR", 0, True)
            outputs = [("rotation", np.asarray(m.rotations, np.float32), "VEC4")]
            if m.positions is not None:
                moved = _y_up(np.asarray(m.positions, float) - origin).astype(np.float32)
                outputs.insert(0, ("translation", moved, "VEC3"))
            animated[id(m)] = {}
            for channel, values, kind in outputs:
                anim_samplers.append({"input": times, "output": add(values, kind, 0), "interpolation": "LINEAR"})
                animated[id(m)][channel] = len(anim_samplers) - 1
        for channel, sampler in animated[id(m)].items():
            channels.append({"sampler": sampler, "target": {"node": index, "path": channel}})

    for node in nodes:
        own_frame = node.motion is not None or node.instances is not None
        local = np.zeros(3) if own_frame else origin  # moving and instanced nodes: own frame
        prims = []
        for p in node.primitives:
            if len(p.indices) < 3:
                continue
            if p.material not in mat_index:
                raise ValueError(f"primitive of {node.name!r} names unknown material {p.material!r}")
            attrs = {
                "POSITION": add(_y_up(p.positions - local).astype(np.float32), "VEC3", ARRAY_BUFFER, True),
                "NORMAL": add(_y_up(p.normals).astype(np.float32), "VEC3", ARRAY_BUFFER),
            }
            if p.uvs is not None:
                attrs["TEXCOORD_0"] = add(np.asarray(p.uvs, np.float32), "VEC2", ARRAY_BUFFER)
            if p.colors is not None:
                attrs["COLOR_0"] = add(linear(p.colors).astype(np.float32), "VEC3", ARRAY_BUFFER)
            prims.append({"attributes": attrs, "indices": add(np.asarray(p.indices, np.uint32), "SCALAR",
                                                              ELEMENT_ARRAY_BUFFER),
                          "material": mat_index[p.material], "mode": 4})
        if not prims and node.model is None:
            continue
        gl_node: dict = {"name": node.name}
        if prims:
            gl_meshes.append({"name": node.name, "primitives": prims})
            gl_node["mesh"] = len(gl_meshes) - 1
        index = len(gl_nodes)
        gl_nodes.append(gl_node)
        roots.append(index)
        named: dict[str, int] = {}
        if node.model is not None:
            if node.model.key not in imported:
                imported[node.model.key] = import_model(node.model)
            meshes = painted(node.model, node.paint)
            gl_node["children"] = [instance(node.model, r, meshes, named)
                                   for r in imported[node.model.key]["roots"]]
        if node.instances is not None and prims:
            inst = node.instances
            half = np.asarray(inst.yaws, float) / 2
            zeros = np.zeros_like(half)
            scale = np.repeat(np.asarray(inst.scales, float)[:, None], 3, axis=1)
            gl_node["extensions"] = {"EXT_mesh_gpu_instancing": {"attributes": {
                "TRANSLATION": add(_y_up(np.asarray(inst.positions, float) - origin).astype(np.float32), "VEC3", 0),
                "ROTATION": add(np.column_stack([zeros, np.sin(half), zeros, np.cos(half)]).astype(np.float32),
                                "VEC4", 0),  # yaw about glTF's y (up)
                "SCALE": add(scale.astype(np.float32), "VEC3", 0)}}}
            used_extensions.add("EXT_mesh_gpu_instancing")
        if node.motion is not None:
            m = node.motion
            if m.positions is not None:
                gl_node["translation"] = [float(v) for v in _y_up(np.asarray(m.positions[:1], float) - origin)[0]]
            gl_node["rotation"] = [float(v) for v in m.rotations[0]]
            animate(index, m)
        for part, m in sorted(node.parts.items()):
            if part not in named:
                raise ValueError(f"node {node.name!r}: its model has no part {part!r}")
            gl_nodes[named[part]]["rotation"] = [float(v) for v in m.rotations[0]]
            animate(named[part], m)

    gl_materials = []
    for m in materials:
        pbr: dict = {"baseColorFactor": [*map(float, linear(m.color)), 1.0],
                     "metallicFactor": float(m.metallic), "roughnessFactor": float(m.roughness)}
        mat: dict = {"name": m.name, "pbrMetallicRoughness": pbr}
        if m.texture:
            pbr["baseColorTexture"] = texture(m.texture, m.tile)
        if m.roughness_map:
            pbr["metallicRoughnessTexture"] = texture(m.roughness_map, m.tile)
        if m.normal_map:
            mat["normalTexture"] = texture(m.normal_map, m.tile)
        if m.alpha_mask:
            mat["alphaMode"], mat["alphaCutoff"] = "MASK", 0.5
        gl_materials.append(mat)

    doc: dict = {
        "asset": {"version": "2.0", "generator": "kadmos"},
        "scene": 0,
        "scenes": [{"name": "kadmos", "nodes": roots,
                    "extras": {"kadmos_origin": [float(v) for v in origin],
                               **({"kadmos_credits": credits} if credits else {})}}],
        "nodes": gl_nodes, "meshes": gl_meshes, "materials": gl_materials + model_materials,
        "accessors": accessors, "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}],
    }
    if images:
        doc["images"], doc["textures"], doc["samplers"] = images, textures, samplers
    if channels:
        doc["animations"] = [{"name": "traffic", "channels": channels, "samplers": anim_samplers}]
    if credits:
        doc["asset"]["copyright"] = "Vehicle models: " + " | ".join(credits)
    if transform_used:
        used_extensions.add("KHR_texture_transform")
    if used_extensions:
        doc["extensionsUsed"] = sorted(used_extensions)
    while len(blob) % 4:
        blob.append(0)
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    out = struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(js) + 8 + len(blob))
    out += struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(blob), b"BIN\0") + bytes(blob)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out)
    log.info("wrote %s (%d nodes, %d primitives, %.1f MB)", path, len(gl_nodes),
             sum(len(m["primitives"]) for m in gl_meshes), len(out) / 1e6)
    return origin


def read_glb(path: Union[str, Path]) -> tuple[dict, bytes]:
    """(JSON document, binary chunk) of a .glb: for tests and checks."""
    data = Path(path).read_bytes()
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2 or length != len(data):
        raise ValueError(f"{path}: not a glTF 2.0 binary")
    n, kind = struct.unpack_from("<I4s", data, 12)
    if kind != b"JSON":
        raise ValueError(f"{path}: first chunk is not JSON")
    doc = json.loads(data[20:20 + n])
    rest = 20 + n
    blob = b""
    if rest < len(data):
        m, kind = struct.unpack_from("<I4s", data, rest)
        blob = data[rest + 8:rest + 8 + m]
    return doc, blob


def accessor_array(doc: dict, blob: bytes, index: int) -> np.ndarray:
    """An accessor's data as a numpy array (n, k)."""
    acc = doc["accessors"][index]
    view = doc["bufferViews"][acc["bufferView"]]
    width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[acc["type"]]
    dtype = np.uint32 if acc["componentType"] == UINT else np.float32
    arr = np.frombuffer(blob, dtype, acc["count"] * width, view["byteOffset"] + acc.get("byteOffset", 0))
    return arr.reshape(acc["count"], width)
