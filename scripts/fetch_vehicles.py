"""Download the vehicle models the .glb traffic uses: run once per checkout.

    python scripts/fetch_vehicles.py [--dest assets/vehicles] [--force]

The models are openx-assets (https://github.com/vevalabs/openx-assets): 3D
vehicles for ASAM OpenX simulation, glTF binaries in the vehicle frame the
traffic uses (x forward, origin on the ground under the middle, metres).
The release is pinned by tag and sha256, so every checkout gets the same
models. Python standard library only.

Writes ``<dest>/vehicles/<name>/<name>.glb`` (and its ``.xoma``), the
release's ``LICENSES/``, ``REUSE.toml`` and ``README.md``, and
``<dest>/manifest.json`` (per model: file, display name, category, length
[m], licence and copyrights from its ``.xoma``), which the export reads
(traffic.vehicles).

Licence: MPL-2.0 AND CC-BY-4.0. Most models derive from works under CC BY
4.0, so whoever shows or redistributes them must credit the original authors;
the .glb carries the credits of the models it uses (asset.copyright).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

log = logging.getLogger("fetch_vehicles")

USER_AGENT = "kadmos-fetch-vehicles/1.0 (procedural road networks; model download)"
TAG = "20261015"
URL = f"https://github.com/vevalabs/openx-assets/releases/download/{TAG}/openx-assets-glb.zip"
SHA256 = "a89e822fe6be4058150090a2624052c0bc8a4612743784f371f8c25cb9d82cbb"
KEEP = ("vehicles/", "LICENSES/", "REUSE.toml", "README.md")  # what is unpacked

Fetch = Callable[[str], bytes]


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.read()


def safe_members(z: zipfile.ZipFile) -> list[str]:
    """The zip's files to unpack: under KEEP, relative, without '..' (no path escapes)."""
    out = []
    for name in z.namelist():
        p = PurePosixPath(name)
        if name.endswith("/") or p.is_absolute() or ".." in p.parts:
            continue
        if any(name == k or name.startswith(k) for k in KEEP):
            out.append(name)
    return out


def model_entry(name: str, xoma: dict) -> dict:
    """A manifest entry from a model's .xoma metadata."""
    meta = xoma.get("metadata", {})
    box = meta.get("boundingBox", {})
    x = box.get("x", [0.0, 0.0])
    return {
        "file": f"vehicles/{name}/{name}.glb",
        "name": meta.get("name", name),
        "category": meta.get("vehicleClassData", {}).get("vehicleCategory", "car"),
        "length": round(float(x[1]) - float(x[0]), 3),
        "license": meta.get("license", "MPL-2.0 AND CC-BY-4.0"),
        "copyrights": list(meta.get("copyrights", [])),
    }


def fetch(dest: Path, force: bool = False, get: Fetch = http_get, sha256: str = SHA256) -> dict:
    """Download, check and unpack the models into dest and write the manifest; returns it."""
    manifest_path = dest / "manifest.json"
    if manifest_path.is_file() and not force:
        log.info("%s: kept (use --force to download again)", dest)
        return json.loads(manifest_path.read_text())
    log.info("downloading %s", URL)
    data = get(URL)
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise ValueError(f"{URL}: sha256 {digest} is not the pinned {sha256}")
    models = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for member in safe_members(z):
            target = dest / member
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(member))
        for member in safe_members(z):
            p = PurePosixPath(member)
            if p.suffix == ".xoma" and len(p.parts) == 3:
                models[p.stem] = model_entry(p.stem, json.loads(z.read(member)))
    models = {k: v for k, v in sorted(models.items()) if (dest / v["file"]).is_file()}
    out = {"source": f"https://github.com/vevalabs/openx-assets/releases/tag/{TAG}", "release": TAG,
           "license_files": "LICENSES/, REUSE.toml", "models": models}
    manifest_path.write_text(json.dumps(out, indent=2, ensure_ascii=False))
    log.info("wrote %s: %d models", manifest_path, len(models))
    return out


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Download the openx-assets vehicle models for the .glb traffic")
    p.add_argument("--dest", default="assets/vehicles", help="target folder (default %(default)s)")
    p.add_argument("--force", action="store_true", help="download again even if there")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        fetch(Path(args.dest), args.force)
    except (OSError, ValueError, zipfile.BadZipFile) as err:
        log.error("%s", err)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
