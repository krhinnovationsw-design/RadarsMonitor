# RadarsMonitor AI Agent Context

Last updated: 2026-05-07
Branch: `clean-low-resource-architecture`
Workspace: `/home/nevo/src/infer_tomer_v1/RadarsMonitor_Clean`

This file is the onboarding map for an AI agent entering this project. Read it
before making changes. It explains what RadarsMonitor is, how the codebase is
organized, what currently runs, and which contracts must be preserved.

## What This Project Is

RadarsMonitor is a tactical vehicle monitoring UI and runtime stack. It is meant
to show live camera feeds around a vehicle, overlay radar/inference/motion
metadata, supervise independent backend processes, and keep recording telemetry
and detection streams.

The current codebase is a migration toward a production architecture:

- A Python production manager owns runtime generation and process supervision.
- The tactical PyQt UI remains the operator-facing screen.
- Native GStreamer/DeepStream video windows are placed into UI "holes" instead
  of pushing video frames through Qt or ZMQ.
- ZMQ carries commands, health, metadata, and protobuf control messages.
- Raw video stays in RTSP/GStreamer/DeepStream.
- Radar, inference, motion, recorder, GPIO, bridge, and UI are separate
  processes that should be able to fail independently.

## Current Working Run

The currently useful run command is:

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim --run-root /tmp/radarsmonitor_live --log-level INFO
```

This starts the manager, generates a run directory under
`/tmp/radarsmonitor_live`, starts the child processes selected by the `sim`
profile, and launches the tactical UI process unless the profile/runtime disables
it.

Use this command as the primary manual integration path. Older smoke scripts may
exercise internal contracts, but they do not prove the real operator screen is
working.

To run headless for process-level debugging:

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim --run-root /tmp/radarsmonitor_live --no-ui --log-level INFO
```

To generate configs without launching children:

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim --run-root /tmp/radarsmonitor_live --generate-only
```

## Runtime Flow

The manager is the entrypoint for the production stack:

```text
runtime.yaml
  -> production.manager.config_generator.generate_config()
  -> /tmp/radarsmonitor_live/radarsmonitor_YYYYMMDD_HHMMSS/
       runtime.generated.yaml
       endpoints.yaml
       car_stream.generated.json
       manifest.json
       process_configs/*.json
       logs/*.log
       recordings/
       telemetry/
  -> production.manager.manager.Manager
       starts child processes
       publishes UI telemetry
       listens for UI commands
       sends protobuf init/control to radar and recorder
```

The generated runtime file is what children actually consume for that run. Treat
`runtime.yaml` as the human-owned source of truth and generated run files as
diagnostic artifacts.

## Process Architecture

```text
production.manager.manager
  -> tactical UI: run_tactical_ui_video_holes_v1.py
  -> radar: production.radar.radar_process
  -> radar bridge: production.bridge.protobuf_to_ui_json
  -> motion/IMU: production.motion.motion_process
  -> inference: production.inference.inference_process
  -> recorder: production.recorder.recorder_process
  -> GPIO: production.gpio.gpio_extender_process
```

Processes are intentionally independent. A child exit should put manager health
into a degraded state, not collapse the rest of the stack. UI commands can
start, stop, and restart selected children through the manager.

## Communication Planes

There are two ZMQ planes:

```text
JSON telemetry and commands
  manager -> UI: sys/health, video/health, radar/N/tracks,
               motion/state, cam/N/detections, ir/N/detections,
               recorder/status, sys/mask
  UI -> manager: cmd/manager JSON commands

Protobuf control/config
  manager <-> radar
  manager <-> recorder
```

The protobuf transport follows the team code pattern:

```text
[4-byte big-endian protobuf payload field number][serialized Message protobuf]
```

Do not move video frames over ZMQ. ZMQ is for metadata, control, health, and
recording streams only.

## UI And Video Holes

The tactical UI is PyQt-based and lives under `tactical_ui/`.

The production UI entrypoint is:

```text
run_tactical_ui_video_holes_v1.py
```

That script:

- starts `TacticalUI`
- loads camera streams from the runtime
- creates a `VideoHolePool`
- exports and validates geometry snapshots
- hides native video holes while settings overlays are open
- sends active stream/window commands to inference

Important UI files:

- `tactical_ui/tactical_ui.py`: main window, mode switching, UI command publish.
- `tactical_ui/pipeline/zmq_bridge.py`: JSON telemetry subscriber for UI state.
- `tactical_ui/modes/`: operator modes and screen layouts.
- `tactical_ui/components/`: camera tiles, radar overlay, bottom bar, settings.
- `geometry_contract_runtime.py`: geometry snapshot and validation contract.
- `real_ui_geometry_debug.py`: extracts UI video regions.
- `video_holes/`: native video-hole windows, stream routing, direct tiles.

The UI should remain usable when metadata is missing or backend processes are
degraded. Avoid changes that make the UI depend on all children being healthy.

## Runtime Configuration

Human-owned config:

```text
runtime.yaml
```

Important sections:

- `profiles.sim`: current useful profile. It sets inference mode to
  `deepstream_rtsp`.
- `camera_streams`: camera labels, IPs, and channels.
- `camera_rtsp_templates`: RTSP URL patterns tried by the stream loader.
- `video_holes`: max holes and render mode.
- `inference.rtsp`: RTSP output settings for annotated streams.
- `deepstream_live`: live DeepStream/GStreamer tuning.
- `radar_scope`: vehicle/radar geometry and visual scope.

Generated config code:

- `production/manager/config_generator.py`: merges defaults, applies profiles,
  writes generated runtime/config files.
- `production/manager/endpoint_map.py`: owns default ports and endpoint names.
- `production/inference/deepstream_config_builder.py`: builds inference process
  config from the generated runtime.

## Important Code Map

Manager and generated config:

- `production/manager/manager.py`
- `production/manager/config_generator.py`
- `production/manager/endpoint_map.py`
- `production/manager/control_messages.py`

Shared communication:

- `production/common/json_pub.py`
- `production/common/zmq_proto.py`
- `production/proto/communication.proto`
- `production/proto/communication_pb2.py`

Child processes:

- `production/radar/radar_process.py`
- `production/bridge/protobuf_to_ui_json.py`
- `production/motion/motion_process.py`
- `production/inference/inference_process.py`
- `production/recorder/recorder_process.py`
- `production/gpio/gpio_extender_process.py`

Operator UI and video:

- `run_tactical_ui_video_holes_v1.py`
- `tactical_ui/tactical_ui.py`
- `tactical_ui/pipeline/zmq_bridge.py`
- `tactical_ui/modes/`
- `tactical_ui/components/`
- `video_holes/runtime_loader.py`
- `video_holes/hole_pool.py`
- `video_holes/stream_router.py`
- `video_holes/direct_tile.py`

Architecture notes:

- `FINAL_ARCHITECTURE_PLAN.md`
- `docs/team_car_streamer_notes.md`

## Key Behavioral Contracts

- Manager owns generated runtime and child process lifecycle.
- Children should request config/init from the manager where applicable.
- Radar and recorder control uses protobuf envelopes.
- UI telemetry remains JSON during this transition.
- Recorder is always-on by default after recorder init succeeds.
- Recorder writes metadata JSONL under the current run directory.
- UI stop-recording commands are ignored unless manual recorder control is
  explicitly enabled.
- Native video holes must disappear behind settings overlays and restore after
  settings closes.
- `runtime.yaml` changes should flow through generated config; do not patch a
  generated run directory as a permanent fix.
- Preserve current process independence. Do not introduce a dependency where one
  child crash tears down unrelated children.

## Testing And Debugging

Primary manual test:

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim --run-root /tmp/radarsmonitor_live --log-level INFO
```

Check latest generated run:

```bash
ls -td /tmp/radarsmonitor_live/radarsmonitor_* | head -1
```

Inspect manager and child logs:

```bash
tail -f /tmp/radarsmonitor_live/radarsmonitor_*/logs/manager.log
tail -f /tmp/radarsmonitor_live/radarsmonitor_*/logs/inference.log
tail -f /tmp/radarsmonitor_live/radarsmonitor_*/logs/ui.log
```

Headless process sanity:

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim --run-root /tmp/radarsmonitor_live --no-ui --duration-sec 10 --log-level INFO
```

Contract smoke tests that may help isolate subsystems:

```bash
python -m production.tools.control_plane_smoke
python -m production.tools.radar_bridge_smoke
python -m production.tools.recorder_integration_smoke --runtime runtime.yaml
python -m production.tools.inference_integration_smoke --runtime runtime.yaml
python -m production.tools.final_mixed_profile_smoke --runtime runtime.yaml --run-root /tmp/radarsmonitor_phase9_verify --duration-sec 6.5 --log-level INFO
```

Treat those as subsystem checks. The live operator path is still the manager
command with `--profile sim`.

## Current Git State Notes

At the time this file was written, this checkout had no configured git remote:

```bash
git remote -v
```

returned no remotes. The local branch was `clean-low-resource-architecture`.
There were many local unstaged and untracked migration changes. Review
`git status --short --branch` before committing or pushing anything.

## Known Gaps

- The current practical run path is the `sim` profile manager command above.
- Real radar depends on a configured real radar binary and arguments.
- The recorder is currently the Python simulator unless a real recorder binary
  is added and wrapped.
- DeepStream/RTSP inference mode needs hardware/camera validation on the target
  machine.
- Some architecture tests pass without proving the actual UI screen is useful;
  always validate the live UI path before claiming operator readiness.

