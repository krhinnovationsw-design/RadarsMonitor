#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

export PYTHONPATH="$PWD:$PWD/tactical_ui:${PYTHONPATH:-}"
mkdir -p /tmp/radarsmonitor
rm -f /tmp/radarsmonitor/current_layout_snapshot.json

LOG_DIR="${LOG_DIR:-logs/video_holes_v1_$(date +%Y%m%d_%H%M%S)}"
mkdir -p "$LOG_DIR"

echo "Starting Tactical UI Video Holes V1"
echo "No nvcompositor. No old full-screen production video host."
echo "Direct nveglglessink per visible UI video region."
echo "Logs: $LOG_DIR"

python run_tactical_ui_video_holes_v1.py --runtime runtime.yaml --max-holes "${RADARS_MAX_HOLES:-16}" ${RADARS_START_SIM:+--start-sim} --log-level INFO 2>&1 | tee "$LOG_DIR/video_holes_v1.log"
