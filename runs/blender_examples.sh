#!/usr/bin/env bash
# Blender scenes of the examples in examples.sh, ready to present: one command
# downloads what is missing, builds the city, exports it with cars and saves a
# .blend with sky, textures, trees and camera. Run from anywhere on the host:
#
#   bash runs/blender_examples.sh hill_town            # one example (or several names)
#   bash runs/blender_examples.sh                      # all examples
#   OPEN=1 bash runs/blender_examples.sh hill_town     # then open it in Blender
#   FOLLOW=3 bash runs/blender_examples.sh city        # scene camera rides behind car 3
#   RENDER=1 bash runs/blender_examples.sh city        # also render a .png (eevee)
#   CARS=40 bash runs/blender_examples.sh city         # cars driving (default 20; CARS=0: none)
#
# Per example:
#   1. the textures, sky and vehicle models: scripts/fetch_textures.py and
#      scripts/fetch_vehicles.py (once per checkout; kept when already there);
#   2. the city: the newest run folder holding <name>.xodr, else the
#      example's `pipeline` run from examples.sh (in the dev container);
#   3. `export-gltf` of its .xodr with its maps, graph and buildings, trees on
#      the green land and CARS animated cars (same seed as the run);
#   4. Blender with scripts/blender_scene.py: sky, tiling variation, water
#      waves, tree instancing, camera, the vehicle credits; saved as .blend.
#
# Outputs: out/blender/<name>.glb, .blend (and .png). Blender is the Flatpak
# (BLENDER overrides the command); paths are absolute, the sandbox does not
# see /tmp. The vehicle models are CC BY: credit their authors when you show
# renders (the .blend keeps the list in its text block "Credits").
set -u
cd "$(dirname "$0")/.."
ROOT=$PWD
BLENDER=${BLENDER:-flatpak run org.blender.Blender}
DEST=out/blender
CARS=${CARS-20}
# shellcheck source=examples.sh
source runs/examples.sh   # EXAMPLES and _run only
mkdir -p "$DEST"

# The newest run folder holding <name>.xodr (ls -t: by time; names are hashes).
_latest() {
    ls -dt out/*/ 2>/dev/null | while read -r d; do [ -f "$d/$1.xodr" ] && echo "${d%/}"; done | head -1
}

assets() {
    echo "== assets (textures, sky, vehicle models)"
    python3 scripts/fetch_textures.py 2>&1 | grep -E "ERROR|downloading|wrote" || true
    python3 scripts/fetch_vehicles.py 2>&1 | grep -E "ERROR|downloading|wrote" || true
    [ -f assets/textures/manifest.json ] || echo "   no textures: plain colours"
    [ -f assets/vehicles/manifest.json ] || echo "   no vehicle models: low-poly cars"
}

export_one() {
    local name=$1 note=$2 args=$3 dir seed glb maps=()
    dir=$(_latest "$name")
    if [ -z "$dir" ]; then
        echo "== $name: no run yet, generating it"
        # shellcheck disable=SC2086
        _run dev --note "$note" pipeline $args -o "$name"
        dir=$(_latest "$name")
        [ -z "$dir" ] && { echo "pipeline failed: $name"; return 1; }
    fi
    # the run's seed: building heights and trees match the pipeline's (its default is 0)
    seed=$(grep -oE -- "--seed [0-9]+" <<< "$args" | grep -oE "[0-9]+$")
    for kind in elevation terrain; do
        [ -f "$dir/${name}_$kind.npz" ] && maps+=(--map-file "$kind=$dir/${name}_$kind.npz")
    done
    glb=$DEST/$name.glb
    echo "== $name ($dir, $CARS cars)"
    docker compose run --rm -T dev python -m cli --no-history export-gltf "$dir/$name.xodr" -o "$glb" \
        "${maps[@]}" --graph "$dir/$name.json" --buildings --seed "${seed:-0}" --cars "$CARS" \
        2>&1 | grep -E "error|ERROR|wrote|trees:|traffic: [0-9]" || true
    [ -f "$glb" ] || { echo "export failed: $name"; return 1; }
    local extra=()
    [ -n "${RENDER:-}" ] && extra+=(--render "$ROOT/$DEST/$name.png")
    [ -n "${FOLLOW:-}" ] && [ "$CARS" -gt 0 ] && extra+=(--follow "$FOLLOW")
    # shellcheck disable=SC2086
    $BLENDER -b --python "$ROOT/scripts/blender_scene.py" -- "$ROOT/$glb" \
        --blend "$ROOT/$DEST/$name.blend" "${extra[@]}" 2>&1 \
        | grep -E "Error|error|^kadmos scene|^saved|^rendered" || true
    [ -f "$DEST/$name.blend" ] || { echo "blender failed: $name"; return 1; }
    echo "   $DEST/$name.blend"
    LAST=$ROOT/$DEST/$name.blend
}

assets
failed=()
LAST=
for entry in "${EXAMPLES[@]}"; do
    IFS='|' read -r name note args <<< "$entry"
    if [ $# -gt 0 ]; then
        printf '%s\n' "$@" | grep -qxF "$name" || continue
    fi
    rm -f "$DEST/$name.glb" "$DEST/$name.blend"
    export_one "$name" "$note" "$args" || failed+=("$name")
done
if [ $# -gt 0 ] && [ -z "$LAST" ] && [ ${#failed[@]} -eq 0 ]; then
    echo "no example named: $* (see EXAMPLES in runs/examples.sh)"
    exit 1
fi
[ ${#failed[@]} -eq 0 ] || { echo "failed: ${failed[*]}"; exit 1; }
if [ -n "${OPEN:-}" ] && [ -n "$LAST" ]; then
    echo "== opening $LAST (Space plays the cars)"
    # shellcheck disable=SC2086
    $BLENDER "$LAST" >/dev/null 2>&1 &
fi
