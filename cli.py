"""Command-line entry point: `python -m cli <command> ...`."""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import multiprocessing
import os
import re
import statistics
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Optional, Sequence, Union

import yaml
from lxml import etree

from kadmos.config import DEFAULTS, load_config, section, with_overrides
from kadmos.generators.base import (
    build_params,
    generator_defaults,
    generator_names,
    get_generator,
    presets_of,
)
from kadmos.geometry.alignment import NetworkAlignment, network_alignment
from kadmos.geometry.cross_section import PROFILES
from kadmos.geometry.design import DesignParams
from kadmos.graph.io import load_json, save_json
from kadmos.graph.model import RoadGraph
from kadmos.graph.plot import plot_graph
from kadmos.history import RunStore, diff, load_spec, plain, run_hash
from kadmos.maps.base import get_map_generator, make_map, map_generator_names
from kadmos.maps.model import MAP_KINDS, GridSpec, MapLayer, MapSet, load_npz, save_npz
from kadmos.opendrive.builder import OpenDriveBuilder, sidecar_path
from kadmos.opendrive.hdmap import HdMapParams
from kadmos.sim.esmini import esmini_binary
from kadmos.validate import stages
from kadmos.validate.clearance import check_body_overlaps_tree, check_clearance_tree
from kadmos.validate.connectivity import check_traffic_connectivity
from kadmos.validate.continuity import (
    check_continuity_tree,
    check_curvature_tree,
    road_evals,
)
from kadmos.validate.dynamics import check_dynamics_tree, check_resultant_grade_tree
from kadmos.validate.hdmap import check_hdmap_tree
from kadmos.validate.lane_count import check_lane_counts_tree
from kadmos.validate.schema import validate_schema
from kadmos.validate.topology import check_topology_tree

log = logging.getLogger("kadmos.cli")

MAX_LISTED_WARNINGS = 5
DYNAMICS_CHECKS_JUNCTIONS = True  # junction turns get speeds from their curvature
DECK = 1.0  # [m] of grade_separation.clearance taken by the upper road's deck


def cmd_plot_graph(args: argparse.Namespace) -> int:
    graph = load_json(args.input)
    for err in graph.validate():
        log.warning("validation: %s", err)
    output = artifact(args, args.output, Path(args.input).with_suffix(".png"))
    plot_graph(graph, output, show_node_ids=args.node_ids)
    log.info("wrote %s", output)
    return 0


def cmd_plot_xodr(args: argparse.Namespace) -> int:
    from kadmos.opendrive.plot import plot_xodr

    output = artifact(args, args.output, Path(args.input).with_suffix(".lanes.png"))
    plot_xodr(args.input, output, args.step)
    return 0


@contextmanager
def timed(label: str) -> Iterator[None]:
    start = time.perf_counter()
    yield
    log.info("%s: %.2f s", label, time.perf_counter() - start)


def report(reports: Optional[list], r: "stages.StageReport", stop: bool = False) -> list[str]:
    """Log a stage's check (kadmos.validate.stages), keep it in reports, and return its
    errors; stop: exit on them (a map the later stages would build on)."""
    r.log()
    if reports is not None:
        reports.append(r)
    if stop and r.errors:
        raise SystemExit(f"error: stage {r.stage}: {r.errors[0]}")
    return [f"stage {r.stage}: {e}" for e in r.errors]


def check_traffic(graph: RoadGraph, allow_traps: bool) -> list[str]:
    """Traffic connectivity problems: errors, or only warnings with allow_traps."""
    with timed("traffic connectivity"):
        problems = check_traffic_connectivity(graph)
    for msg in problems:
        (log.warning if allow_traps else log.error)("traffic: %s", msg)
    if not problems:
        log.info("traffic: strongly connected, no traps")
    return [] if allow_traps else [f"traffic: {m}" for m in problems]


def junction_params(cfg: dict):
    """JunctionParams from the config's opendrive section (junction_margin is separate)."""
    from kadmos.opendrive.junctions import JunctionParams

    return JunctionParams(**{k: v for k, v in section(cfg, "opendrive").items() if k != "junction_margin"})


def hd_params(args: argparse.Namespace) -> HdMapParams:
    """HD-map settings of a build: the config, with --hd / --no-hd, --cross-section and the
    run's seed."""
    hd = HdMapParams.from_config(args.cfg, getattr(args, "seed", None), getattr(args, "hd", None))
    profile = getattr(args, "cross_section", None)
    if profile is not None:
        hd = dataclasses.replace(hd, cross_section=dataclasses.replace(hd.cross_section, profile=profile))
    return hd


def fit_graph(graph: RoadGraph, cfg: dict, hd: HdMapParams, junction_margin: float) -> RoadGraph:
    """With HD maps on, repair the edges too short for the junction trims of roads with
    their medians and turn pockets (generators only know the driving lanes); unchanged otherwise."""
    from kadmos.generators.repair import fit_cross_sections

    if hd.active_cross_section is None or not graph.edges:
        return graph
    with timed("fit cross-sections"):
        return fit_cross_sections(graph, DesignParams(**section(cfg, "design")), junction_margin,
                                  hd.active_cross_section)


def final_alignment(graph: RoadGraph, cfg: dict, hd: HdMapParams, junction_margin: float
                    ) -> Optional[NetworkAlignment]:
    """The alignment the builder fits to the final graph (its design, margin and
    cross-section), computed once for the plot, the build and the scene (P4); None if
    the graph cannot be fitted (the builder then reports why)."""
    if graph.validate():
        return None
    with timed("alignment"):
        try:
            return network_alignment(graph, DesignParams(**section(cfg, "design")), junction_margin,
                                     cross_section=hd.active_cross_section)
        except ValueError:
            return None


def build_and_validate(
    graph: RoadGraph, xodr_path: Path, junction_margin: float, xsd: Optional[str],
    cfg: Optional[dict] = None, hd: HdMapParams = HdMapParams(), reports: Optional[list] = None,
    na: Optional[NetworkAlignment] = None,
) -> tuple[list[str], Optional[tuple[etree._ElementTree, dict]]]:
    """Build and write the .xodr, then run every file validator. Return all errors (the
    stage "xodr" in reports) and the written file as the validators parsed it (tree, road
    evaluators by id; None if not built), for the lane plot and the scene. na: the graph's
    alignment (final_alignment), if already computed."""
    builder = OpenDriveBuilder(
        name=graph.metadata.get("name", "kadmos"), junction_margin=junction_margin,
        design=DesignParams(**section(cfg or DEFAULTS, "design")),
        junctions=junction_params(cfg or DEFAULTS), hd=hd,
    )
    with timed("build xodr"):
        try:
            builder.build(graph, na)
        except ValueError as e:  # e.g. an edge too short for the junctions at its ends
            log.error("build: %s", e)
            if reports is not None:
                reports.append(stages.StageReport("xodr", [f"build: {e}"]))
            return [f"build: {e}"], None
    with timed("write xodr"):
        sidecar = builder.write(xodr_path)
    log.info(
        "wrote %s (%d roads, %d junctions, %d connecting roads) and %s",
        xodr_path,
        len(set(builder.edge_to_road.values())),
        len(builder.node_to_junction),
        len(builder.movements),
        sidecar,
    )
    with timed("validate"):
        tree = etree.parse(str(xodr_path))
        evals = road_evals(tree)
        errors, curvature_warnings, overlaps = validate_xodr(xodr_path, xsd, cfg or DEFAULTS, hd.enabled,
                                                             tree, evals)
    for warning in overlaps[:MAX_LISTED_WARNINGS]:  # the generator's layout, not a broken file
        log.warning("clearance: %s", warning)
    for warning in curvature_warnings[:MAX_LISTED_WARNINGS]:
        log.warning("%s", warning)
    if len(curvature_warnings) > MAX_LISTED_WARNINGS:
        log.warning("... %d curvature warnings in all (paramPoly3 junction turns)", len(curvature_warnings))
    for err in errors:
        log.error("%s", err)
    if reports is not None:  # logged above
        reports.append(stages.StageReport("xodr", list(errors), overlaps + curvature_warnings))
    return errors, (tree, evals)


def validate_xodr(xodr_path: Path, xsd: Optional[str], cfg: dict, hd: bool,
                  tree: Optional[etree._ElementTree] = None, evals: Optional[dict] = None,
                  ) -> tuple[list[str], list[str], list[str]]:
    """(errors, curvature warnings, body overlaps) of every file validator, on one parse of
    the file (tree, if given) with one road evaluator per road shared by all of them."""
    tree = tree if tree is not None else etree.parse(str(xodr_path))
    evals = evals if evals is not None else road_evals(tree)
    design, gap = section(cfg, "design"), section(cfg, "grade_separation")["clearance"] - DECK
    errors = check_topology_tree(tree)
    errors += check_continuity_tree(tree, evals)
    curvature_errors, curvature_warnings = check_curvature_tree(tree, evals)
    errors += curvature_errors
    errors += check_dynamics_tree(tree, design["a_lat_max"], connecting=DYNAMICS_CHECKS_JUNCTIONS, evals=evals)
    errors += check_resultant_grade_tree(tree, design["max_resultant_grade"], evals=evals)
    errors += check_clearance_tree(tree, gap, evals)
    sidecar_file = sidecar_path(xodr_path)
    sidecar = json.loads(sidecar_file.read_text()) if sidecar_file.exists() else None
    errors += check_lane_counts_tree(tree, sidecar)
    if hd:
        errors += check_hdmap_tree(tree, sidecar, evals)
    errors += validate_schema(xodr_path, xsd, doc=tree) or []
    return errors, curvature_warnings, check_body_overlaps_tree(tree, min_gap=gap, evals=evals)


def cmd_build_xodr(args: argparse.Namespace) -> int:
    graph = load_json(args.input)
    check_traffic(graph, allow_traps=True)  # informational for hand-made graphs
    output = artifact(args, args.output, Path(args.input).with_suffix(".xodr"))
    hd = hd_params(args)
    graph = fit_graph(graph, args.cfg, hd, args.junction_margin)
    errors, _ = build_and_validate(graph, output, args.junction_margin, args.xsd, args.cfg, hd)
    return 1 if errors else 0


def parse_set(items: Optional[Sequence[str]]) -> dict:
    """--set key=value pairs; values are parsed as YAML (numbers, lists, ...)."""
    out = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise SystemExit(f"error: --set expects key=value, got {item!r}")
        out[key.strip()] = yaml.safe_load(value)
    return out


def spec_params(args: argparse.Namespace, *keys: str) -> tuple[dict, Optional[str]]:
    """(values, preset) a run's config sets in a params section, e.g. generators.lsystem."""
    sec = getattr(args, "spec", {}).get("config", {})
    for key in keys:
        sec = sec.get(key) or {}
    return {k: v for k, v in sec.items() if k != "preset"}, sec.get("preset")


def generator_params(args: argparse.Namespace):
    """Params: defaults, then the preset, then the values the run's config sets."""
    gen = get_generator(args.generator)
    values, preset = spec_params(args, "generators", args.generator)
    try:
        defaults = generator_defaults(args.cfg, args.generator)
        return build_params(gen.params_type, values, preset, defaults)
    except TypeError as e:  # missing required fields
        raise SystemExit(f"error: {e}") from e
    except ValueError as e:
        raise SystemExit(f"error: {e}") from e


def artifact(args: argparse.Namespace, name: Optional[str], default: Union[str, Path]) -> Path:
    """Where a command writes a file. In a recorded run: <run folder>/<name>, where
    -o only names the file. Otherwise -o is a path; the default is default."""
    run_dir = getattr(args, "run_dir", None)
    if run_dir is None:
        return Path(name) if name else Path(default)
    if name and (Path(name).name != name or name in (".", "..")):
        raise SystemExit(f"error: {name!r}: outputs of a recorded run go into its folder; "
                         f"give a file name, not a path (or use --no-history)")
    return Path(run_dir) / (name or Path(default).name)


def default_output(args: argparse.Namespace) -> Path:
    preset = spec_params(args, "generators", args.generator)[1]
    return Path("out") / ("_".join(filter(None, [args.generator, preset])) + f"_s{args.seed}")


def generate_graph(args: argparse.Namespace, reports: Optional[list] = None
                   ) -> tuple[RoadGraph, dict[str, MapLayer]]:
    """The network, and the input maps requested by the map flags.

    A generator that reads maps (uses_maps) gets them, built on a grid around
    the area it reports. For any other generator the maps are only built
    afterwards, around the finished network, for reference. Every stage is
    checked after it runs (kadmos.validate.stages; kept in reports).
    """
    gen = get_generator(args.generator)
    params = generator_params(args)
    chosen, files = map_requests(args, gen.map_kinds(params))
    layers: dict[str, MapLayer] = {}
    maps = None
    margin, cell = args.cfg["maps"]["grid"]["margin"], args.cfg["maps"]["grid"]["cell_size"]
    if (chosen or files) and gen.uses_maps:
        layers = input_maps(args, GridSpec.from_bounds(gen.map_bounds(params), margin, cell),
                            chosen, files, reports)
        maps = MapSet(**layers)
    elif chosen or files:
        log.info("%s does not read input maps; building them around the network for reference",
                 args.generator)
    with timed(f"generate {args.generator}"):
        graph = gen.generate(params, args.seed, maps=maps) if maps else gen.generate(params, args.seed)
    log.info("generated %d nodes, %d edges", len(graph.nodes), len(graph.edges))
    report(reports, stages.check_generate(graph, layers))
    if (chosen or files) and not maps:
        layers = input_maps(args, GridSpec.around(graph, margin, cell), chosen, files, reports)
    if layers:
        before, graph = graph, align_graph(graph, layers, args.cfg)
        report(reports, stages.check_align(before, graph))
    cross_section = hd_params(args).active_cross_section
    if "elevation" in layers and not args.flat:
        before, graph = graph, drape_graph(graph, layers, args.cfg, cross_section)
        report(reports, stages.check_drape(before, graph))
    before, graph = graph, separate_graph(graph, args.cfg, cross_section)
    if graph is not before:
        report(reports, stages.check_separate(before, graph, section(args.cfg, "grade_separation")["clearance"],
                                              DesignParams(**section(args.cfg, "design")),
                                              args.cfg["opendrive"]["junction_margin"], cross_section))
    return graph, layers


def separate_graph(graph: RoadGraph, cfg: dict, cross_section=None) -> RoadGraph:
    """Roads crossing without a junction raised over each other (unchanged if none do);
    with a cross-section (HD maps) the overpass spans the lower road's median too."""
    from kadmos.geometry.grade_separation import (
        GradeSeparationParams,
        find_crossings,
        separate,
    )

    if not find_crossings(graph):
        return graph
    with timed("grade separation"):
        return separate(graph, GradeSeparationParams(**section(cfg, "grade_separation")),
                        DesignParams(**section(cfg, "design")), cfg["opendrive"]["junction_margin"],
                        cross_section)


def annotate_graph(graph: RoadGraph, layers: dict[str, MapLayer], cfg: dict) -> RoadGraph:
    """HD maps: cross-section profiles and junction control from the population (and style)
    map; unchanged without a population map."""
    from kadmos.maps.annotate import AnnotateParams, annotate

    if "population" not in layers:
        return graph
    control = section(cfg, "junction_control")
    with timed("annotate"):
        return annotate(graph, layers["population"], layers.get("style"), AnnotateParams(**section(cfg, "annotate")),
                        control["signal_density"], control["stop_density"])


def align_graph(graph: RoadGraph, layers: dict[str, MapLayer], cfg: dict) -> RoadGraph:
    """Radius caps for bends whose fitted curve would leave legal ground."""
    from kadmos.maps.align import AlignParams, align

    with timed("align"):
        return align(graph, layers.get("terrain"), layers.get("elevation"),
                     AlignParams(**section(cfg, "align")), DesignParams(**section(cfg, "design")),
                     cfg["opendrive"]["junction_margin"])


def drape_graph(graph: RoadGraph, layers: dict[str, MapLayer], cfg: dict, cross_section=None) -> RoadGraph:
    """Heights from the elevation (and terrain) map into the graph; with a cross-section
    (HD maps) bridges span the roads' full width."""
    from kadmos.maps.drape import DrapeParams, drape

    with timed("drape"):
        return drape(graph, layers["elevation"], layers.get("terrain"),
                     DrapeParams(**section(cfg, "drape")), DesignParams(**section(cfg, "design")),
                     cfg["opendrive"]["junction_margin"], cross_section)


def map_requests(args: argparse.Namespace, kinds: Optional[Sequence[str]] = None
                 ) -> tuple[dict[str, str], dict[str, str]]:
    """(kind -> generator name) from --maps / --terrain / ..., (kind -> .npz) from --map-file.

    A --map-file wins over a generator for the same kind. --maps builds only
    kinds (the generator's map_kinds; None = all); a flag for a kind always builds it.
    """
    files: dict[str, str] = {}
    for item in getattr(args, "map_file", None) or []:
        kind, sep, path = item.partition("=")
        if not sep or kind not in MAP_KINDS:
            raise SystemExit(f"error: --map-file expects <kind>=FILE.npz with kind in {MAP_KINDS}")
        files[kind] = path
    use_defaults = getattr(args, "maps", False)
    chosen = {
        kind: getattr(args, kind, None)
        or (args.cfg["maps"]["pipeline"][kind] if use_defaults and (kinds is None or kind in kinds) else None)
        for kind in MAP_KINDS if kind not in files
    }
    return {k: v for k, v in chosen.items() if v}, files


def input_maps(args: argparse.Namespace, grid: GridSpec, chosen: dict[str, str],
               files: dict[str, str], reports: Optional[list] = None) -> dict[str, MapLayer]:
    """Loaded and generated map layers, built in MAP_KINDS order (terrain ->
    elevation -> population), each generated one on the layers before it, and each
    checked before the next is built on it (a failing map stops the run).

    A loaded file is used as it is, but still feeds the kinds after it.
    """
    layers = {}
    for kind in MAP_KINDS:
        if kind in files:
            try:
                layer = load_npz(files[kind])
            except (OSError, ValueError, KeyError) as e:
                raise SystemExit(f"error: --map-file {kind}: {e}") from e
            if layer.kind != kind:
                raise SystemExit(f"error: --map-file {kind}: {files[kind]} holds a {layer.kind} map")
            layer.metadata = {**layer.metadata, "source": files[kind]}
            layers[kind] = layer
        elif kind in chosen:
            values, preset = spec_params(args, "maps", kind, chosen[kind])
            layers[kind] = build_map(kind, chosen[kind], grid, args.seed, args.cfg, preset=preset,
                                     overrides=values, upstream=MapSet(**layers))
        if kind in layers:
            report(reports, stages.check_map(layers[kind], {k: v for k, v in layers.items() if k != kind}),
                   stop=True)
    if layers:
        report(reports, stages.check_maps(layers))
    return layers


def maps_metadata(layers: dict[str, MapLayer], prefix: Optional[Path]) -> dict[str, dict]:
    """graph.metadata["maps"]: generator and file of each map."""
    out = {}
    for kind, layer in layers.items():
        entry = {"generator": layer.metadata.get("generator")}
        if prefix is not None:
            entry["file"] = f"{prefix.name}_{kind}.npz"
        if "source" in layer.metadata:
            entry["source"] = layer.metadata["source"]
        out[kind] = entry
    return out


def cmd_generate(args: argparse.Namespace) -> int:
    reports: list = []
    graph, layers = generate_graph(args, reports)
    if layers:
        graph.metadata["maps"] = maps_metadata(layers, None)
    output = artifact(args, args.output, default_output(args).with_suffix(".json"))
    save_json(graph, output)
    log.info("wrote %s", output)
    log.info("validation: %s", stages.summary(reports))
    return 1 if any(r.errors for r in reports) else 0


def cmd_pipeline(args: argparse.Namespace) -> int:
    """Generate, then write <prefix>.json/.png/.xodr and run all validators."""
    prefix = artifact(args, args.output, default_output(args))
    reports: list = []
    graph, layers = generate_graph(args, reports)
    hd = hd_params(args)
    outputs(args, "elevation" in layers)
    # The scene draws the junction surface no lane covers too (over the .xodr's patch objects).
    fill = (args.ground or args.buildings or args.gltf) and section(args.cfg, "scene")["junction_fill"]
    if hd.enabled:
        before, graph = graph, annotate_graph(graph, layers, args.cfg)
        if graph is not before:
            report(reports, stages.check_annotate(before, graph))
    graph = fit_graph(graph, args.cfg, hd, args.junction_margin)
    report(reports, stages.check_fit(graph))
    errors = [e for r in reports for e in r.errors]
    errors += check_traffic(graph, args.allow_traps)
    with timed("write maps and graph"):
        for kind, layer in layers.items():  # PREFIX_<kind>.npz / .png with the roads on top
            write_map(layer, Path(f"{prefix}_{kind}"), graph)
        if layers:
            graph.metadata["maps"] = maps_metadata(layers, prefix)
        save_json(graph, prefix.with_suffix(".json"))
    na = final_alignment(graph, args.cfg, hd, args.junction_margin)
    with timed("plot"):
        plot_graph(graph, prefix.with_suffix(".png"), na=na)
    xodr = prefix.with_suffix(".xodr")
    xodr_errors, parsed = build_and_validate(graph, xodr, args.junction_margin, args.xsd, args.cfg, hd,
                                             reports, na)
    errors += xodr_errors
    tree, evals = parsed if parsed is not None else (None, None)

    # After the .xodr: the lane plot, the scene and the drive-check read only the built
    # file and the graph, and none needs another's output: they run side by side.
    def lane_plot() -> list:
        from kadmos.opendrive.plot import plot_xodr

        with timed("plot lanes"):
            plot_xodr(xodr, Path(f"{prefix}_hd.png"), tree=tree, evals=evals)
        return []

    def scene() -> list:
        """The scene file (ground and buildings: PREFIX_scene.osgt; buildings only:
        PREFIX_buildings.osgt) and/or the .glb, from the same meshes."""
        from kadmos.scene.osgt import write_osgt

        scene_reports: list = []
        meshes = scene_meshes(graph, layers, args.cfg, args.seed, args.buildings, hd.active_cross_section,
                              xodr if xodr.exists() and (graph.has_elevation or args.ground) else None,
                              junction_fills(xodr, fill), scene_reports, na, tree, evals, ground=args.ground)
        if args.ground or args.buildings:
            scenegraph = Path(f"{prefix}_scene.osgt" if args.ground else f"{prefix}_buildings.osgt")
            write_osgt(scenegraph, meshes)
            log.info("wrote %s", scenegraph)
        if args.gltf and xodr.exists():
            export_scene_glb(prefix.with_suffix(".glb"), xodr, meshes, args.cfg, tree, evals, args.cars, args.seed)
        return scene_reports

    def drive_check() -> list:
        with timed("drive-check"):
            failed = ["drive-check failed"] if cmd_drive_check(argparse.Namespace(input=str(xodr))) else []
        return [stages.StageReport("drive-check", failed)]

    tasks = {}
    if args.lane_plot and hd.enabled and graph.edges and xodr.exists():  # nothing to draw without roads
        tasks["lane plot"] = lane_plot
    if args.ground or args.buildings or args.gltf:
        tasks["scene"] = scene
    if args.drive_check and not errors:
        tasks["drive-check"] = drive_check
    with timed("after the xodr"):
        for name, (task_reports, crash) in run_side_by_side(tasks).items():  # in the order of tasks
            reports += task_reports
            if name == "drive-check":
                errors += [e for r in task_reports for e in r.errors]
            if crash is not None:
                errors.append(crash)
    log.info("validation: %s", stages.summary(reports))
    log.info("pipeline %s (%s)", "FAILED" if errors else "passed", prefix)
    return 1 if errors else 0


def run_side_by_side(tasks: dict[str, Callable[[], list]]) -> dict[str, tuple[list, Optional[str]]]:
    """Run independent tasks (each returns a list of StageReports) in forked processes at
    once and return (reports, None) by name, in the order of tasks; ([], error) for a
    task that raised or died. A forked child shares the parent's memory (parsed .xodr,
    graph, maps), so nothing is pickled but the reports; one task alone, or a platform
    without fork, runs here one after another."""
    if len(tasks) < 2 or "fork" not in multiprocessing.get_all_start_methods():
        return {name: _guarded(name, task) for name, task in tasks.items()}
    ctx = multiprocessing.get_context("fork")
    running = {}
    for name, task in tasks.items():
        recv, send = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_send_reports, args=(name, task, send), name=name)
        proc.start()
        send.close()
        running[name] = (proc, recv)
    out = {}
    for name, (proc, recv) in running.items():
        try:
            out[name] = recv.recv()
        except EOFError:  # the child died without a word (killed, out of memory)
            out[name] = ([], f"{name}: the process ended without a result (exit code {proc.exitcode})")
        proc.join()
    return out


def _guarded(name: str, task: Callable[[], list]) -> tuple[list, Optional[str]]:
    """(task(), None), or ([], the error it raised), logged with its traceback."""
    try:
        return task(), None
    except Exception as err:  # noqa: BLE001 - the pipeline fails with it
        log.exception("%s failed", name)
        return [], f"{name}: {err}"


def _send_reports(name: str, task: Callable[[], list], send) -> None:
    send.send(_guarded(name, task))
    send.close()


def outputs(args: argparse.Namespace, elevation: bool) -> None:
    """Resolve the pipeline's --[no-]drive-check, --lane-plot, --buildings, --gltf and --ground
    against the pipeline section of the config. Without an elevation map the ground is flat."""
    on = section(args.cfg, "pipeline")
    for name in ("drive_check", "lane_plot", "buildings", "gltf"):
        if getattr(args, name) is None:
            setattr(args, name, bool(on[name]))
    if args.ground is None:
        args.ground = bool(on["ground"])


def junction_fills(xodr: Path, on: bool) -> list:
    """The junction fill outlines of a built .xodr (its sidecar), [] if off or not built."""
    from kadmos.opendrive.builder import sidecar_path
    from kadmos.scene.junctions import read_fills

    sidecar = sidecar_path(xodr)
    return read_fills(sidecar) if on and sidecar.exists() else []


def fill_meshes(fills: list, cfg: dict) -> list:
    """[the junction fill mesh] if there are fills, else []."""
    from kadmos.scene.junctions import SceneParams, junction_fill_mesh

    return [junction_fill_mesh(fills, SceneParams(**section(cfg, "scene")))] if fills else []


def scene_meshes(graph: RoadGraph, layers: dict[str, MapLayer], cfg: dict, seed: int,
                 buildings: bool, cross_section=None, xodr: Optional[Path] = None,
                 fills: Optional[list] = None, reports: Optional[list] = None,
                 na: Optional[NetworkAlignment] = None, tree: Optional[etree._ElementTree] = None,
                 evals: Optional[dict] = None, ground: bool = True) -> list:
    """The scene's meshes: the ground (with ground and an elevation map), the junction
    fills, and buildings on the ground. With the built .xodr of a draped network the ground
    is cut around its roads (and the junction fills), and bridges get their
    structures; with a cross-section (HD maps) buildings stand setback behind the roads
    (medians included). na: the graph's alignment with the cross-section (final_alignment),
    if already computed; tree, evals: the written .xodr as validation parsed it
    (build_and_validate), if at hand."""
    import numpy as np

    from kadmos.scene.buildings import BuildingParams, building_mesh
    from kadmos.scene.ground import GroundParams, ground_mesh, poke_through
    from kadmos.scene.osgt import Mesh
    from kadmos.scene.structures import StructureParams, structure_mesh
    from kadmos.scene.surface import read_surfaces

    from kadmos.scene.ground import flat_elevation, network_area

    elevation, terrain = layers.get("elevation"), layers.get("terrain")
    if ground and elevation is None and not graph.has_elevation:  # flat ground under a flat network
        elevation = flat_elevation(graph, GroundParams(**section(cfg, "ground")).cell_size)
    meshes = fill_meshes(fills or [], cfg)
    with timed("scene"):
        if ground and elevation is not None:
            params = GroundParams(**section(cfg, "ground"))
            source = tree.getroot() if tree is not None else xodr
            surfaces = read_surfaces(source, fills, evals=evals) if xodr is not None else None
            mesh = ground_mesh(elevation, terrain, surfaces, params, area=network_area(graph))
            meshes.insert(0, mesh.indexed())
            samples = covered = 0
            worst = 0.0
            if surfaces is not None:
                samples, covered, worst = poke_through(mesh, surfaces, params)
                log.info("ground: %d of %d road-surface samples under the ground (worst %.2f m)",
                         covered, samples, worst)
            report(reports, stages.check_scene(mesh, covered, samples, worst))
            structures = StructureParams(**section(cfg, "structures"))
            if surfaces is not None and structures.enabled and surfaces.spans:
                def heights(px: np.ndarray, py: np.ndarray) -> np.ndarray:
                    h = mesh.height(px, py)
                    return np.where(np.isnan(h), elevation.sample(px, py), h)

                meshes.append(structure_mesh(surfaces, heights, structures)[0])
        if buildings:
            # Buildings stand on the ground only if the roads do.
            on = elevation if graph.has_elevation or ground else None
            bp = BuildingParams(seed=seed, **section(cfg, "buildings"))
            tris, normals, n = building_mesh(graph, bp, on, terrain, cross_section,
                                             layers.get("population"), na)
            meshes.append(Mesh("buildings", tris, normals, tuple(bp.color)))
            log.info("scene: %d buildings", n)
    return meshes


def export_scene_glb(path: Path, xodr: Optional[Path], meshes: list, cfg: dict,
                     tree: Optional[etree._ElementTree] = None, evals: Optional[dict] = None,
                     cars: Optional[int] = None, seed: int = 0) -> None:
    """The .xodr's lanes, the scene meshes, trees and driving cars (cars, default traffic.cars;
    routes and trees from seed) as one .glb (for Blender)."""
    from kadmos.scene.export import GltfParams, export_glb
    from kadmos.scene.traffic import TrafficParams
    from kadmos.scene.trees import TreeParams

    traffic = {**section(cfg, "traffic"), **({"cars": cars} if cars is not None else {})}
    with timed("glTF"):
        source = tree.getroot() if tree is not None else xodr
        export_glb(path, source, meshes, GltfParams(**section(cfg, "gltf")), evals,
                   TrafficParams(seed=seed, **traffic), TreeParams(seed=seed, **section(cfg, "trees")))


def load_layers(items: Optional[list[str]], flag: str = "--map-file") -> dict[str, MapLayer]:
    """KIND=FILE.npz items -> {kind: layer}."""
    layers = {}
    for item in items or []:
        kind, sep, path = item.partition("=")
        if not sep or kind not in MAP_KINDS:
            raise SystemExit(f"error: {flag} expects <kind>=FILE.npz with kind in {MAP_KINDS}")
        try:
            layers[kind] = load_npz(path)
        except (OSError, ValueError, KeyError) as e:
            raise SystemExit(f"error: {flag} {kind}: {e}") from e
        if layers[kind].kind != kind:
            raise SystemExit(f"error: {flag} {kind}: {path} holds a {layers[kind].kind} map")
    return layers


def cmd_align(args: argparse.Namespace) -> int:
    layers = load_layers(args.map_file)
    if not {"terrain", "elevation"} & set(layers):
        raise SystemExit("error: align needs --map-file terrain=FILE.npz and/or elevation=FILE.npz")
    before = load_json(args.input)
    graph = align_graph(before, layers, args.cfg)
    errors = report(None, stages.check_align(before, graph))
    output = artifact(args, args.output, Path(args.input).with_suffix(".aligned.json"))
    save_json(graph, output)
    log.info("wrote %s", output)
    return 1 if errors else 0


def cmd_drape(args: argparse.Namespace) -> int:
    layers = load_layers(args.map_file)
    if "elevation" not in layers:
        raise SystemExit("error: drape needs --map-file elevation=FILE.npz")
    before = load_json(args.input)
    graph = drape_graph(before, layers, args.cfg)
    errors = report(None, stages.check_drape(before, graph))
    output = artifact(args, args.output, Path(args.input).with_suffix(".draped.json"))
    save_json(graph, output)
    log.info("wrote %s", output)
    return 1 if errors else 0


def cmd_separate(args: argparse.Namespace) -> int:
    before = load_json(args.input)
    graph = separate_graph(before, args.cfg)
    errors = report(None, stages.check_separate(before, graph, section(args.cfg, "grade_separation")["clearance"],
                                                DesignParams(**section(args.cfg, "design")),
                                                args.cfg["opendrive"]["junction_margin"]))
    output = artifact(args, args.output, Path(args.input).with_suffix(".separated.json"))
    save_json(graph, output)
    log.info("wrote %s (%d overpasses)", output, len(graph.metadata.get("overpasses", [])))
    return 1 if errors else 0


def cmd_annotate(args: argparse.Namespace) -> int:
    layers = load_layers(args.map_file)
    if "population" not in layers:
        raise SystemExit("error: annotate needs --map-file population=FILE.npz")
    before = load_json(args.input)
    graph = annotate_graph(before, layers, args.cfg)
    errors = report(None, stages.check_annotate(before, graph))
    output = artifact(args, args.output, Path(args.input).with_suffix(".annotated.json"))
    save_json(graph, output)
    log.info("wrote %s (%s)", output, graph.metadata["annotate"])
    return 1 if errors else 0


def cmd_ground(args: argparse.Namespace) -> int:
    from kadmos.scene.osgt import write_osgt

    layers = load_layers(args.map_file)
    if "elevation" not in layers:
        raise SystemExit("error: ground needs --map-file elevation=FILE.npz")
    if args.buildings and not args.graph:
        raise SystemExit("error: ground --buildings needs --graph")
    graph = load_json(args.graph) if args.graph else RoadGraph()
    xodr = Path(args.xodr) if args.xodr else None
    meshes = scene_meshes(graph, layers, args.cfg, args.seed, args.buildings and bool(graph.edges), xodr=xodr,
                          fills=junction_fills(xodr, section(args.cfg, "scene")["junction_fill"]) if xodr else None)
    output = artifact(args, args.output, Path("out") / "scene.osgt")
    write_osgt(output, meshes)
    log.info("wrote %s", output)
    return 0


def cmd_export_gltf(args: argparse.Namespace) -> int:
    layers = load_layers(args.map_file)
    if args.buildings and not args.graph:
        raise SystemExit("error: export-gltf --buildings needs --graph")
    graph = load_json(args.graph) if args.graph else RoadGraph()
    xodr = Path(args.input)
    meshes = scene_meshes(graph, layers, args.cfg, args.seed, args.buildings and bool(graph.edges), xodr=xodr,
                          fills=junction_fills(xodr, section(args.cfg, "scene")["junction_fill"]),
                          ground="elevation" in layers)
    export_scene_glb(artifact(args, args.output, xodr.with_suffix(".glb")), xodr, meshes, args.cfg,
                     cars=args.cars, seed=args.seed)
    return 0


def build_map(kind: str, name: str, grid: GridSpec, seed: int, cfg: dict,
              path: Optional[str] = None, preset: Optional[str] = None,
              overrides: Optional[dict] = None, upstream: Optional[MapSet] = None) -> MapLayer:
    try:
        with timed(f"{kind} map ({name})"):
            return make_map(kind, name, grid, seed, path, preset, overrides,
                            section(cfg, "maps", kind, name), upstream)
    except TypeError as e:  # missing required fields, e.g. an image's path
        raise SystemExit(f"error: {kind} map {name!r}: {e}") from e
    except (ValueError, FileNotFoundError) as e:
        raise SystemExit(f"error: {kind} map {name!r}: {e}") from e


def write_map(layer: MapLayer, prefix: Path, graph: Optional[RoadGraph] = None) -> None:
    """<prefix>.npz and a <prefix>.png preview."""
    from kadmos.maps.plot import plot_map

    save_npz(layer, prefix.with_suffix(".npz"))
    plot_map(layer, prefix.with_suffix(".png"), graph)
    log.info("wrote %s and .png (%s)", prefix.with_suffix(".npz"), layer.summary())


def cmd_map(args: argparse.Namespace) -> int:
    """Generate one map on the grid from --origin/--size/--cell-size (or config)."""
    g = args.cfg["maps"]["grid"]
    try:
        grid = GridSpec(tuple(args.origin or g["origin"]), tuple(args.size or g["size"]),
                        args.cell_size or g["cell_size"])
    except ValueError as e:
        raise SystemExit(f"error: {e}") from e
    values, preset = spec_params(args, "maps", args.kind, args.map_generator)
    upstream = upstream_maps(args)
    layer = build_map(args.kind, args.map_generator, grid, args.seed, args.cfg,
                      preset=preset, overrides=values, upstream=upstream)
    report(None, stages.check_map(layer, upstream.layers()), stop=True)
    graph = load_json(args.graph) if args.graph else None
    name = "_".join(filter(None, [args.kind, args.map_generator, preset])) + f"_s{args.seed}"
    write_map(layer, artifact(args, args.output, Path("out") / name), graph)
    return 0


def upstream_maps(args: argparse.Namespace) -> MapSet:
    """`map --on KIND=FILE.npz`: the earlier maps of the pipeline to build on."""
    earlier = MAP_KINDS[:MAP_KINDS.index(args.kind)]
    items = getattr(args, "on", None) or []
    if any(item.partition("=")[0] not in earlier for item in items):
        raise SystemExit(f"error: --on expects <kind>=FILE.npz with kind in {earlier} "
                         f"(the maps before {args.kind})")
    return MapSet(**load_layers(items, "--on"))


def cmd_plot_map(args: argparse.Namespace) -> int:
    from kadmos.maps.plot import plot_map

    graph = load_json(args.graph) if args.graph else None
    output = artifact(args, args.output, Path(args.input).with_suffix(".png"))
    plot_map(load_npz(args.input), output, graph)
    log.info("wrote %s", output)
    return 0


def cmd_maps(args: argparse.Namespace) -> int:
    """List registered map generators per kind with their presets and parameters."""
    for kind in MAP_KINDS:
        print(f"[{kind}]")
        for name in map_generator_names(kind):
            gen = get_map_generator(kind, name)
            print(f"{name}: {gen.description}")
            presets = presets_of(gen.params_type)
            print(f"  presets: {', '.join(presets) if presets else '-'}")
            defaults = section(args.cfg, "maps", kind, name)
            for f in dataclasses.fields(gen.params_type):
                default = repr(defaults[f.name]) if f.name in defaults else "required"
                print(f"  {f.name} = {default}")
    return 0


def cmd_generators(args: argparse.Namespace) -> int:
    """List registered generators with their presets and parameters."""
    for name in generator_names():
        gen = get_generator(name)
        print(f"{name}: {gen.description}")
        presets = presets_of(gen.params_type)
        print(f"  presets: {', '.join(presets) if presets else '-'}")
        defaults = generator_defaults(args.cfg, name)
        for f in dataclasses.fields(gen.params_type):
            if f.name in defaults:
                default = repr(defaults[f.name])
            elif f.default is not dataclasses.MISSING:
                default = repr(f.default)
            elif f.default_factory is not dataclasses.MISSING:
                default = repr(f.default_factory())
            else:
                default = "required"
            print(f"  {f.name} = {default}")
    return 0


def cmd_view(args: argparse.Namespace) -> int:
    if args.screenshot:
        from kadmos.sim.screenshot import screenshot

        camera = [float(v) for v in args.camera.split(",")] if args.camera else None
        if camera is not None and len(camera) not in (3, 5):
            raise SystemExit("error: --camera expects x,y,z or x,y,z,heading,pitch")
        out = artifact(args, args.screenshot, args.screenshot)
        try:
            screenshot(out, xodr=args.input, at=args.at, camera=camera, scenegraph=args.scenegraph)
        except (RuntimeError, FileNotFoundError, ValueError) as e:
            log.error("screenshot: %s", e)
            return 1
        return 0
    try:
        odrviewer = esmini_binary("odrviewer")
    except FileNotFoundError as e:
        log.error("%s", e)
        return 1
    cmd = [str(odrviewer), "--odr", args.input, "--density", str(args.density)]
    # Explicit size: without it the first window is 0x0, which VirtualGL
    # (gui-mac container) can't render into.
    cmd += ["--window", *map(str, args.cfg["esmini"]["window"])]
    if args.scenegraph:  # drawn next to the roads odrviewer still generates itself
        cmd += ["--model", args.scenegraph, "--enforce_generate_model"]
    if args.duration is not None:
        cmd += ["--duration", str(args.duration)]
    log.info("running %s", " ".join(cmd))
    return subprocess.run(cmd).returncode


def cmd_drive_check(args: argparse.Namespace) -> int:
    from kadmos.sim.drive_check import drive_all

    try:
        results, lanes = drive_all(args.input)
    except FileNotFoundError as e:
        log.error("%s", e)
        return 1
    failed = [r for r in results if not r.ok]
    for r in results:
        (log.error if not r.ok else log.debug)("%s", r.describe())
    log.info("%d/%d movements drove through correctly", len(results) - len(failed), len(results))
    bad_lanes = [r for r in lanes if not r.ok]
    for r in lanes:
        (log.error if not r.ok else log.debug)("%s", r.describe())
    log.info("%d/%d road lanes drove end to end on the expected centre line",
             len(lanes) - len(bad_lanes), len(lanes))
    return 1 if failed or bad_lanes else 0


def cmd_metrics(args: argparse.Namespace) -> int:
    """Geometry metrics of .xodr files, network metrics of RoadGraph JSON files and/or a
    build-failure sweep; optional JSON report."""
    import json

    from kadmos.metrics import hdmap, network
    from kadmos.metrics.geometry import (
        GeometryMetricsParams,
        geometry_metrics,
        summary_lines,
    )
    from kadmos.metrics.sweep import build_sweep

    if not args.inputs and not args.graph and not args.sweep:
        raise SystemExit("error: metrics needs .xodr files, --graph files and/or --sweep N")
    params = GeometryMetricsParams(**section(args.cfg, "metrics"))
    net_params = network.NetworkMetricsParams(**section(args.cfg, "network_metrics"))
    report: dict = {"networks": []}
    hd_on = section(args.cfg, "hdmap")["enabled"] if args.hd is None else args.hd
    for path in args.inputs:
        with timed(f"metrics {path}"):
            m = geometry_metrics(path, params)
        for line in summary_lines(m):
            log.info("%s", line)
        if hd_on:
            m["hdmap"] = hdmap.hdmap_metrics(path)
            for line in hdmap.summary_lines(m["hdmap"]):
                log.info("%s", line)
        report["networks"].append(m)
    if args.graph:
        report["graphs"] = []
    for path in args.graph or []:
        with timed(f"network metrics {path}"):
            m = {"graph": Path(path).name, **network.network_metrics(load_json(path), net_params)}
        for line in network.summary_lines(m):
            log.info("%s", line)
        report["graphs"].append(m)
    if args.sweep:
        seeds = range(args.first_seed, args.first_seed + args.sweep)
        with timed("build sweep"):
            hd = HdMapParams.from_config(args.cfg, enabled=True) if hd_on else None
            jobs = args.jobs or os.cpu_count() or 1
            results = build_sweep(args.generator, args.preset, seeds, args.cfg, hd, jobs)
        failed = [r for r in results if not r.ok]
        log.info("build sweep (%s, preset %s%s): %d of %d networks failed to build",
                 args.generator, args.preset, ", HD maps" if hd_on else "", len(failed), len(results))
        for key in ("cnr", "skewed_share", "orientation_entropy"):
            values = [r.network[key] for r in results if r.network]
            if values:
                log.info("build sweep: %s median %.3f (min %.3f, max %.3f)", key,
                         statistics.median(values), min(values), max(values))
        report["sweep"] = {
            "generator": args.generator, "preset": args.preset, "hd": hd_on, "seeds": list(seeds),
            "failed": len(failed),
            "results": [dataclasses.asdict(r) for r in results],
        }
    if args.json:
        out = artifact(args, args.json, args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n")
        log.info("wrote %s", out)
    return 0


def add_config_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config", dest="config_file", metavar="FILE",
        help="YAML file overriding default parameters (see kadmos/defaults.yaml)",
    )


def build_parser(config: Optional[dict] = None) -> argparse.ArgumentParser:
    """CLI parser whose defaults come from config (default: the packaged defaults)."""
    cfg = config if config is not None else load_config()
    parser = argparse.ArgumentParser(prog="cli", description="Road network tools")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    add_config_arg(parser)
    parser.add_argument("--note", help="description stored with this run in its run.yaml")
    parser.add_argument("--no-history", action="store_true",
                        help="don't record this run: no out/<hash>/ folder, -o is a path")
    parser.set_defaults(cfg=cfg)
    sub = parser.add_subparsers(dest="command", required=True)
    margin = cfg["opendrive"]["junction_margin"]
    esmini = cfg["esmini"]

    p = sub.add_parser("history", help="list recorded runs in out/<hash>/ (hash, note, command)")
    p.add_argument("--grep", metavar="TEXT", help="only runs whose note or command contains TEXT")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("replay", help="run a recorded command again from its hash "
                                      "(also: python -m cli HASH)")
    p.add_argument("hash", help="run hash or a unique prefix of it (4+ digits)")
    p.add_argument("--show", action="store_true",
                   help="print the command and the run's folder instead of running it")
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("run", help="run a run config (out/<hash>/run.yaml, or one written by hand)")
    p.add_argument("file", help="YAML with command, args and config (see docs/cli-reference.md#run)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("plot-graph", help="render a RoadGraph JSON to an image")
    p.add_argument("input", help="RoadGraph JSON file")
    p.add_argument("output", nargs="?", help="output image (default: <input>.png)")
    p.add_argument("--node-ids", action="store_true", help="label nodes with ids")
    p.set_defaults(func=cmd_plot_graph)

    p = sub.add_parser("build-xodr", help="convert a RoadGraph JSON to OpenDRIVE")
    p.add_argument("input", help="RoadGraph JSON file")
    p.add_argument("output", nargs="?",
                   help="output .xodr, edge->road map goes next to it (default: <input>.xodr)")
    p.add_argument("--xsd", help="OpenDRIVE XSD (default: $OPENDRIVE_XSD)")
    p.add_argument(
        "--junction-margin", type=float, default=margin,
        help="extra clearance [m] between junction center region and roads (default %(default)s)",
    )
    p.add_argument(
        "--hd", action=argparse.BooleanOptionalAction, default=None,
        help="HD-map content (stage B: medians, marks, signs, lights, ...); default: hdmap.enabled in the config",
    )
    p.add_argument(
        "--cross-section", choices=PROFILES, metavar="PROFILE",
        help="default area profile with --hd (" + ", ".join(PROFILES) + "; none: no medians); "
             "edges with their own Edge.cross_section keep it (default: cross_section.profile)",
    )
    p.set_defaults(func=cmd_build_xodr)

    p = sub.add_parser("plot-xodr", help="draw an .xodr's lanes coloured by lane type")
    p.add_argument("input", help=".xodr file")
    p.add_argument("output", nargs="?", help="output image (default: <input>.lanes.png)")
    p.add_argument("--step", type=float, default=2.0, help="sample spacing along roads [m] (default %(default)s)")
    p.set_defaults(func=cmd_plot_xodr)

    p = sub.add_parser("generators", help="list registered generators, presets and parameters")
    p.set_defaults(func=cmd_generators)

    p = sub.add_parser("generate", help="generate a RoadGraph JSON")
    gen = p.add_subparsers(dest="generator", required=True)
    for name in generator_names():
        g = gen.add_parser(name, help=get_generator(name).description)
        _add_generator_args(g, name, cfg)
        g.add_argument("-o", "--output", help="output RoadGraph JSON (default: <name>[_<preset>]_s<seed>.json)")
        g.add_argument(
            "--hd", action=argparse.BooleanOptionalAction, default=None,
            help="drape and separate with the roads' HD widths (medians); default: hdmap.enabled in the config",
        )
        g.set_defaults(func=cmd_generate)

    p = sub.add_parser("pipeline", help="generate, plot, build .xodr and validate in one go")
    gen = p.add_subparsers(dest="generator", required=True)
    for name in generator_names():
        g = gen.add_parser(name, help=get_generator(name).description)
        _add_generator_args(g, name, cfg)
        g.add_argument(
            "-o", "--output",
            help="output prefix; writes <prefix>.json, .png, .xodr and .roadmap.json "
                 "(default: <name>[_<preset>]_s<seed>)",
        )
        g.add_argument("--xsd", help="OpenDRIVE XSD (default: $OPENDRIVE_XSD)")
        g.add_argument(
            "--allow-traps", action="store_true",
            help="report dead ends / one-way traps as warnings instead of errors",
        )
        g.add_argument(
            "--junction-margin", type=float, default=margin,
            help="extra clearance [m] between junction center region and roads (default %(default)s)",
        )
        g.add_argument(
            "--hd", action=argparse.BooleanOptionalAction, default=None,
            help="HD-map content (stage B: medians, marks, signs, lights, ...); default: hdmap.enabled in the config",
        )
        g.add_argument(
            "--cross-section", choices=PROFILES, metavar="PROFILE",
            help="default area profile with --hd (" + ", ".join(PROFILES) + "; none: no medians); "
                 "edges with their own Edge.cross_section keep it (default: cross_section.profile)",
        )
        on = section(cfg, "pipeline")
        g.add_argument(
            "--drive-check", action=argparse.BooleanOptionalAction, default=None,
            help="drive every junction movement and lane with esmini's RoadManager "
                 f"(default: pipeline.drive_check, {on['drive_check']})",
        )
        g.add_argument("--lane-plot", action=argparse.BooleanOptionalAction, default=None,
                       help="draw the built lanes to <prefix>_hd.png with HD maps (plot-xodr; ~5 s on a city) "
                            f"(default: pipeline.lane_plot, {on['lane_plot']})")
        g.add_argument("--buildings", action=argparse.BooleanOptionalAction, default=None,
                       help="export buildings (one per parcel) to <prefix>_buildings.osgt, or into the "
                            f"scene with the ground (for view --scenegraph) (default: pipeline.buildings, "
                            f"{on['buildings']})")
        g.add_argument("--ground", action=argparse.BooleanOptionalAction, default=None,
                       help="export a 3D ground mesh from the maps, cut around the roads, with the buildings "
                            "on it, to <prefix>_scene.osgt (for view --scenegraph); needs an elevation map "
                            f"(default: pipeline.ground, {on['ground']}, when there is one)")
        g.add_argument("--gltf", action=argparse.BooleanOptionalAction, default=None,
                       help="export the scene with our own road mesh (lanes, junction fills, ground, "
                            f"structures, buildings) to <prefix>.glb for Blender (default: pipeline.gltf, "
                            f"{on['gltf']})")
        g.add_argument("--cars", type=int, metavar="N",
                       help="with --gltf: N cars driving through the .glb (animated) "
                            f"(default: traffic.cars, {section(cfg, 'traffic')['cars']})")
        _add_pipeline_map_args(g, cfg)
        g.set_defaults(func=cmd_pipeline)

    p = sub.add_parser("align", help="cap bend radii where a fitted curve would leave legal "
                                     "ground (water, steep grades)")
    p.add_argument("input", help="RoadGraph JSON file")
    p.add_argument("--map-file", action="append", metavar="KIND=FILE.npz", required=True,
                   help="terrain and/or elevation map, repeatable")
    p.add_argument("-o", "--output", help="output RoadGraph JSON (default: <input>.aligned.json)")
    p.set_defaults(func=cmd_align)

    p = sub.add_parser("drape", help="give a RoadGraph heights from an elevation map")
    p.add_argument("input", help="RoadGraph JSON file")
    p.add_argument("--map-file", action="append", metavar="KIND=FILE.npz", required=True,
                   help="elevation map (required) and terrain map (bridges), repeatable")
    p.add_argument("-o", "--output", help="output RoadGraph JSON (default: <input>.draped.json)")
    p.set_defaults(func=cmd_drape)

    p = sub.add_parser("separate", help="raise roads that cross without a junction over each other "
                                        "(overpasses with ramps and bridge spans)")
    p.add_argument("input", help="RoadGraph JSON file")
    p.add_argument("-o", "--output", help="output RoadGraph JSON (default: <input>.separated.json)")
    p.set_defaults(func=cmd_separate)

    p = sub.add_parser("annotate", help="HD maps: cross-section profiles and junction control from the "
                                        "population (and style) map")
    p.add_argument("input", help="RoadGraph JSON file")
    p.add_argument("--map-file", action="append", metavar="KIND=FILE.npz", required=True,
                   help="population map (required) and style map (suburb districts), repeatable")
    p.add_argument("-o", "--output", help="output RoadGraph JSON (default: <input>.annotated.json)")
    p.set_defaults(func=cmd_annotate)

    p = sub.add_parser("ground", help="3D ground mesh (.osgt) from maps, cut around a network's roads")
    p.add_argument("output", nargs="?", help="output .osgt (default: scene.osgt)")
    p.add_argument("--map-file", action="append", metavar="KIND=FILE.npz", required=True,
                   help="elevation map (required) and terrain map (colors), repeatable")
    p.add_argument("--xodr", help="built .xodr of a draped network: the ground is cut around its roads "
                                  "(and its sidecar's junction fills), with bridge structures")
    p.add_argument("--graph", help="RoadGraph JSON, for --buildings")
    p.add_argument("--buildings", action="store_true", help="add the --graph's buildings")
    p.add_argument("--seed", type=int, default=cfg["seed"], help="building heights (default %(default)s)")
    p.set_defaults(func=cmd_ground)

    p = sub.add_parser("export-gltf", help="the .xodr's lanes and the scene (ground, buildings) as one "
                                           ".glb for Blender")
    p.add_argument("input", help=".xodr file (its .roadmap.json sidecar gives the junction fills)")
    p.add_argument("-o", "--output", help="output .glb (default: <input>.glb)")
    p.add_argument("--map-file", action="append", metavar="KIND=FILE.npz",
                   help="elevation map for the ground (cut around the roads; needs a draped network) "
                        "and terrain map (colors), repeatable; without one: no ground")
    p.add_argument("--graph", help="RoadGraph JSON the .xodr was built from, for --buildings")
    p.add_argument("--buildings", action="store_true", help="add the --graph's buildings")
    p.add_argument("--seed", type=int, default=cfg["seed"],
                   help="building heights and car routes (default %(default)s)")
    p.add_argument("--cars", type=int, metavar="N",
                   help=f"N cars driving through the .glb (animated) (default: traffic.cars, "
                        f"{section(cfg, 'traffic')['cars']})")
    p.set_defaults(func=cmd_export_gltf)

    p = sub.add_parser("maps", help="list map generators (terrain, elevation, population)")
    p.set_defaults(func=cmd_maps)

    p = sub.add_parser("map", help="generate one input map (.npz + .png)")
    kinds = p.add_subparsers(dest="kind", required=True)
    grid = cfg["maps"]["grid"]
    for kind in MAP_KINDS:
        k = kinds.add_parser(kind, help=f"generate a {kind} map")
        names = k.add_subparsers(dest="map_generator", required=True)
        for name in map_generator_names(kind):
            gen = get_map_generator(kind, name)
            m = names.add_parser(name, help=gen.description)
            m.add_argument("--seed", type=int, default=cfg["seed"], help="(default %(default)s)")
            m.add_argument("--params", help="YAML with parameter values (or preset: + params:)")
            m.add_argument("--preset", choices=presets_of(gen.params_type) or None,
                           help="start from a named parameter set")
            m.add_argument("--set", action="append", metavar="KEY=VALUE",
                           help="override one parameter (repeatable), e.g. --set water_fraction=0.3")
            m.add_argument("--origin", type=float, nargs=2, metavar=("X", "Y"),
                           help=f"lower-left corner [m] (default {grid['origin']})")
            m.add_argument("--size", type=float, nargs=2, metavar=("W", "H"),
                           help=f"[m] (default {grid['size']})")
            m.add_argument("--cell-size", type=float, help=f"[m] (default {grid['cell_size']})")
            m.add_argument("--graph", help="RoadGraph JSON to draw on the preview")
            if kind != MAP_KINDS[0]:
                earlier = MAP_KINDS[:MAP_KINDS.index(kind)]
                m.add_argument("--on", action="append", metavar="KIND=FILE.npz",
                               help=f"build on an earlier map of the pipeline (repeatable; "
                                    f"kind in {', '.join(earlier)}), e.g. --on terrain=out/coast.npz")
            m.add_argument("-o", "--output",
                           help="output prefix; writes <prefix>.npz and .png "
                                "(default: <kind>_<name>[_<preset>]_s<seed>)")
            m.set_defaults(func=cmd_map)

    p = sub.add_parser("plot-map", help="render a map .npz to an image")
    p.add_argument("input", help="map .npz written by map/pipeline")
    p.add_argument("output", nargs="?", help="output image (default: <input>.png)")
    p.add_argument("--graph", help="RoadGraph JSON to draw on top")
    p.set_defaults(func=cmd_plot_map)

    p = sub.add_parser("view", help="open an .xodr in esmini's odrviewer")
    p.add_argument("input", help=".xodr file")
    p.add_argument("--density", type=float, default=esmini["view_density"],
                   help="cars per 100 m (default %(default)s)")
    p.add_argument("--scenegraph", help="3D model to show with the roads, e.g. <prefix>_buildings.osgt "
                                        "or <prefix>_scene.osgt (ground + buildings)")
    p.add_argument("--duration", type=float,
                   help="close the viewer after this many seconds [s] (default: when closed)")
    p.add_argument("--screenshot", metavar="PNG",
                   help="render one still image with esmini instead of opening the viewer "
                        "(no window needed: uses xvfb-run without a display); no cars")
    p.add_argument("--camera", metavar="X,Y,Z[,H,P]",
                   help="--screenshot camera position [m] and heading, pitch [rad] "
                        "(default: straight down over the whole network)")
    p.add_argument("--at", type=float, default=0.3, help="--screenshot time [s] (default %(default)s)")
    p.set_defaults(func=cmd_view)

    p = sub.add_parser(
        "drive-check", help="drive every junction movement with esmini's RoadManager"
    )
    p.add_argument("input", help=".xodr file written by build-xodr (needs its .roadmap.json)")
    p.set_defaults(func=cmd_drive_check)

    p = sub.add_parser("metrics", help="geometry metrics of .xodr files (curvature, lateral "
                                       "acceleration, two-road junctions), network metrics of "
                                       "graphs and a build-failure sweep")
    p.add_argument("inputs", nargs="*", help=".xodr files to measure")
    p.add_argument("--graph", action="append", metavar="JSON",
                   help="RoadGraph JSON whose network metrics (junction legs, skew, CNR, "
                        "orientation entropy, blocks) to report, repeatable")
    p.add_argument("--json", metavar="OUT", help="write the full report as JSON")
    p.add_argument("--hd", action=argparse.BooleanOptionalAction, default=None,
                   help="also count the .xodr files' HD-map content: lane types, road marks, "
                        "signals, objects, controllers (and junction control from the sidecar); "
                        "with --sweep, build the sweep's networks with HD maps (annotate, fit, build); "
                        "default: hdmap.enabled in the config")
    p.add_argument("--sweep", type=int, metavar="N",
                   help="also generate N networks (seeds --first-seed.. , maps as pipeline --maps) "
                        "and count how many the builder rejects")
    p.add_argument("--first-seed", type=int, default=0, help="first sweep seed (default %(default)s)")
    p.add_argument("--jobs", type=int, default=0,
                   help="sweep networks built in parallel; 0 = one per CPU (default %(default)s)")
    p.add_argument("--generator", default="lsystem", choices=generator_names(),
                   help="sweep generator (default %(default)s)")
    p.add_argument("--preset", default="city", help="sweep generator preset (default %(default)s)")
    p.set_defaults(func=cmd_metrics)

    return parser


def _add_generator_args(p: argparse.ArgumentParser, name: str, cfg: dict) -> None:
    """Flags shared by every generator."""
    gen = get_generator(name)
    p.add_argument("--seed", type=int, default=cfg["seed"], help="(default %(default)s)")
    p.add_argument("--params", help="YAML with parameter values (or preset: + params:)")
    p.add_argument("--set", action="append", metavar="KEY=VALUE",
                   help="override one parameter (repeatable), e.g. --set rotation_deg=15")
    p.add_argument("--map-file", action="append", metavar="KIND=FILE.npz",
                   help="input map to use, written by `map` or a pipeline (repeatable), "
                        "e.g. --map-file terrain=out/coast.npz")
    p.add_argument("--flat", action="store_true",
                   help="keep the roads flat even with an elevation map (no heights in the graph)")
    presets = presets_of(gen.params_type)
    p.add_argument("--preset", choices=presets or None, help="start from a named parameter set")


def _add_pipeline_map_args(p: argparse.ArgumentParser, cfg: dict) -> None:
    defaults = cfg["maps"]["pipeline"]
    p.add_argument("--maps", action="store_true",
                   help="generate terrain, elevation (on the terrain), population (on both) and, "
                        "for lsystem's field goal, style (on all three) maps first and grow the "
                        "network on them (lsystem); other generators get them for reference only "
                        f"({', '.join(f'{k}: {v}' for k, v in defaults.items())})")
    for kind in MAP_KINDS:
        p.add_argument(f"--{kind}", choices=map_generator_names(kind), metavar="NAME",
                       help=f"generate a {kind} map with this generator (lsystem grows on it) "
                            f"({', '.join(map_generator_names(kind))}); overrides --maps")
    p.add_argument("--map-set", action="append", metavar="KIND.KEY=VALUE",
                   help="override one map parameter (repeatable), e.g. --map-set terrain.rivers=2")


# Commands that only report or run another run: never recorded themselves.
NOT_RECORDED = frozenset({"generators", "maps", "history", "replay", "run"})
# Generator / map parameters: folded into the run's config (generators.<name>,
# maps.<kind>.<name>) instead of its args.
PARAM_COMMANDS = ("generate", "pipeline", "map")
PARAM_DESTS = frozenset({"preset", "params", "set", "map_set"})
GLOBAL_DESTS = frozenset({"cfg", "func", "config_file", "verbose", "note", "no_history"})
HASH_ARG = re.compile(r"[0-9a-fA-F]{4,64}")
GLOBAL_VALUE_FLAGS = ("--note",)  # global flags that take a value
# Generators that no longer exist, for a clear message when an old run is replayed.
REMOVED_GENERATORS = {
    "manhattan": "the manhattan generator was removed in stage C; lsystem grows the same grids "
                 "(--preset manhattan_like, or --set oneway_pattern=... boundary=ring)",
}


def store_of(cfg: dict) -> Optional[RunStore]:
    """The run folders from config (history.dir) or $KADMOS_HISTORY; None if off."""
    return RunStore.from_env(cfg["history"]["dir"])


def cmd_history(args: argparse.Namespace) -> int:
    store = store_of(args.cfg)
    if store is None:
        log.info("run history is off")
        return 0
    runs = store.runs()
    if args.grep:
        runs = [r for r in runs if args.grep in r.note or args.grep in r.command_line()]
    for r in runs:
        print(f"{r.hash}  {r.note}" if r.note else r.hash)
        print(f"    {r.command_line()}")
    log.info("%d runs in %s", len(runs), store.root)
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    store = store_of(args.cfg)
    if store is None:
        raise SystemExit("error: run history is off")
    try:
        run = store.get(args.hash)
    except (KeyError, ValueError) as e:
        raise SystemExit(f"error: {e.args[0]}") from e
    if args.show:
        print(run.command_line())
        print(f"(run config and outputs in {run.path})")
        return 0
    log.info("replaying %s: %s", run.hash, run.command_line())
    return execute(run.spec, args.note or run.note, not args.no_history, run.cli)[0]


def cmd_run(args: argparse.Namespace) -> int:
    try:
        spec, data = load_spec(args.file)
    except (OSError, ValueError, yaml.YAMLError) as e:
        raise SystemExit(f"error: {e}") from e
    cli = data.get("cli") or f"python -m cli run {args.file}"
    return execute(spec, args.note or data.get("note"), not args.no_history, cli)[0]


def _subparsers(parser: argparse.ArgumentParser) -> Optional[argparse._SubParsersAction]:
    return next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)


def _own_actions(parser: argparse.ArgumentParser) -> list[argparse.Action]:
    return [a for a in parser._actions
            if not isinstance(a, (argparse._SubParsersAction, argparse._HelpAction))]


def _command_parsers(parser: argparse.ArgumentParser, command: Sequence[str]
                     ) -> list[tuple[str, argparse.ArgumentParser]]:
    """(subparsers dest, parser) for each word of command, e.g. pipeline lsystem."""
    out, p = [], parser
    for word in command:
        sub = _subparsers(p)
        if sub is None or word not in sub.choices:
            raise SystemExit(f"error: unknown command {' '.join(command)!r}")
        p = sub.choices[word]
        out.append((sub.dest, p))
    if _subparsers(p) is not None:
        raise SystemExit(f"error: incomplete command {' '.join(command)!r}")
    return out


def _fold_params(args: argparse.Namespace, config: dict) -> None:
    """--preset, --params, --set and --map-set into the run's config."""
    if args.command == "map":
        keys = ("maps", args.kind, args.map_generator)
        params_type = get_map_generator(args.kind, args.map_generator).params_type
    else:
        keys = ("generators", args.generator)
        params_type = get_generator(args.generator).params_type
    sec = config
    for key in keys:
        sec = sec.setdefault(key, {})
    preset = sec.get("preset")
    if args.params:
        try:
            data = yaml.safe_load(Path(args.params).read_text()) or {}
        except (OSError, yaml.YAMLError) as e:
            raise SystemExit(f"error: --params: {e}") from e
        if "params" in data or "preset" in data:
            preset = data.get("preset") or preset
            data = data.get("params") or {}
        sec.update(plain(data))
    sec.update(plain(parse_set(args.set)))
    preset = args.preset or preset
    # Keep only what differs from defaults + preset: that is what this run changes.
    base = plain({**(generator_defaults(DEFAULTS, keys[1]) if keys[0] == "generators" else section(DEFAULTS, *keys)),
                  **getattr(params_type, "PRESETS", {}).get(preset, {})})
    for key in [k for k in sec if k in base and plain(sec[k]) == base[k]]:
        del sec[key]
    if preset:
        sec["preset"] = preset
    for key, value in parse_set(getattr(args, "map_set", None)).items():
        kind, sep, field = key.partition(".")
        if not sep or kind not in MAP_KINDS:
            raise SystemExit(f"error: --map-set expects <kind>.<key>=value with kind in {MAP_KINDS}")
        name = getattr(args, kind, None) or args.cfg["maps"]["pipeline"][kind]
        config.setdefault("maps", {}).setdefault(kind, {}).setdefault(name, {})[field] = plain(value)


def _prune(config: dict) -> dict:
    """Without empty mappings."""
    out = {}
    for key, value in config.items():
        if isinstance(value, dict):
            value = _prune(value)
            if not value:
                continue
        out[key] = value
    return out


def compile_spec(parser: argparse.ArgumentParser, args: argparse.Namespace) -> dict:
    """The run's spec from parsed arguments: command, the args that differ from their
    defaults and the config that differs from defaults.yaml (--config and the
    parameter options folded in)."""
    command, p = [], parser
    while (sub := _subparsers(p)) is not None:
        command.append(getattr(args, sub.dest))
        p = sub.choices[command[-1]]
    config = diff(args.cfg, DEFAULTS)
    config.pop("history", None)
    folded = PARAM_DESTS if command[0] in PARAM_COMMANDS else frozenset()
    if folded:
        _fold_params(args, config)
    run_args = {}
    for _, sub_parser in _command_parsers(parser, command):
        for a in _own_actions(sub_parser):
            value = getattr(args, a.dest)
            if a.dest not in folded and a.dest not in GLOBAL_DESTS and value != a.default:
                run_args[a.dest] = value
    return plain({"command": command, "args": run_args, "config": _prune(config)})


def _check_params(config: dict) -> None:
    """Keys of params sections must be fields of their params class (or preset)."""
    sections = [(f"generators.{g}", get_generator, (g,), sec)
                for g, sec in (config.get("generators") or {}).items()]
    sections += [(f"maps.{kind}.{name}", get_map_generator, (kind, name), sec)
                 for kind in MAP_KINDS for name, sec in ((config.get("maps") or {}).get(kind) or {}).items()]
    for where, get, names, sec in sections:
        try:
            fields = {f.name for f in dataclasses.fields(get(*names).params_type)}
        except (KeyError, ValueError) as e:
            raise SystemExit(f"error: config {where}: {e}") from e
        unknown = set(sec or {}) - fields - {"preset"}
        if unknown:
            raise SystemExit(f"error: unknown config keys under {where}: {sorted(unknown)}")


def namespace_for(parser: argparse.ArgumentParser, spec: dict) -> argparse.Namespace:
    """The parsed arguments of a spec: parser defaults, then its args."""
    ns: dict = {}
    for a in _own_actions(parser):
        ns[a.dest] = a.default
    ns.update(parser._defaults)
    actions: dict[str, argparse.Action] = {}
    for dest, p in _command_parsers(parser, spec["command"]):
        ns[dest] = p.prog.split()[-1]
        for a in _own_actions(p):
            ns[a.dest] = a.default
            actions[a.dest] = a
        ns.update(p._defaults)
    folded = PARAM_DESTS if spec["command"][0] in PARAM_COMMANDS else frozenset()
    name = " ".join(spec["command"])
    for dest, value in (spec.get("args") or {}).items():
        if dest not in actions or dest in folded:
            hint = " (generator parameters go under config)" if dest in folded else ""
            raise SystemExit(f"error: {name}: unknown argument {dest!r}{hint}")
        choices = actions[dest].choices
        if choices and value is not None and any(v not in choices for v in
                                                 (value if isinstance(value, list) else [value])):
            raise SystemExit(f"error: {name}: {dest} {value!r} not in {sorted(choices)}")
        ns[dest] = value
    for dest, a in actions.items():
        if a.required and ns.get(dest) is None:
            raise SystemExit(f"error: {name}: argument {dest!r} is required")
    return argparse.Namespace(**ns)


def execute(spec: dict, note: Optional[str] = None, record: bool = True,
            cli: Optional[str] = None) -> tuple[int, Optional[str]]:
    """Run a spec; (exit code, run hash). A recorded run writes into out/<hash>/,
    which only exists if the command succeeded."""
    for name in [*spec["command"], *((spec.get("config") or {}).get("generators") or {})]:
        if name in REMOVED_GENERATORS:
            raise SystemExit(f"error: {name}: {REMOVED_GENERATORS[name]}")
    try:
        cfg = with_overrides(spec["config"])
    except ValueError as e:
        raise SystemExit(f"error: config: {e}") from e
    _check_params(spec["config"])
    args = namespace_for(build_parser(cfg), spec)
    args.cfg, args.spec, args.run_dir = cfg, spec, None
    store = store_of(cfg) if record else None
    if store is None:
        return args.func(args), None
    h = run_hash(spec)
    args.run_dir = store.begin(h)
    try:
        rc = args.func(args)
    except BaseException:
        store.discard(args.run_dir)
        raise
    if rc != 0:
        store.discard(args.run_dir)
        return rc, None
    folder = store.commit(h, args.run_dir, spec, note, cli)
    log.info("run %s: %s", h, folder)
    return 0, h


def _bare_hash(argv: list[str], commands: Sequence[str]) -> list[str]:
    """`cli HASH ...` -> `cli replay HASH ...`."""
    k = 0
    while k < len(argv) and argv[k].startswith("-"):
        k += 2 if argv[k] in GLOBAL_VALUE_FLAGS else 1
    if k < len(argv) and argv[k] not in commands and HASH_ARG.fullmatch(argv[k]):
        return [*argv[:k], "replay", *argv[k:]]
    return argv


def _typed(argv: list[str]) -> str:
    """The command as typed, without the flags that don't change its result."""
    strip = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    strip.add_argument("-v", "--verbose", action="store_true")
    strip.add_argument("--note")
    strip.add_argument("--no-history", action="store_true")
    _, argv = strip.parse_known_args(argv)
    return " ".join(["python -m cli", *(_quote(a) for a in argv)])


def _quote(arg: str) -> str:
    return arg if arg and all(c.isalnum() or c in "-_./=:,[]+" for c in arg) else repr(arg)


def run_argv(argv: Optional[Sequence[str]] = None) -> tuple[int, Optional[str]]:
    """Run one command line; (exit code, run hash or None)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    # Read --config first: the parser's defaults (and --help) depend on it.
    pre = argparse.ArgumentParser(add_help=False)
    add_config_arg(pre)
    known, rest = pre.parse_known_args(argv)
    try:
        config = load_config(known.config_file)
    except (OSError, ValueError, yaml.YAMLError) as e:
        raise SystemExit(f"error: --config: {e}") from e
    parser = build_parser(config)
    rest = _bare_hash(rest, list(_subparsers(parser).choices))
    args = parser.parse_args(rest)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if args.command in NOT_RECORDED:
        return args.func(args), None
    return execute(compile_spec(parser, args), args.note, not args.no_history, _typed(argv))


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run one command line."""
    return run_argv(argv)[0]


if __name__ == "__main__":
    raise SystemExit(main())
