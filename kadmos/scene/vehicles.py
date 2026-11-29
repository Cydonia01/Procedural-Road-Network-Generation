"""The vehicle models the .glb traffic uses: openx-assets, as scripts/fetch_vehicles.py
downloaded them.

``<dir>/manifest.json`` lists each model's .glb, display name, category (car,
van, truck), length and credits. A model is a glTF scene in the traffic's car
frame (x forward, origin on the ground under its middle, metres; glTF y-up),
so the writer (kadmos.scene.gltf) hangs it under a moving car node as it is.
Without the folder or its manifest the traffic keeps its low-poly cars.

The models follow openx-assets' conventions, which the traffic relies on: the
paint is the material ``Body``, and each wheel turns in a node
``Grp_Wheel_[Steering_]Rotating_<axle>_<side>`` centred on its hub (wheels()).

The models are MPL-2.0 AND CC-BY-4.0: whoever shows or redistributes them
credits the original authors. Each model's credit travels into the .glb.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

import numpy as np

from kadmos.scene.gltf import Model, read_glb

log = logging.getLogger(__name__)

VEHICLES_ENV = "KADMOS_VEHICLES"  # overrides traffic.vehicles: a folder, or "off" for low-poly cars
BODY = "Body"  # the models' paint material
WHEEL = re.compile(r"Grp_Wheel_(Steering_)?Rotating_\d+_\d+$")  # a wheel's turning node
MIN_RADIUS = 0.1  # [m] wheel hubs lower than this are not wheels


@dataclass(frozen=True)
class Wheel:
    """A model's wheel: its turning node, radius (hub height over the ground [m]), the axis
    it turns about to roll forwards (unit, in the node's parent frame, glTF axes) and the
    node's own rotation (x, y, z, w)."""

    node: str
    radius: float
    axis: tuple[float, float, float]
    rest: tuple[float, float, float, float]


@dataclass(frozen=True)
class VehicleModel:
    name: str  # folder name, e.g. audi_q7_2015
    path: Path
    title: str  # display name, e.g. Audi Q7
    category: str  # car, van, truck
    length: float  # [m]
    credit: str  # licence and copyrights, one line

    def load(self) -> Model:
        doc, blob = read_glb(self.path)
        return Model(self.name, doc, blob, self.credit)


@dataclass(frozen=True)
class VehicleLibrary:
    models: dict[str, VehicleModel] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.models

    def of(self, categories: tuple[str, ...]) -> list[VehicleModel]:
        """The models of these categories, by name."""
        return [m for _, m in sorted(self.models.items()) if m.category in categories]


def credit_line(title: str, entry: dict) -> str:
    """'<title> (openx-assets, <licence>): <copyright>; <copyright>'."""
    return f"{title} (openx-assets, {entry.get('license', '')}): " + "; ".join(entry.get("copyrights", []))


def load_vehicles(folder: Union[str, Path, None]) -> VehicleLibrary:
    """The library in folder (its manifest.json), or in $KADMOS_VEHICLES if set ("off":
    none); empty without one. Models whose .glb is missing are left out."""
    folder = os.environ.get(VEHICLES_ENV, folder)
    if not folder or folder == "off":
        return VehicleLibrary()
    root = Path(folder)
    path = root / "manifest.json"
    if not path.is_file():
        log.info("no vehicle models at %s (run scripts/fetch_vehicles.py): low-poly cars", root)
        return VehicleLibrary()
    models = {}
    for name, e in json.loads(path.read_text()).get("models", {}).items():
        file = root / e["file"]
        if not file.is_file():
            log.warning("vehicle %s: %s missing, left out", name, file)
            continue
        title = e.get("name", name)
        models[name] = VehicleModel(name, file, title, e.get("category", "car"), float(e.get("length", 0.0)),
                                    credit_line(title, e))
    log.info("vehicle models %s: %d", root, len(models))
    return VehicleLibrary(models)


def pick(library: VehicleLibrary, categories: tuple[str, ...], count: int, rng) -> list[Optional[VehicleModel]]:
    """A model per car (seeded), None for all if the library has none of these categories."""
    choices = library.of(categories)
    if not choices:
        return [None] * count
    return [choices[int(rng.integers(len(choices)))] for _ in range(count)]


def _matrix(node: dict) -> np.ndarray:
    """A glTF node's local 4x4 transform."""
    if "matrix" in node:
        return np.asarray(node["matrix"], float).reshape(4, 4).T  # column-major
    x, y, z, w = node.get("rotation", (0.0, 0.0, 0.0, 1.0))
    r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m = np.eye(4)
    m[:3, :3] = r * np.asarray(node.get("scale", (1.0, 1.0, 1.0)), float)
    m[:3, 3] = node.get("translation", (0.0, 0.0, 0.0))
    return m


def wheels(model: Model) -> list[Wheel]:
    """The model's wheels (nodes named like WHEEL with their hub at least MIN_RADIUS up, and a
    rotation, not a matrix, which glTF cannot animate). A car
    (x forward, glTF y up, z to its right) rolls forwards turning about its left, -z."""
    d = model.doc
    out = []

    def walk(index: int, parent: np.ndarray) -> None:
        node = d["nodes"][index]
        world = parent @ _matrix(node)
        if WHEEL.match(node.get("name", "")) and "matrix" not in node and world[1, 3] >= MIN_RADIUS:
            r = parent[:3, :3] / np.linalg.norm(parent[:3, :3], axis=0)
            axis = r.T @ np.array([0.0, 0.0, -1.0])
            out.append(Wheel(node["name"], float(world[1, 3]), tuple(map(float, axis / np.linalg.norm(axis))),
                             tuple(map(float, node.get("rotation", (0.0, 0.0, 0.0, 1.0))))))
        for c in node.get("children", []):
            walk(c, world)

    for root in d["scenes"][d.get("scene", 0)]["nodes"]:
        walk(root, np.eye(4))
    return out
