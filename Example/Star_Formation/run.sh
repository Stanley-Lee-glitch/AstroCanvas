#!/bin/bash
#SBATCH --job-name=star_formation
#SBATCH --output=star_formation_%j.out
#SBATCH --error=star_formation_%j.err
#SBATCH --cpus-per-task=24
#SBATCH --mem=100G

# Star Formation, headless, in one job: the backend (pipeline.json) exports the snapshots in Data/ to
# Output/Star_Formation_level_<L>/ while Blender renders each frame as soon as it is ready (with the
# tracking camera, once the whole export is done: the automatic camera track needs every frame).
#   sbatch run.sh            (or: bash run.sh)
# Renders go to Blender_Plot/frame_XXXX.png. Logs: Output/backend.log, Blender_Plot/blender.log.
#
# Settings (environment variables):
#   BLENDER        path to the Blender 4.2+ executable
#   PYTHON         Python with yt + openvdb for the backend
#   VIEW           camera.view of blender.json (track, or a fixed view: full, mid, inner, core)
#   FORM_VALUE, ZOOM_SNAPSHOTS   override the automatic camera track (sequence.json camera_track)
#   BLENDER_SET    more blender.json changes for this run, e.g. BLENDER_SET="objects.field_lines.enabled=true"
#   SKIP_BACKEND=1 only render frames that are already in Output/

set -u
cd "$(dirname "$0")"

BLENDER=${BLENDER:-../../../code/blender-4.2.0-linux-x64/blender}
PYTHON=${PYTHON:-python}
export PYTHONUNBUFFERED=1
mkdir -p Output Blender_Plot

# blender.json changes from the environment (--set key=value for ../../blender_scene.py)
BSET=()
[ -n "${VIEW:-}" ] && BSET+=(--set "camera.view=$VIEW")
[ -n "${FORM_VALUE:-}" ] && BSET+=(--set "camera.form_value=$FORM_VALUE")
[ -n "${ZOOM_SNAPSHOTS:-}" ] && BSET+=(--set "camera.zoom_snapshots=$ZOOM_SNAPSHOTS")
for s in ${BLENDER_SET:-}; do BSET+=(--set "$s"); done

# The pipeline writes the camera track (sequence.json camera_track) when the export ends, and its
# automatic settings depend on every frame, so the tracking camera renders after the export.
TRACK=1; [ -n "${VIEW:-}" ] && [ "$VIEW" != "track" ] && TRACK=0

# The export rewrites Output/sequence.json after every finished frame.
done_frames() { "$PYTHON" -c "import json; print(' '.join(str(f['frame']) for f in json.load(open('Output/sequence.json'))['frames']))" 2>/dev/null; }
frame_done() { [[ " $(done_frames) " == *" $1 "* ]]; }
last_frame() { done_frames | tr ' ' '\n' | sort -n | tail -1; }

if [ "${SKIP_BACKEND:-0}" = "1" ]; then
    BACKEND_PID=""
else
    # old frames would look finished to the loop below, so start from an empty Output/
    rm -rf Output/Star_Formation_* Output/frame_* Output/sequence.json Output/.export_done
    ( "$PYTHON" -u ../../cli.py run pipeline.json > Output/backend.log 2>&1; echo $? > Output/.export_done ) &
    BACKEND_PID=$!
    echo "Backend export started (pid $BACKEND_PID), log: Output/backend.log"
fi

export_running() { [ -n "$BACKEND_PID" ] && [ ! -f Output/.export_done ]; }

frame=0
while true; do
    if export_running && { [ "$TRACK" = 1 ] || ! frame_done $frame; }; then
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
    GALLIUM_DRIVER=llvmpipe "$BLENDER" -b --factory-startup -E CYCLES \
        --python ../../blender_scene.py -o "//Blender_Plot/frame_" -f "$frame" -- blender.json --set "frames.start=$frame" --set "frames.end=$frame" "${BSET[@]}" >> Blender_Plot/blender.log 2>&1 \
        || echo "  Blender failed on frame $frame (see Blender_Plot/blender.log)"
    frame=$((frame + 1))
done

if [ -n "$BACKEND_PID" ]; then
    wait "$BACKEND_PID"
    echo "Backend exit code: $(cat Output/.export_done)"
fi
echo "Done: $(ls Blender_Plot/frame_*.png 2>/dev/null | wc -l) frames in Blender_Plot/"
