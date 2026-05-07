# RadarsMonitor

RadarsMonitor is a tactical vehicle monitoring UI and runtime stack. It combines
live camera display, radar/inference/motion telemetry, process supervision, and
recording metadata around a production manager.

## Current Working Run

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim --run-root /tmp/radarsmonitor_live --log-level INFO
```

This is the primary operator/integration path. It generates a run directory,
starts the selected child processes, and launches the tactical UI.

For headless process debugging:

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim --run-root /tmp/radarsmonitor_live --no-ui --log-level INFO
```

## Key Docs

- `AI_PROJECT_CONTEXT.md`: project onboarding map for AI agents and developers.
- `PROCESS_ZMQ_CONTRACTS.md`: process-by-process ZMQ message contracts.
- `FINAL_ARCHITECTURE_PLAN.md`: architecture plan and phased implementation notes.

## Important Paths

- `production/manager/`: runtime generation and process supervision.
- `production/inference/`: simulated and DeepStream RTSP inference process.
- `production/radar/`: radar simulator and external radar wrapper.
- `production/recorder/`: recorder simulator and stream-mask behavior.
- `tactical_ui/`: PyQt operator UI.
- `video_holes/`: native video-hole display system.
- `configs/`: DeepStream configs, labels, and current model artifacts.

## Current Limits

Real radar hardware, real recorder binary integration, plug-and-play model
testing, and final UI cosmetics are still active next steps. See
`PROCESS_ZMQ_CONTRACTS.md` for what is implemented, tested, missing, or only
reserved.

