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
    quaternion (x, y, z, w) in glTF's y-up axes. Linear interpolation between keys."""

    times: np.ndarray  # (k,), increasing
    positions: np.ndarray  # (k, 3)
    rotations: np.ndarray  # (k, 4)


@dataclass
class Node:
    """Primitives in world coordinates; with motion, in the node's own frame (z-up, x
    forward) instead, placed by the keyframes."""

    name: str
    primitives: list[Primitive] = field(default_factory=list)
    motion: Optional[Keyframes] = None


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
    """Centre of the bounding box of every position (of nodes without motion), rounded to
    whole metres."""
    pts = [p.positions for n in nodes if n.motion is None for p in n.primitives if len(p.positions)]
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
    for node in nodes:
        local = np.zeros(3) if node.motion is not None else origin  # moving nodes: own frame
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
        if not prims:
            continue
        gl_meshes.append({"name": node.name, "primitives": prims})
        gl_node: dict = {"name": node.name, "mesh": len(gl_meshes) - 1}
        if node.motion is not None:
            m = node.motion
            moved = _y_up(np.asarray(m.positions, float) - origin).astype(np.float32)
            turned = np.asarray(m.rotations, np.float32)
            gl_node["translation"] = [float(v) for v in moved[0]]
            gl_node["rotation"] = [float(v) for v in turned[0]]
            times = add(np.asarray(m.times, np.float32).reshape(-1, 1), "SCALAR", 0, True)
            for channel, values, kind in (("translation", moved, "VEC3"), ("rotation", turned, "VEC4")):
                anim_samplers.append({"input": times, "output": add(values, kind, 0), "interpolation": "LINEAR"})
                channels.append({"sampler": len(anim_samplers) - 1,
                                 "target": {"node": len(gl_nodes), "path": channel}})
        gl_nodes.append(gl_node)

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
        "scenes": [{"name": "kadmos", "nodes": list(range(len(gl_nodes))),
                    "extras": {"kadmos_origin": [float(v) for v in origin]}}],
        "nodes": gl_nodes, "meshes": gl_meshes, "materials": gl_materials,
        "accessors": accessors, "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}],
    }
    if images:
        doc["images"], doc["textures"], doc["samplers"] = images, textures, samplers
    if channels:
        doc["animations"] = [{"name": "traffic", "channels": channels, "samplers": anim_samplers}]
    if transform_used:
        doc["extensionsUsed"] = ["KHR_texture_transform"]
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
