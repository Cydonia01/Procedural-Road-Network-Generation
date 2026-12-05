"""Polish N3: what `pipeline` writes and checks by default (defaults.yaml `pipeline:`),
and the --no-... switches. The other tests run with these defaults off (conftest.py)."""

from __future__ import annotations

import logging

import pytest

from cli import main
from kadmos.config import DEFAULTS
from tests.grids import ON_MAPS, grid_cli
from tests.shared import needs_rm


@pytest.mark.pipeline_defaults
def test_defaults_are_on():
    # The .glb (Blender export) is the one output asked for with --gltf.
    assert DEFAULTS["pipeline"] == {"buildings": True, "ground": True, "lane_plot": True, "drive_check": True,
                                    "gltf": False}


@pytest.mark.pipeline_defaults
@needs_rm
def test_pipeline_writes_everything_by_default(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="kadmos.cli")
    out = tmp_path / "net"
    assert main(["--no-history", "pipeline", "lsystem", *grid_cli(3, 3), *ON_MAPS, "--maps", "-o", str(out)]) == 0
    assert (tmp_path / "net_scene.osgt").is_file() and (tmp_path / "net_hd.png").is_file()
    assert 'Name "buildings"' in (tmp_path / "net_scene.osgt").read_text()
    # The drive-check runs in its own process (cli.run_side_by_side); the summary says it passed.
    assert any(r.getMessage().startswith("validation:") and "drive-check ok" in r.getMessage()
               for r in caplog.records)


@pytest.mark.pipeline_defaults
def test_switches_turn_them_off_and_the_ground_is_flat_without_maps(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="kadmos.cli")
    out = tmp_path / "net"
    assert main(["--no-history", "pipeline", "lsystem", *grid_cli(3, 3), *ON_MAPS, "--maps", "--no-buildings",
                 "--no-ground", "--no-lane-plot", "--no-drive-check", "-o", str(out)]) == 0
    assert not list(tmp_path.glob("net_*.osgt")) and not (tmp_path / "net_hd.png").exists()
    assert not any("movements drove through" in r.getMessage() for r in caplog.records)
    # Without maps the ground is flat, cut around the roads; --no-ground leaves buildings alone.
    flat = tmp_path / "flat"
    assert main(["--no-history", "pipeline", "lsystem", *grid_cli(3, 3), "--no-drive-check", "--no-lane-plot",
                 "-o", str(flat)]) == 0
    scene = (tmp_path / "flat_scene.osgt").read_text()
    assert 'Name "ground"' in scene and 'Name "buildings"' in scene
    assert not (tmp_path / "flat_buildings.osgt").exists()
    assert main(["--no-history", "pipeline", "lsystem", *grid_cli(3, 3), "--no-drive-check", "--no-lane-plot",
                 "--no-ground", "-o", str(flat)]) == 0
    assert (tmp_path / "flat_buildings.osgt").is_file()
