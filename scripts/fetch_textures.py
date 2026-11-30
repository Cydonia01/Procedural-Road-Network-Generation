"""Download the textures the Blender export (.glb) embeds: run once per checkout.

    python scripts/fetch_textures.py [--dest assets/textures] [--resolution 2K] [--force]

Three free sources, nothing else needed (Python standard library only):

- **ambientCG** (ambientcg.com, CC0): surface textures for the scene's
  materials (asphalt, worn asphalt, concrete, paving stones, grass, ground,
  forest floor, five facades, roof gravel, two roof tiles); per texture its colour, OpenGL
  normal and roughness maps from the ``<ID>_<res>-JPG.zip`` download, and its
  real size [m] for tiling.
- **Poly Haven** (polyhaven.com, CC0): the sky, an HDR panorama of a partly
  cloudy midday sky without ground ("pure sky"), which
  scripts/blender_scene.py lights the scene with (glTF has no place for it).
- **Wikimedia Commons** (German traffic signs, public domain as official
  works, § 5 UrhG): one PNG (rendered from the SVG) per sign the OpenDRIVE
  builder writes, named after the sign's material in the .glb
  (sign_DE_<type>[_<subtype>][_<value>]).

Writes ``<dest>/<texture>/{color,normal,roughness}.jpg``,
``<dest>/signs/<material>.png``, ``<dest>/sky/sky.hdr`` and ``<dest>/manifest.json`` (which material
uses which files, tile sizes, sources and licences), which the export reads
(gltf.textures). The choice of assets is fixed here, so every checkout gets
the same textures. Files already there are kept unless --force.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("fetch_textures")

USER_AGENT = "kadmos-fetch-textures/1.0 (procedural road networks; texture download)"
AMBIENTCG = "https://ambientcg.com/get?file={asset}_{res}-JPG.zip"
COMMONS = "https://commons.wikimedia.org/wiki/Special:FilePath/{file}?width={width}"
CC0 = "CC0 1.0 (ambientCG)"
POLYHAVEN_HDRI = "https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/{res}/{asset}_{res}.hdr"
SKY = "kloofendal_48d_partly_cloudy_puresky"  # Poly Haven HDRI (Greg Zaal; sky edits Jarod Guest)
SKY_FILE = "sky/sky.hdr"
PD_SIGN = "public domain: German official work (§ 5 UrhG), Wikimedia Commons"

# texture name -> (ambientCG asset id, tile size [m] along u, v)
TEXTURES: dict[str, tuple[str, tuple[float, float]]] = {
    "asphalt": ("Asphalt033", (2.5, 2.5)),
    "asphalt_worn": ("Asphalt026C", (4.0, 4.0)),  # size not published: estimated from its cracks
    "concrete": ("Concrete049", (1.1, 1.1)),
    "paving": ("PavingStones099", (2.0, 2.0)),
    "grass": ("Grass004", (1.4, 1.4)),
    "ground": ("Ground037", (2.1, 2.1)),
    "forest": ("Ground106", (2.5, 2.5)),
    "facade": ("Facade018A", (13.0, 13.0)),
    "facade_brick": ("Facade020A", (13.0, 13.0)),
    "facade_grey": ("Facade019A", (13.0, 13.0)),
    "facade_glass": ("Facade006", (28.0, 28.0)),  # size not published: 8 floors of 3.5 m
    "facade_curtain": ("Facade001", (30.0, 30.0)),  # size not published: 10 panel rows of 3 m
    "gravel": ("Gravel023", (1.5, 1.5)),
    "tiles_red": ("RoofingTiles012A", (2.9, 2.9)),
    "tiles_dark": ("RoofingTiles013A", (2.9, 2.9)),
}
# .glb material -> texture name
MATERIALS: dict[str, str] = {
    "lane_driving": "asphalt", "lane_shoulder": "asphalt", "lane_other": "asphalt",  # asphalt_worn: off, kept
    "lane_border": "concrete", "lane_sidewalk": "paving", "lane_median": "grass",
    "concrete": "concrete", "ground_land": "ground", "ground_vegetation": "grass", "ground_forest": "forest",
    "building_wall_office": "facade", "building_wall_brick": "facade_brick", "building_wall_grey": "facade_grey",
    "building_wall_glass": "facade_glass", "building_wall_curtain": "facade_curtain", "building_roof": "gravel",
    "building_roof_red": "tiles_red", "building_roof_dark": "tiles_dark",
}
# ambientCG map name in the zip -> our file name
MAPS = {"Color": "color.jpg", "NormalGL": "normal.jpg", "Roughness": "roughness.jpg"}

_SPEED = "Zeichen 274-{v} - Zulässige Höchstgeschwindigkeit, StVO 2017.svg"
# sign material -> Wikimedia Commons file
SIGNS: dict[str, str] = {
    "sign_DE_206": "Zeichen 206 - Halt! Vorfahrt gewähren! StVO 2017.svg",
    "sign_DE_205": "Zeichen 205 - Vorfahrt gewähren! StVO 1970.svg",
    "sign_DE_301": "Zeichen 301 - Vorfahrt, StVO 1970.svg",
    "sign_DE_306": "Zeichen 306 - Vorfahrtstraße, StVO 1970.svg",
    "sign_DE_307": "Zeichen 307 - Ende der Vorfahrtstraße, StVO 1981.svg",
    "sign_DE_103_10": "Zeichen 103-10 - Kurve (links), StVO 1992.svg",
    "sign_DE_103_20": "Zeichen 103-20 - Kurve (rechts), StVO 1992.svg",
    "sign_DE_105_10": "Zeichen 105-10 - Doppelkurve (zunächst links), StVO 1992.svg",
    "sign_DE_105_20": "Zeichen 105-20 - Doppelkurve (zunächst rechts), StVO 1992.svg",
    "sign_DE_209_10": "Zeichen 209-10 - Vorgeschriebene Fahrtrichtung, links, StVO 2017.svg",
    "sign_DE_209_20": "Zeichen 209 - Vorgeschriebene Fahrtrichtung, rechts, StVO 2017.svg",
    "sign_DE_209_30": "Zeichen 209-30 - Vorgeschriebene Fahrtrichtung, Geradeaus, StVO 2017.svg",
    "sign_DE_214": "Zeichen 214 - Vorgeschriebene Fahrtrichtung, Geradeaus oder rechts, StVO 2017.svg",
    "sign_DE_214_10": "Zeichen 214-10 - Vorgeschriebene Fahrtrichtung, Geradeaus oder links, StVO 2017.svg",
    "sign_DE_214_30": "Zeichen 214-30 - Vorgeschriebene Fahrtrichtung, Rechts oder links, StVO 2017.svg",
    "sign_DE_215": "Zeichen 215 - Kreisverkehr, StVO 2000.svg",
    "sign_DE_350_10": "Zeichen 350-10 - Fußgängerüberweg (rechts), StVO 1992.svg",
    "sign_DE_350_20": "Zeichen 350-20 - Fußgängerüberweg (Linksaufstellung) einseitig, StVO 1992.svg",
    **{f"sign_DE_274_{v}": _SPEED.format(v=v) for v in range(10, 140, 10)},
}

Fetch = Callable[[str], bytes]


def http_get(url: str, tries: int = 4, pause: float = 2.0) -> bytes:
    """The body of url, retried with growing pauses (Commons rate-limits quick requests)."""
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except OSError as err:
            if attempt == tries - 1:
                raise
            log.warning("%s: %s; retrying", url, err)
            time.sleep(pause * (attempt + 1))
    raise RuntimeError("unreachable")


def ambientcg_url(asset: str, resolution: str) -> str:
    return AMBIENTCG.format(asset=asset, res=resolution)


def commons_url(file: str, width: int) -> str:
    return COMMONS.format(file=urllib.parse.quote(file.replace(" ", "_")), width=width)


def extract_maps(data: bytes, asset: str, resolution: str) -> dict[str, bytes]:
    """Our file name -> bytes of the maps in an ambientCG zip (KeyError if one is missing)."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        out = {}
        for key, ours in MAPS.items():
            name = f"{asset}_{resolution}-JPG_{key}.jpg"
            if name not in names:
                raise KeyError(f"{name} not in the {asset} download ({sorted(names)})")
            out[ours] = z.read(name)
        return out


def sky_url(resolution: str) -> str:
    return POLYHAVEN_HDRI.format(asset=SKY, res=resolution.lower())


def manifest(resolution: str, signs: dict[str, str], sky: bool = True) -> dict:
    """The manifest the export reads: textures (files, tile size, source, licence), which
    material uses which texture, the sign images that were downloaded, and the sky."""
    out = {
        "resolution": resolution,
        "textures": {
            name: {"files": {k.split(".")[0]: f"{name}/{k}" for k in MAPS.values()}, "tile": list(tile),
                   "source": f"https://ambientcg.com/view?id={asset}", "license": CC0}
            for name, (asset, tile) in TEXTURES.items()
        },
        "materials": dict(MATERIALS),
        "signs": {name: {"file": f"signs/{name}.png", "source": f"https://commons.wikimedia.org/wiki/File:"
                                                               f"{urllib.parse.quote(f.replace(' ', '_'))}",
                         "license": PD_SIGN} for name, f in sorted(signs.items())},
    }
    if sky:
        out["sky"] = {"file": SKY_FILE, "source": f"https://polyhaven.com/a/{SKY}",
                      "license": "CC0 1.0 (Poly Haven)", "authors": "Greg Zaal, Jarod Guest"}
    return out


def fetch(dest: Path, resolution: str = "2K", force: bool = False, sign_width: int = 512,
          get: Fetch = http_get, pause: float = 1.0) -> dict:
    """Download everything into dest and write the manifest; returns it. A sign that fails
    is left out (logged); a texture that fails stops the run."""
    dest.mkdir(parents=True, exist_ok=True)
    for name, (asset, _) in TEXTURES.items():
        folder = dest / name
        if not force and all((folder / f).is_file() for f in MAPS.values()):
            log.info("%s: kept (%s)", name, asset)
            continue
        log.info("%s: downloading %s", name, asset)
        folder.mkdir(exist_ok=True)
        for file, data in extract_maps(get(ambientcg_url(asset, resolution)), asset, resolution).items():
            (folder / file).write_bytes(data)
    sky = dest / SKY_FILE
    if force or not sky.is_file():
        log.info("sky: downloading %s", SKY)
        try:
            data = get(sky_url(resolution))
            sky.parent.mkdir(exist_ok=True)
            sky.write_bytes(data)
        except OSError as err:
            log.error("sky: %s (left out: Blender's own sky)", err)
    got: dict[str, str] = {}
    (dest / "signs").mkdir(exist_ok=True)
    for name, file in SIGNS.items():
        path = dest / "signs" / f"{name}.png"
        if force or not path.is_file():
            try:
                data = get(commons_url(file, sign_width))
            except OSError as err:
                log.error("%s: %s (left out)", name, err)
                continue
            if not data.startswith(b"\x89PNG"):
                log.error("%s: not a PNG (left out)", name)
                continue
            path.write_bytes(data)
            time.sleep(pause)  # be gentle with Commons
        got[name] = file
    out = manifest(resolution, got, sky.is_file())
    (dest / "manifest.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    log.info("wrote %s: %d textures, %d signs", dest / "manifest.json", len(TEXTURES), len(got))
    return out


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Download the CC0 textures and sign images for the .glb export")
    p.add_argument("--dest", default="assets/textures", help="target folder (default %(default)s)")
    p.add_argument("--resolution", default="2K", choices=["1K", "2K", "4K"],
                   help="texture and sky resolution (default %(default)s; --force to replace others)")
    p.add_argument("--force", action="store_true", help="download again what is already there")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        fetch(Path(args.dest), args.resolution, args.force)
    except (OSError, KeyError, zipfile.BadZipFile) as err:
        log.error("%s", err)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
