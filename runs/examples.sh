#!/usr/bin/env bash
# Final-product examples: each is one `pipeline` run that gives a city with HD
# maps (medians, marks, signs, lights, turn lanes), a ground mesh where the
# city has input maps, and buildings, then opens it in odrviewer. Run from the
# repository root on the host:
#
#   bash runs/examples.sh            # generate all, then view each (needs a desktop)
#   NO_GUI=1 bash runs/examples.sh   # generate only
#   bash runs/examples.sh view       # view only (after a generate run)
#
# Every run gets its own folder out/<hash>/ with its outputs and run.yaml (see
# runs/README.md); replay one with `python -m cli HASH`. A view stays open
# until you close its window.
set -u
cd "$(dirname "$0")/.."

# Runs one command, shows its errors and run line, and sets RUN to its folder.
_run() {
    local service=$1 log
    shift
    log=$(docker compose run --rm -T "$service" python -m cli "$@" 2>&1)
    echo "$log" | grep -E "error|ERROR|kadmos.cli: run [0-9a-f]{12}"
    RUN=out/$(echo "$log" | grep -oE "kadmos.cli: run [0-9a-f]{12}" | tail -1 | grep -oE "[0-9a-f]{12}$")
}

# name | note | pipeline arguments (the output name is added)
EXAMPLES=(
"city|Mixed-density city on generated maps: highways, ring roads, river, hills|lsystem --preset city --maps --seed 7"
"manhattan|Manhattan grid: alternating one-way avenues and streets, ring road|lsystem --preset manhattan_like --seed 1"
"paris|Paris: star of avenues, rings, grid outside|lsystem --preset paris"
"suburb|Suburb: cul-de-sac bulbs, suburban cross-section|lsystem --preset suburb --seed 1 --cross-section suburban"
"mixed_city|Mixed city: style-map districts on generated maps|lsystem --preset mixed_city --maps --seed 1"
"hill_town|Hill town: contour streets on hilly maps|lsystem --preset hill_town --maps --seed 1"
"freeways|City with freeways and overpasses|lsystem --preset city --maps --seed 1 --set highway_crossings=separated"
"highway_corridor|Freeway corridor with a diamond interchange, lane adds and drops|lsystem --preset highway_corridor --maps --seed 1"
"city_s42|City on other maps (seed 42): its own highways, river and hills|lsystem --preset city --maps --seed 42"
"city_rural|City with the rural cross-section: wider medians, rural speeds and signs|lsystem --preset city --maps --seed 5 --cross-section rural"
"city_dense|Denser city: streets branch more often (branch_prob 0.8)|lsystem --preset city --maps --seed 9 --set branch_prob=0.8"
"city_big_blocks|City with larger blocks (200 x 120 m)|lsystem --preset city --maps --seed 3 --set block_size=[200,120]"
"paris_s7|Paris on another seed: a different star and rings|lsystem --preset paris --seed 7"
"organic_town|Organic town: the grid bent by smooth noise|lsystem --preset organic_town --seed 3"
"skewed_grid|Skewed grid: streets cross the avenues at 60-90 deg, in patches|lsystem --preset skewed_grid --seed 5"
"suburb_plain|Suburb without HD maps: the plain driving-lane network|lsystem --preset suburb --seed 7 --no-hd"
"mixed_rivers|Mixed city with three rivers and their bridges|lsystem --preset mixed_city --maps --seed 11 --map-set terrain.rivers=3"
"hill_town_s7|Hill town on other maps (seed 7)|lsystem --preset hill_town --maps --seed 7"
"highway_corridor_s42|Freeway corridor on other maps (seed 42): seed point moved off a river|lsystem --preset highway_corridor --maps --seed 42"
"manhattan_s7|Manhattan grid on another seed|lsystem --preset manhattan_like --seed 7"
)

generate() {
    local entry name note args
    for entry in "${EXAMPLES[@]}"; do
        IFS='|' read -r name note args <<< "$entry"
        echo "== $name"
        # shellcheck disable=SC2086
        _run dev --note "$note" pipeline $args -o "$name"
    done
}

view() {
    local entry name
    for entry in "${EXAMPLES[@]}"; do
        IFS='|' read -r name _ _ <<< "$entry"
        local dir
        # the newest run of this example (ls -t: by time; names are hashes)
        dir=$(ls -dt out/*/ | while read -r d; do [ -f "$d/$name.xodr" ] && echo "${d%/}"; done | head -1)
        [ -z "$dir" ] && { echo "no run for $name"; continue; }
        local scene=()
        for s in _scene.osgt _buildings.osgt; do
            [ -f "$dir/$name$s" ] && { scene=(--scenegraph "$dir/$name$s"); break; }
        done
        echo "== view $name (close the window to continue)"
        docker compose run --rm gui python -m cli --no-history view "$dir/$name.xodr" "${scene[@]}"
    done
}

# sourced (runs/blender_examples.sh reads EXAMPLES): define only, run nothing
[ "${BASH_SOURCE[0]}" = "$0" ] || return 0

case "${1:-all}" in
    view) view ;;
    *) generate; [ -n "${NO_GUI:-}" ] || view ;;
esac
