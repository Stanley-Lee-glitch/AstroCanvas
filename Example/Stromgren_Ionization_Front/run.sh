#!/bin/bash
#SBATCH --job-name=stromgren
#SBATCH --output=stromgren_%j.out
#SBATCH --error=stromgren_%j.err
#SBATCH --cpus-per-task=24
#SBATCH --mem=32G

# Stromgren, headless, in one job: the backend (pipeline.json) exports the snapshots in Data/ to
# Output/Stromgren/ while Blender renders each frame as soon as it is ready.
#   sbatch run.sh            (or: bash run.sh)
# Renders go to Render/Stromgren_XXXX.png. Logs: Output/backend.log, Render/blender.log.
#
# Settings (environment variables):
#   BLENDER        path to the Blender 4.2+ executable
#   PYTHON         Python with yt + openvdb for the backend
#   RES            render size, e.g. RES=400,300 for a quick test (default 800,600)
#   SKIP_BACKEND=1 only render what is already in Output/Stromgren/
#   REUSE_LAYERS=1 with SKIP_BACKEND=1: only redo the colour composite (objects.shells.reuse_layers in blender.json)
#   BLENDER_SET    more blender.json changes for this run, e.g. BLENDER_SET="objects.shells.samples=16"

set -u
cd "$(dirname "$0")"

BLENDER=${BLENDER:-../../../code/blender-4.2.0-linux-x64/blender}
PYTHON=${PYTHON:-python}
export PYTHONUNBUFFERED=1
OUT=Output/Stromgren
mkdir -p "$OUT" Render

# blender.json changes from the environment (--set key=value for ../../blender_scene.py)
BSET=()
[ -n "${RES:-}" ] && BSET+=(--set "render.resolution=[$RES]")
[ "${REUSE_LAYERS:-0}" = "1" ] && BSET+=(--set "objects.shells.reuse_layers=true")
for s in ${BLENDER_SET:-}; do BSET+=(--set "$s"); done

# The export rewrites Output/sequence.json after every finished frame.
done_frames() { "$PYTHON" -c "import json; print(' '.join(str(f['frame']) for f in json.load(open('Output/sequence.json'))['frames']))" 2>/dev/null; }
frame_done() { [[ " $(done_frames) " == *" $1 "* ]]; }
last_frame() { done_frames | tr ' ' '\n' | sort -n | tail -1; }

if [ "${SKIP_BACKEND:-0}" = "1" ]; then
    BACKEND_PID=""
else
    # old frames would look finished to the loop below, so start from an empty output folder
    rm -rf "$OUT" Output/sequence.json Output/.export_done
    ( "$PYTHON" -u ../../cli.py run pipeline.json > Output/backend.log 2>&1; echo $? > Output/.export_done ) &
    BACKEND_PID=$!
    echo "Backend export started (pid $BACKEND_PID), log: Output/backend.log"
fi

export_running() { [ -n "$BACKEND_PID" ] && [ ! -f Output/.export_done ]; }

frame=0
while true; do
    if export_running && ! frame_done $frame; then
        sleep 10
        continue
    fi
    if ! frame_done $frame; then
        # no such frame: a gap that is still being interpolated, or the end of the run
        if export_running; then sleep 10; continue; fi
        last=$(last_frame)
        if [ -z "$last" ] || [ "$frame" -gt "$last" ]; then break; fi
        echo "Frame $frame: not exported (missing snapshot), skipped"
        frame=$((frame + 1)); continue
    fi
    echo "Rendering frame $frame"
    GALLIUM_DRIVER=llvmpipe "$BLENDER" -b --factory-startup \
        --python ../../blender_scene.py -- blender.json --set "frames.start=$frame" --set "frames.end=$frame" "${BSET[@]}" >> Render/blender.log 2>&1 \
        || echo "  Blender failed on frame $frame (see Render/blender.log)"
    frame=$((frame + 1))
done

if [ -n "$BACKEND_PID" ]; then
    wait "$BACKEND_PID"
    echo "Backend exit code: $(cat Output/.export_done)"
fi
echo "Done: $(ls Render/Stromgren_*.png 2>/dev/null | wc -l) frames in Render/"
