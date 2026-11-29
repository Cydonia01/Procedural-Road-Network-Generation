"""The vehicle models the .glb traffic uses: openx-assets, as scripts/fetch_vehicles.py
downloaded them.

``<dir>/manifest.json`` lists each model's .glb, display name, category (car,
van, truck), length and credits. A model is a glTF scene in the traffic's car
frame (x forward, origin on the ground under its middle, metres; glTF y-up),
so the writer (kadmos.scene.gltf) hangs it under a moving car node as it is.
Without the folder or its manifest the traffic keeps its low-poly cars.

The models are MPL-2.0 AND CC-BY-4.0: whoever shows or redistributes them
credits the original authors. Each model's credit travels into the .glb.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from kadmos.scene.gltf import Model, read_glb

log = logging.getLogger(__name__)

VEHICLES_ENV = "KADMOS_VEHICLES"  # overrides traffic.vehicles: a folder, or "off" for low-poly cars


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
