"""openx-assets vehicles in the .glb: the model library, the glTF merge, the traffic's
choice of models, and scripts/fetch_vehicles.py (without the network)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import struct
import zipfile
from pathlib import Path

import numpy as np
import pytest
from lxml import etree

from kadmos.opendrive.builder import OpenDriveBuilder
from kadmos.opendrive.hdmap import HdMapParams
from kadmos.scene.gltf import Keyframes, Material, Model, Node, accessor_array, read_glb, write_glb
from kadmos.scene.traffic import TrafficParams, quaternions, traffic_nodes
from kadmos.scene.vehicles import load_vehicles, pick
from tests.grids import small_grid

SPEC = importlib.util.spec_from_file_location("fetch_vehicles", Path(__file__).resolve().parents[1]
                                              / "scripts" / "fetch_vehicles.py")
fetch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch)  # type: ignore[union-attr]


def model_glb() -> bytes:
    """A minimal vehicle .glb: root Grp_Root -> Body (one triangle), a material with an
    extension, one buffer."""
    pos = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], np.float32).tobytes()
    idx = np.array([0, 1, 2], np.uint32).tobytes()
    doc = {
        "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "Grp_Root", "children": [1]}, {"name": "Body", "mesh": 0, "translation": [0, 0.5, 0]}],
        "meshes": [{"name": "Body", "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
        "materials": [{"name": "Paint", "extensions": {"KHR_materials_specular": {"specularFactor": 0.5}}}],
        "extensionsUsed": ["KHR_materials_specular"],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                       "min": [0, 0, 0], "max": [1, 1, 0]},
                      {"bufferView": 1, "componentType": 5125, "count": 3, "type": "SCALAR"}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(pos)},
                        {"buffer": 0, "byteOffset": len(pos), "byteLength": len(idx)}],
        "buffers": [{"byteLength": len(pos) + len(idx)}],
    }
    js = json.dumps(doc).encode()
    js += b" " * (-len(js) % 4)
    blob = pos + idx
    return (struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(js) + 8 + len(blob))
            + struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(blob), b"BIN\0") + blob)


def library(tmp_path: Path, names=(("sedan", "car"), ("lorry", "truck"))) -> Path:
    models = {}
    for name, category in names:
        (tmp_path / "vehicles" / name).mkdir(parents=True)
        (tmp_path / "vehicles" / name / f"{name}.glb").write_bytes(model_glb())
        models[name] = {"file": f"vehicles/{name}/{name}.glb", "name": name.title(), "category": category,
                        "length": 4.5, "license": "MPL-2.0 AND CC-BY-4.0", "copyrights": [f"(c) {name} author"]}
    (tmp_path / "manifest.json").write_text(json.dumps({"models": models}))
    return tmp_path


def test_library_reads_the_manifest(tmp_path, monkeypatch):
    monkeypatch.delenv("KADMOS_VEHICLES")
    lib = load_vehicles(library(tmp_path))
    assert set(lib.models) == {"sedan", "lorry"} and [m.name for m in lib.of(("car",))] == ["sedan"]
    assert lib.models["sedan"].credit == "Sedan (openx-assets, MPL-2.0 AND CC-BY-4.0): (c) sedan author"
    assert load_vehicles(tmp_path / "missing").empty
    monkeypatch.setenv("KADMOS_VEHICLES", "off")
    assert load_vehicles(tmp_path).empty
    rng = np.random.default_rng(0)
    assert pick(lib, ("bus",), 2, rng) == [None, None]


def test_models_are_merged_once_and_hung_under_moving_nodes(tmp_path):
    model = Model("sedan", *read_glb_bytes(model_glb()), credit="Sedan: (c) someone")
    motion = Keyframes(np.array([0.0, 1.0]), np.array([[0.0, 0, 0], [5, 0, 0]]), quaternions(np.zeros(2), np.zeros(2)))
    tri = Node("ground", [], None)
    path = tmp_path / "m.glb"
    write_glb(path, [tri, Node("car_000_sedan", [], motion, model), Node("car_001_sedan", [], motion, model)],
              [Material("unused")], origin=np.zeros(3))
    doc, blob = read_glb(path)
    assert len(doc["meshes"]) == 1  # imported once, shared by both cars
    names = [n["name"] for n in doc["nodes"]]
    assert names.count("Body") == 2 and names.count("Grp_Root") == 2
    roots = doc["scenes"][0]["nodes"]
    assert [doc["nodes"][r]["name"] for r in roots] == ["car_000_sedan", "car_001_sedan"]
    car = doc["nodes"][roots[0]]
    grp = doc["nodes"][car["children"][0]]
    body = doc["nodes"][grp["children"][0]]
    assert body["mesh"] == 0 and body["translation"] == [0, 0.5, 0]
    prim = doc["meshes"][0]["primitives"][0]
    np.testing.assert_array_equal(accessor_array(doc, blob, prim["attributes"]["POSITION"])[1], [1, 0, 0])
    assert doc["materials"][prim["material"]]["name"] == "Paint"  # after the scene's own materials
    assert doc["extensionsUsed"] == ["KHR_materials_specular"]
    assert doc["asset"]["copyright"] == "Vehicle models: Sedan: (c) someone"
    assert doc["scenes"][0]["extras"]["kadmos_credits"] == ["Sedan: (c) someone"]
    assert {c["target"]["node"] for c in doc["animations"][0]["channels"]} == set(roots)


def read_glb_bytes(data: bytes) -> tuple[dict, bytes]:
    n, = struct.unpack_from("<I", data, 12)
    doc = json.loads(data[20:20 + n])
    m, = struct.unpack_from("<I", data, 20 + n)
    return doc, data[28 + n:28 + n + m]


def test_traffic_drives_models_of_the_chosen_categories(tmp_path, monkeypatch):
    path = tmp_path / "net.xodr"
    b = OpenDriveBuilder(hd=HdMapParams(enabled=True))
    b.build(small_grid(3, 3))
    b.write(path)
    root = etree.parse(str(path)).getroot()
    params = TrafficParams(cars=3, duration=10.0, spacing=10.0, seed=2, vehicles=str(library(tmp_path / "lib")))
    plain, _ = traffic_nodes(root, params)  # KADMOS_VEHICLES=off: low-poly cars
    assert all(n.model is None and n.primitives for n in plain)
    monkeypatch.delenv("KADMOS_VEHICLES")
    cars, materials = traffic_nodes(root, params)
    assert [n.name for n in cars] == ["car_000_sedan", "car_001_sedan", "car_002_sedan"]  # no trucks
    assert all(n.model is cars[0].model and not n.primitives for n in cars) and materials == []
    for a, b in zip(plain, cars):  # the same routes with or without models
        np.testing.assert_array_equal(a.motion.positions, b.motion.positions)


def _release(extra: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("vehicles/sedan/sedan.glb", model_glb())
        z.writestr("vehicles/sedan/sedan.xoma", json.dumps({"metadata": {
            "name": "Sedan", "license": "MPL-2.0 AND CC-BY-4.0", "copyrights": ["(c) a"],
            "boundingBox": {"x": [-2.25, 2.25]}, "vehicleClassData": {"vehicleCategory": "car"}}}))
        z.writestr("LICENSES/CC-BY-4.0.txt", "cc")
        z.writestr("other/ignored.txt", "x")
        for k, v in extra.items():
            z.writestr(k, v)
    return buf.getvalue()


def test_fetch_vehicles_checks_unpacks_and_writes_the_manifest(tmp_path):
    data = _release({"../escape.txt": b"no"})
    digest = hashlib.sha256(data).hexdigest()
    with pytest.raises(ValueError, match="sha256"):
        fetch.fetch(tmp_path / "a", get=lambda url: data, sha256="0" * 64)
    out = fetch.fetch(tmp_path / "v", get=lambda url: data, sha256=digest)
    assert out["models"]["sedan"] == {"file": "vehicles/sedan/sedan.glb", "name": "Sedan", "category": "car",
                                      "length": 4.5, "license": "MPL-2.0 AND CC-BY-4.0", "copyrights": ["(c) a"]}
    assert (tmp_path / "v" / "LICENSES" / "CC-BY-4.0.txt").is_file()
    assert not (tmp_path / "v" / "other").exists() and not (tmp_path / "escape.txt").exists()
    assert fetch.fetch(tmp_path / "v", get=lambda url: b"unused") == out  # kept
