#!/bin/bash
#SBATCH --job-name=planet_impact
#SBATCH --output=planet_impact_%j.out
#SBATCH --error=planet_impact_%j.err
#SBATCH --cpus-per-task=24
#SBATCH --mem=64G

# Planet Impact, headless, in one job: the backend (pipeline.json) exports the snapshots in Data/ to Output/
# while Blender renders each frame as soon as it is ready.
#   sbatch run.sh            (or: bash run.sh)
# Renders go to Blender_Plot/frame_XXXX.png. Logs: Output/backend.log, Blender_Plot/blender.log.
# Interactive alternative: open Planet_Impact.blend (the Blender script is inside it) and
# press Run Script once the backend has finished.
#
# Settings (environment variables):
#   BLENDER        path to the Blender 4.2+ executable
#   PYTHON         Python with yt + openvdb for the backend
#   RES, BOX, THRESHOLD  override the planet_impact layer in pipeline.json
#   FRAME_START, FRAME_END  frame range for the backend (pipeline.json) and for Blender
#   CAM_TARGET, CAM_DIST, CAM_ELEV, CAM_AZ, SAMPLES   passed to Planet_Impact_Blender.py
#   SKIP_BACKEND=1 only render frames that are already in Output/

set -u
cd "$(dirname "$0")"

BLENDER=${BLENDER:-../../../code/blender-4.2.0-linux-x64/blender}
PYTHON=${PYTHON:-python}
export PYTHONUNBUFFERED=1
mkdir -p Output Blender_Plot

done_frames() { "$PYTHON" -c "import json; print(' '.join(str(f['frame']) for f in json.load(open('Output/sequence.json'))['frames']))" 2>/dev/null; }
frame_done() { [[ " $(done_frames) " == *" $1 "* ]]; }
last_frame() { done_frames | tr ' ' '\n' | sort -n | tail -1; }

if [ "${SKIP_BACKEND:-0}" = "1" ]; then
    BACKEND_PID=""
else
    rm -rf Output/Impact_* Output/sequence.json Output/.export_done
    ARGS=()
    [ -n "${RES:-}" ] && ARGS+=(--set "layers.0.res=$RES")
    [ -n "${BOX:-}" ] && ARGS+=(--set "layers.0.box=$BOX")
    [ -n "${THRESHOLD:-}" ] && ARGS+=(--set "layers.0.threshold=$THRESHOLD")
    [ -n "${FRAME_START:-}" ] && ARGS+=(--start "$FRAME_START")
    [ -n "${FRAME_END:-}" ] && ARGS+=(--end "$FRAME_END")
    ( "$PYTHON" -u ../../cli.py run pipeline.json "${ARGS[@]}" > Output/backend.log 2>&1; echo $? > Output/.export_done ) &
    BACKEND_PID=$!
    echo "Backend export started (pid $BACKEND_PID), log: Output/backend.log"
fi

export_running() { [ -n "$BACKEND_PID" ] && [ ! -f Output/.export_done ]; }

frame=${FRAME_START:-0}
while true; do
    if ! frame_done $frame; then
        if export_running; then sleep 10; continue; fi
        last=$(last_frame)
        if [ -z "$last" ] || [ "$frame" -gt "$last" ]; then break; fi
        echo "Frame $frame: not exported, skipped"
        frame=$((frame + 1)); continue
    fi
    echo "Rendering frame $frame"
    FRAME_START=$frame FRAME_END=$frame "$BLENDER" -b --factory-startup -E CYCLES \
        --python Planet_Impact_Blender.py -o "//Blender_Plot/frame_" -f "$frame" >> Blender_Plot/blender.log 2>&1 \
        || echo "  Blender failed on frame $frame (see Blender_Plot/blender.log)"
    frame=$((frame + 1))
done

if [ -n "$BACKEND_PID" ]; then
    wait "$BACKEND_PID"
    echo "Backend exit code: $(cat Output/.export_done)"
fi
echo "Done: $(ls Blender_Plot/frame_*.png 2>/dev/null | wc -l) frames in Blender_Plot/"
