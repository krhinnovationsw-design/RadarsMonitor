# RadarsMonitor Final Architecture Plan v2

Date: 2026-05-06

This version incorporates the current RadarsMonitor code plus the team code in `/home/nevo/Downloads/car_streamer-organize.zip`. The important change from v1 is that the final architecture should not invent a separate manager protocol. We should reuse the production ideas from the team code: manager/server-mediated init, protobuf control envelopes, ZMQ PUB/SUB channels with opcode prefixes, radar as a real threaded C++ process, and recorder stream masks with rolling storage.

## Team Code Reviewed

Source archive:

- `/home/nevo/Downloads/car_streamer-organize.zip`

Important files reviewed:

- `/tmp/car_streamer-organize/src/communication.proto`
- `/tmp/car_streamer-organize/src/car_stream.json`
- `/tmp/car_streamer-organize/src/config_gen.py`
- `/tmp/car_streamer-organize/src/runner.py`
- `/tmp/car_streamer-organize/src/server/main.cpp`
- `/tmp/car_streamer-organize/src/manager_connection/manager_communication.hpp`
- `/tmp/car_streamer-organize/src/manager_connection/manager_communication.py`
- `/tmp/car_streamer-organize/src/radar/main.cpp`
- `/tmp/car_streamer-organize/src/radar/radar_manager/radar_manager.ipp`
- `/tmp/car_streamer-organize/src/radar/radar_manager/packet_parser.cpp`
- `/tmp/car_streamer-organize/src/recorder/recorder_main.cpp`
- `/tmp/car_streamer-organize/src/recorder/recorder.cpp`
- `/tmp/car_streamer-organize/src/recorder/zmq_stream_recorder.cpp`
- `/tmp/car_streamer-organize/src/recorder/rolling_file_writer.cpp`
- `/tmp/car_streamer-organize/src/recorder/rolling_dir_janitor.cpp`
- `/tmp/car_streamer-organize/src/vis/docs/NEW_ARCHITECTURE.md`
- `/tmp/car_streamer-organize/src/vis/src/protocol/messages.py`
- `/tmp/car_streamer-organize/src/vis/src/pipeline/controller.py`
- `/tmp/car_streamer-organize/src/vis/src/pipeline/process_manager.py`
- `/tmp/car_streamer-organize/src/vis/src/pipeline/config_builder.py`

## Key Imported Architecture Decisions

These are the production decisions from the team code that should become part of our final system.

### 1. Manager owns generated configuration, children request it

The C++ code does not push a giant CLI into every process. Radar and recorder start with only their manager communication endpoints, then send an init-client request. The manager replies with a typed init payload.

Keep this pattern.

Why:

- Processes can restart and rehydrate from the manager.
- Runtime config stays centralized.
- Radar config file content can be sent directly inside `RadarInitRequest`.
- Recorder stream endpoints and storage limits can be changed by re-init.
- Startup order is more forgiving because children retry init requests.

### 2. Control plane uses protobuf envelopes with opcode-prefix topics

`communication.proto` defines one `Message` envelope with `oneof payload`. `manager_communication` sends multipart ZMQ:

```text
[4-byte big-endian protobuf field number][serialized radar_manager.Message]
```

SUB sockets subscribe to the 4-byte opcode prefix. This is a good production pattern for C++ processes.

Keep this for manager/radar/recorder/GPIO/motion control.

### 3. Telemetry and UI metadata can remain JSON during transition

The team `vis` layer uses JSON over ZMQ for UI/pipeline state because it is easier to debug and does not require compiled protobufs. Our current tactical UI already consumes JSON topics like `radar/0/tracks`, `motion/state`, `sys/health`, and `video/health`.

Use a two-plane approach:

- Protobuf control plane for init, heartbeat, turn-off, log-level, recorder masks, radar toggles.
- JSON telemetry plane for tactical UI metadata until we deliberately move UI to protobuf.

This avoids blocking today’s UI work on protobuf generation.

### 4. No frames over ZMQ

Both repos agree on this. ZMQ carries commands, metadata, telemetry, health, and recorded protobuf/metadata streams. Video frames stay in RTSP/GStreamer/DeepStream/native sinks.

### 5. Radar is a threaded production pipeline

The team radar process shape is:

```text
Radar hardware readers
  -> raw queue
  -> TI mmWave packet parser
  -> parsed queue
  -> tracker thread
  -> tracks queue
  -> ZMQ publisher
```

The manager can send:

- init/re-init config
- heartbeat ping
- set log level
- turn off
- set debug state
- toggle individual radar IDs

We should wrap or reuse this radar process instead of replacing it with a Python implementation.

### 6. Recorder uses stream masks and rolling files

Recorder init defines available streams and storage caps. Actual recording is controlled separately through `RecorderRecordMask`, where each stream path is:

- set to an absolute directory
- explicitly unset
- omitted, meaning no change

This is exactly what we need for independent event recording.

## Current RadarsMonitor Baseline

Current working pieces:

- `run_tactical_ui_video_holes_v1.py` starts the tactical UI, optional simulator, and native video-hole pool.
- `tactical_ui/tactical_ui.py` owns the UI, settings overlay, bottom bar, and ZMQ bridge.
- `tactical_ui/pipeline/zmq_bridge.py` subscribes to JSON telemetry on `tcp://127.0.0.1:5557`.
- `production/sim/sim_server.py` simulates motion, radar tracks, alerts, system health, and video health.
- `video_holes/runtime_loader.py` loads RTSP streams from `runtime.yaml`.
- `video_holes/hole_pool.py` maps exported UI geometry to native RTSP holes.
- `geometry_contract_runtime.py` exports `/tmp/radarsmonitor/current_layout_snapshot.json`.
- `CameraFeed` already avoids drawing labels in `RADARS_VIDEO_HOLES=1`.

Missing pieces:

- No real manager process in this repo yet.
- No generated config/run directory.
- No protobuf control bridge.
- No independent motion/IMU, radar, inference, recorder, logger, or GPIO process in this repo.
- No manager command ingress for UI commands.
- Settings and radar screens need video-hole hardening.

## Final Process Graph

Every process must live and die independently. The manager starts them, supervises them, and publishes system health, but a child crash must not tear down the rest of the system.

```text
manager/server
  ├─ zmq control/config channels
  ├─ telemetry bridge/proxy
  ├─ radar process, real or simulated
  ├─ motion/IMU process, real or simulated
  ├─ inference process, real or simulated
  ├─ fusion/alert process
  ├─ recorder process
  ├─ logger process
  ├─ GPIO extender process, stub first
  └─ tactical UI process
```

## Process Details

### 1. Manager / Server Process

Proposed path in this repo:

- `production/manager/manager.py`

Team-code equivalent:

- `/tmp/car_streamer-organize/src/server/main.cpp`
- `/tmp/car_streamer-organize/src/runner.py`
- `/tmp/car_streamer-organize/src/config_gen.py`

Responsibilities:

- Load human config from `runtime.yaml`.
- Optionally load team-style `car_stream.json` sections.
- Generate run directory: `runs/radarsmonitor_YYYYMMDD_HHMMSS/`.
- Generate child configs and endpoint map.
- Start all enabled processes.
- Serve init payloads to children that request them.
- Track PID, state, start time, exit code, restart count, last heartbeat, last init ack.
- Publish `sys/health` JSON for the tactical UI.
- Send protobuf control messages to children:
  - heartbeat ping
  - turn off
  - set log level
  - radar toggle
  - radar debug
  - recorder record mask
- Receive UI commands and translate them into either JSON state changes or protobuf child commands.
- Handle SIGINT/SIGTERM cleanly.

Manager-generated files:

```text
runs/radarsmonitor_YYYYMMDD_HHMMSS/
  runtime.generated.yaml
  car_stream.generated.json
  endpoints.yaml
  manifest.json
  process_configs/
    radar.json
    recorder.json
    inference.yaml
    motion.yaml
    ui.yaml
    gpio.yaml
  logs/
    manager.log
    radar.log
    recorder.log
    inference.log
    ui.log
    gpio.log
  recordings/
  telemetry/
```

Manager CLI:

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim
python -m production.manager.manager --runtime runtime.yaml --profile real
python -m production.manager.manager --runtime runtime.yaml --profile real --simulate-radar
python -m production.manager.manager --runtime runtime.yaml --profile real --simulate-inference
python -m production.manager.manager --runtime runtime.yaml --profile real --no-ui
```

### 2. ZMQ Control/Config Channels

Use the team code pattern for control/config channels first. Do not force everything through a generic XSUB/XPUB bus today.

Current team defaults:

```text
server -> radar config/control PUB:    tcp://*:5558
radar -> server responses PUB:         tcp://*:5559
server -> recorder config/control PUB: tcp://*:5560
recorder -> server responses PUB:      tcp://*:5561
radar tracks PUB:                      tcp://*:5561 in sample config, but this conflicts with recorder responses
radar debug PUB:                       tcp://*:5562
vis detections PUB:                    tcp://*:5563
```

Important note:

- The sample runner has a port collision risk around `5561`: recorder response PUB and radar tracker data PUB can both land there depending on defaults. Our generated endpoint map must remove this ambiguity.

Recommended final local endpoints:

```yaml
control:
  manager_to_radar: tcp://*:5601
  radar_to_manager: tcp://*:5602
  manager_to_recorder: tcp://*:5603
  recorder_to_manager: tcp://*:5604
  manager_to_motion: tcp://*:5605
  motion_to_manager: tcp://*:5606
  manager_to_inference: tcp://*:5607
  inference_to_manager: tcp://*:5608
  manager_to_gpio: tcp://*:5609
  gpio_to_manager: tcp://*:5610

telemetry_json:
  tactical_ui_pub: tcp://*:5557
  ui_commands_pub: tcp://*:5558  # current UI behavior during transition only

streams:
  radar_tracks: tcp://*:5571
  radar_debug: tcp://*:5572
  vis_detections: tcp://*:5573
  imu: tcp://*:5574
  recorder_status: tcp://*:5575
```

This deliberately keeps the current UI `5557/5558` pair intact and moves internal manager control channels to `5601+`. After today, we can consolidate with a bus/proxy if needed. For today, explicit generated endpoints are easier to reason about and match the team code.

### 3. Protobuf Control Contract

Base proto to reuse/extend:

- `/tmp/car_streamer-organize/src/communication.proto`

Existing useful messages:

- `HeartbeatPing`
- `HeartbeatPong`
- `SetLogLevelRequest`
- `SetLogLevelResponse`
- `TurnOffRequest`
- `TurnOffResponse`
- `ZMQEndpoint`
- `RadarInitClientRequest`
- `RadarInitRequest`
- `RadarInitResponse`
- `RadarSetDebug`
- `RadarToggleID`
- `RecorderInitClientRequest`
- `RecorderInitRequest`
- `RecorderInitResponse`
- `RecorderRecordMask`
- `RecorderRecordMaskResponse`
- `RecordedFrame`
- `RadarTrack`
- `RecorderRadarDetection`
- `RecorderRadarDebug`
- `RecorderIMU`
- `Batch`, `Frame`, `Detection` for visual detections

Add later:

- `MotionInitClientRequest`
- `MotionInitRequest`
- `MotionInitResponse`
- `InferenceInitClientRequest`
- `InferenceInitRequest`
- `InferenceInitResponse`
- `GpioInitClientRequest`
- `GpioInitRequest`
- `GpioInitResponse`

Do not block today on adding all proto messages. For non-C++ children we can use JSON init first, but the plan should converge on protobuf.

### 4. JSON Telemetry Contract for Tactical UI

Keep current UI topics:

- `motion/state`
- `radar/{installment}/tracks`
- `cam/{installment}/detections`
- `ir/{installment}/detections`
- `alert/event`
- `video/health`
- `sys/health`
- `sys/mask`
- `cmd/control`

Add bridge if needed:

- `production/bridge/protobuf_to_ui_json.py`

Bridge responsibilities:

- Subscribe to protobuf radar tracks.
- Decode `RecorderRadarDetection`.
- Publish UI-compatible JSON `radar/{installment}/tracks`.
- Subscribe to protobuf visual detections if inference uses `Batch`.
- Publish UI-compatible JSON `cam/*` and `ir/*`.

This lets the C++ radar and recorder stay production-native while the existing PyQt UI remains useful today.

## Child Process Plans

### Radar Process

Preferred real implementation:

- Use or wrap `/tmp/car_streamer-organize/src/radar`.

Repo target wrapper:

- `production/radar/radar_process.py` for Python simulation and launch glue.
- C++ binary remains the production real radar implementation.

Real radar behavior:

- Starts with only config-channel endpoints.
- Sends `RadarInitClientRequest`.
- Retries every 500 ms until manager replies.
- Applies `RadarInitRequest`:
  - radar ID
  - IP
  - config port
  - data port
  - config file content
  - heartbeat interval
  - log level
  - tracks output endpoint
  - debug output endpoint
- Starts radar pipeline:
  - hardware reader
  - packet parser
  - tracker
  - sender
- Handles runtime messages:
  - `HeartbeatPing -> HeartbeatPong`
  - `SetLogLevelRequest`
  - `TurnOffRequest`
  - `RadarSetDebug`
  - `RadarToggleID`
  - `RadarInitRequest` for re-init

Simulation radar behavior:

- Same telemetry output shape as real radar.
- Optional protobuf output for recorder.
- JSON bridge output for UI.
- Deterministic tracks for each of 8 installments.

UI JSON shape:

```json
{
  "schema": "radarsmonitor.radar.tracks.v1",
  "ts_ns": 1778097300000000000,
  "corner": 0,
  "installment": 1,
  "radar_az_offset": 10.0,
  "fov_deg": 75.0,
  "tracks": [
    {
      "id": "r1-42",
      "x": 1.2,
      "y": 18.4,
      "z": 0.0,
      "range": 18.5,
      "doppler": -0.8,
      "conf": 0.91,
      "class": "h",
      "age": 1.4,
      "missed": 0
    }
  ]
}
```

### Motion / IMU Process

Proposed path:

- `production/motion/motion_process.py`

Responsibilities:

- Read real IMU in production.
- Simulate `PARKED`, `MOVING`, `UNCERTAIN` in sim mode.
- Publish UI JSON `motion/state`.
- Publish recorder stream `imu` using protobuf `RecorderIMU` or an extended IMU payload.
- Respond to manager heartbeat, turn-off, log-level, and init.

UI JSON shape:

```json
{
  "schema": "radarsmonitor.motion.state.v1",
  "ts_ns": 1778097300000000000,
  "state": "PARKED",
  "confidence": 0.96,
  "vote": {
    "stationary": 5,
    "moving": 0,
    "timeout": 0,
    "total": 5
  },
  "source": "imu"
}
```

Motion policy:

- `PARKED`: radar/inference/fusion alerts are valid.
- `MOVING`: UI clears alerts, focus collapses, fusion suppresses alerts.
- `UNCERTAIN`: mark degraded, keep radar dots optional, suppress critical actions.

### Inference Process

Proposed path:

- `production/inference/inference_process.py`

Useful team code:

- `/tmp/car_streamer-organize/src/vis/src/pipeline/controller.py`
- `/tmp/car_streamer-organize/src/vis/src/pipeline/config_builder.py`
- `/tmp/car_streamer-organize/src/vis/src/pipeline/process_manager.py`
- `/tmp/car_streamer-organize/src/vis/src/pipeline/live_gst_backend.py`

Responsibilities:

- Own DeepStream/GStreamer inference.
- Generate DeepStream config from runtime parameters.
- Decode RTSP streams.
- Run day/IR YOLO.
- Publish detections metadata.
- Publish `video/health`.
- Optionally expose annotated RTSP/display links.
- Never send frames over ZMQ.

Adopt from team `vis` layer:

- Pipeline states: `IDLE`, `CONFIGURING`, `RUNNING`, `STOPPING`, `ERROR`.
- Command acks with request IDs.
- `DisplayStreamLink` concept for zero-copy display binding.
- Computed DeepStream intervals:
  - PGIE interval from detection FPS.
  - drop-frame interval from source FPS.
- Separate config builder from process manager.

UI rule:

- Detection boxes belong in DeepStream OSD/annotated stream, not PyQt.
- PyQt must not paint labels or boxes inside native video holes.

Simulation:

- Publish `video/health`.
- Publish fake `cam/*/detections` and `ir/*/detections`.
- Optionally mark `infer_ok=false` so video holes choose raw streams.

### Fusion / Alert Process

Proposed path:

- `production/fusion/fusion_process.py`

Responsibilities:

- Subscribe to radar tracks, camera detections, motion state, and masks.
- Fuse by installment and track ID/range.
- Suppress alerts when motion is not `PARKED`.
- Publish `alert/event`.
- Optionally publish `fusion/{installment}/tracks`.

Near-term:

- UI can continue reading raw radar and alert events.
- Fusion can start simple and grow.

### Recorder Process

Preferred real implementation:

- Use or wrap `/tmp/car_streamer-organize/src/recorder`.

Repo target wrapper:

- `production/recorder/recorder_process.py` for simulation/launch glue.

Real recorder behavior:

- Starts with manager config endpoints.
- Sends `RecorderInitClientRequest`.
- Retries until manager sends `RecorderInitRequest`.
- Validates endpoints and storage.
- Creates one `ZmqStreamRecorder` per configured stream:
  - `vis_det`
  - `radar_det`
  - `radar_debug`
  - `imu`
- Parks each recorder until its output dir is set.
- Uses `RecorderRecordMask` to enable/disable streams.
- Writes rolling `.pb` segment files.
- Enforces `max_file_bytes` and `max_total_bytes`.

Important recorder semantics to keep:

```text
PathSet      -> enable stream and write under absolute directory
PathUnset    -> disable stream and close socket
no kind set  -> leave stream unchanged
```

Recording commands:

- Start continuous recording:
  - manager sends `RecorderRecordMask` with run recording directories.
- Stop recording:
  - manager sends `PathUnset` for all streams.
- Mark event:
  - manager creates an event subdirectory and updates only selected streams.

### Logger Process

Proposed path:

- `production/logger/logger_process.py`

Responsibilities:

- Subscribe to JSON telemetry and command topics.
- Optionally subscribe to protobuf streams for raw persistence/debug.
- Write JSONL for UI-level telemetry.
- Keep independent from recorder. Recorder owns binary/protobuf stream capture; logger owns readable event logs.

Files:

```text
logs/events.jsonl
logs/radar_ui.jsonl
logs/detections_ui.jsonl
logs/commands.jsonl
logs/health.jsonl
logs/process.log
```

### GPIO Extender Process

Proposed path:

- `production/gpio/gpio_extender_process.py`

Initial implementation:

- Stub process.
- Requests init from manager or reads generated config.
- Responds to heartbeat, turn-off, log-level.
- Logs commands.
- Publishes JSON `gpio/status`.

Future real commands:

- relay set/pulse
- buzzer on/off
- LED status
- camera/radar power rails

### Tactical UI Process

Current entrypoint:

- `run_tactical_ui_video_holes_v1.py`

Production wrapper:

- `production/ui/ui_process.py`

Responsibilities:

- Render tactical UI.
- Subscribe to JSON telemetry.
- Publish UI commands.
- Export video geometry.
- Manage video holes.
- Never depend on radar/inference/recorder being alive.
- Show health degradation instead of crashing.

Must fix/harden:

- Settings must always win over video holes.
- Opening settings hides all holes immediately.
- Closing settings restores latest non-settings geometry.
- Radar mode exports only side camera holes.
- Radar center must never become a video hole.
- No label, button, or text can cross a video box in video-hole mode.
- Tile DAY/IR buttons must be hidden or moved outside video holes.
- `CameraFeed.paintEvent()` must remain no-op in `RADARS_VIDEO_HOLES=1`.

## UI Screen Acceptance

Mode 1 grid:

- 8 day layout works.
- 8 IR layout works.
- 4 front works.
- 4 rear works.
- 16 all works.
- Focus camera exports exactly one large video region.

Mode 2 radar:

- Radar center draws pure Qt radar overlay.
- Four side camera regions export as video holes.
- No side button or label overlaps a video hole.
- Radar dots update from simulated or real radar.

Mode 3 auto:

- Grid state exports all visible tiles.
- Single alert state exports one tile.
- Split alert state exports two tiles.
- Quad alert state exports four tiles.

Settings:

- Opens above everything.
- Hides video holes or exports zero regions while visible.
- Layout buttons work.
- Camera assignment buttons work.
- Closing settings restores video.

Bottom bar:

- Always outside content video region.
- Still shows health, mode, motion, clock, recording.

## ZMQ Message Flows

### Radar init flow

```text
radar starts
radar PUB binds radar_to_manager
radar SUB connects manager_to_radar
radar subscribes to RadarInitRequest opcode
radar sends RadarInitClientRequest every 500 ms
manager receives request
manager sends RadarInitRequest
radar applies config
radar sends RadarInitResponse(success=true)
radar starts threads
```

### Recorder init flow

```text
recorder starts
recorder PUB binds recorder_to_manager
recorder SUB connects manager_to_recorder
recorder subscribes to RecorderInitRequest opcode
recorder sends RecorderInitClientRequest every 500 ms
manager sends RecorderInitRequest
recorder validates stream endpoints/storage
recorder sends RecorderInitResponse
recorder starts parked stream workers
```

### Recording start flow

```text
UI/operator sends cmd/recorder/start
manager creates recording directory
manager sends RecorderRecordMask:
  radar_det -> PathSet(run/recordings/radar_det)
  radar_debug -> PathSet(run/recordings/radar_debug)
  imu -> PathSet(run/recordings/imu)
  vis_det -> PathSet(run/recordings/vis_det)
recorder opens SUB sockets and rolling writers
manager publishes sys/health recording=true
```

### Motion shutdown/suppress flow

```text
motion publishes MOVING
fusion suppresses new alerts
UI clears detections and collapses focus
manager may send TurnOffRequest(reason=REASON_MOTION) to radar/inference if configured
```

### UI command flow during transition

```text
UI publishes JSON cmd/control
manager receives command
manager updates runtime UI state
manager routes command:
  set_layout -> UI state/sys command
  disable sector -> sys/mask + radar toggle if needed
  recorder start/stop -> RecorderRecordMask
  radar debug -> RadarSetDebug
```

## Configuration Plan

Keep `runtime.yaml` as the human-edited RadarsMonitor config. Generate a team-compatible `car_stream.generated.json` for C++ radar/recorder.

Add sections to `runtime.yaml`:

```yaml
project_name: radarsmonitor

profile: sim

manager:
  heartbeat_ms: 1000
  restart:
    max_restarts: 5
    backoff_sec: 2.0

processes:
  radar:
    enabled: true
    mode: sim
  motion:
    enabled: true
    mode: sim
  inference:
    enabled: true
    mode: sim
  fusion:
    enabled: true
  recorder:
    enabled: true
    mode: sim
  logger:
    enabled: true
  gpio:
    enabled: true
    mode: stub
  ui:
    enabled: true

radar:
  log_level: info
  radars:
    - id: 0
      installment: 0
      ip: localhost
      conf_port: "5000"
      data_port: "5001"
      config_file: configs/radar/profile_humans.cfg

recorder:
  log_level: info
  always_on: true
  allow_manual_control: false
  max_file_bytes: 1073741824
  max_total_bytes: 1000000000000

motion:
  imu_device: /dev/ttyIMU0
  window: 5
  parked_threshold: 3

gpio:
  mode: stub
```

Generated team-compatible recorder config:

```json
{
  "heartbeat_ms": 1000,
  "radar": {
    "radars": [],
    "det_out": ["tcp://*:5571", "radar_det"],
    "debug_out": ["tcp://*:5572", "radar_debug"],
    "log_level": "info"
  },
  "recorder": {
    "log_level": "info",
    "radar_det": {
      "connect": "tcp://localhost:5571",
      "topic": "",
      "max_file_bytes": 1073741824,
      "max_total_bytes": 1000000000000
    },
    "radar_debug": {
      "connect": "tcp://localhost:5572",
      "topic": "",
      "max_file_bytes": 1073741824,
      "max_total_bytes": 1000000000000
    },
    "imu": {
      "connect": "tcp://localhost:5574",
      "topic": "",
      "max_file_bytes": 1073741824,
      "max_total_bytes": 1000000000000
    }
  }
}
```

## Implementation Sequence for Today

### Phase 1: Preserve and document team contracts

1. Add `docs/team_car_streamer_notes.md` summarizing the imported architecture.
2. Copy or reference `communication.proto` under `production/proto/communication.proto`.
3. Add Python helpers for opcode-prefix protobuf messages if generated protobuf is available.
4. Define generated endpoint map with no port collisions.

Acceptance:

- The plan and endpoint map clearly distinguish control channels, telemetry topics, and recorder streams.

### Phase 2: Manager skeleton

1. Create `production/manager/manager.py`.
2. Create `production/manager/config_generator.py`.
3. Generate run directory and `runtime.generated.yaml`.
4. Generate `car_stream.generated.json`.
5. Start enabled child processes.
6. Monitor child exit independently.
7. Publish JSON `sys/health`.

Acceptance:

- One command starts manager, UI, and simulated children.
- Killing one child marks it stale/exited without killing all others.

### Phase 3: Control-plane bridge

1. Implement Python `ZmqProtoComm` compatible with team framing:
   - 4-byte opcode prefix
   - serialized `Message`
   - subscribe/unsubscribe by payload case
   - retry init requests
2. Implement manager handlers for:
   - radar init request
   - recorder init request
   - heartbeat pong
   - init responses
3. Add JSON-to-protobuf command translation for recorder start/stop and radar toggle.

Acceptance:

- A stub child can request init and receive a protobuf init payload.
- Manager can send a record mask and receive ack.

### Phase 4: Independent simulators

1. Split current `production/sim/sim_server.py` into:
   - `production/radar/radar_process.py --simulate`
   - `production/motion/motion_process.py --simulate`
   - `production/inference/inference_process.py --simulate`
   - `production/recorder/recorder_process.py --simulate`
   - `production/gpio/gpio_extender_process.py --stub`
2. Keep all simulator outputs on the same JSON topics the UI already consumes.
3. Add heartbeat/status for manager.

Acceptance:

- UI works with independent simulated radar/motion/inference/recorder/GPIO.

### Phase 5: UI screen hardening

1. Update `run_tactical_ui_video_holes_v1.py` so settings open hides holes immediately.
2. Restore holes only after settings closes.
3. Add geometry validation:
   - all video regions inside content rect
   - no bottom-bar overlap
   - zero regions while settings is visible, or all holes hidden
   - radar mode never exports radar center
4. Remove/hide any tile controls crossing holes in video-hole mode.
5. Confirm `CameraFeed` paints nothing in external video-hole mode.

Acceptance:

- Settings and radar screens work.
- No label or control crosses a video box.
- No flicker caused by Qt text over native video holes.

### Phase 6: Recorder integration

1. Wrap real C++ recorder if binary exists.
2. Otherwise implement Python simulator with same manager command behavior.
3. Start rolling continuous recording automatically after recorder init.
4. Keep UI as status-only for recording; no bottom-bar or settings recording control.
5. Use team stream-mask semantics:
   - PathSet
   - PathUnset
   - no change
6. Write metadata JSONL even if protobuf recorder binary is not ready.
7. Default rolling storage cap should be about 1 TB unless runtime overrides it.

Acceptance:

- Recorder status appears in UI.
- Recording starts automatically and does not restart radar or UI.

### Phase 7: Real radar integration

1. Build or point manager at C++ radar binary.
2. Manager sends real `RadarInitRequest`.
3. Add bridge from C++ radar protobuf track output to UI JSON `radar/{i}/tracks`.
4. Keep Python radar simulator selectable with `--simulate-radar`.

Acceptance:

- Real radar can replace simulated radar without changing UI.
- Stopping radar leaves UI and recorder alive.

### Phase 8: Inference integration

1. Use current video-hole RTSP raw display as baseline.
2. Add inference process with simulation first.
3. Adapt team `DeepStreamConfigBuilder` ideas for generated config.
4. Publish `video/health`.
5. If annotated stream exists, set `infer_uri` and `infer_ok=true`.
6. Keep Qt boxes/labels disabled inside video holes.

Acceptance:

- Inference can be stopped while raw video continues.
- UI falls back to raw stream based on `video/health`.

### Phase 9: Final mixed profile

1. Test all-sim profile.
2. Test real UI + simulated radar + simulated inference.
3. Test real radar + simulated inference.
4. Test real inference + simulated radar.
5. Test recorder with simulated streams.
6. Test manager shutdown.

Acceptance:

- Every process can live and die independently.
- Manager can restart selected children.
- UI remains usable during degraded states.

## File Creation Plan

Minimum new files:

```text
docs/team_car_streamer_notes.md
production/proto/communication.proto
production/common/__init__.py
production/common/zmq_json.py
production/common/zmq_proto.py
production/common/process_base.py
production/common/heartbeat.py
production/manager/__init__.py
production/manager/manager.py
production/manager/config_generator.py
production/bridge/protobuf_to_ui_json.py
production/radar/radar_process.py
production/motion/motion_process.py
production/inference/inference_process.py
production/fusion/fusion_process.py
production/recorder/recorder_process.py
production/logger/logger_process.py
production/gpio/gpio_extender_process.py
configs/profiles/sim.yaml
configs/profiles/real.yaml
```

Minimum existing-file changes:

- `runtime.yaml`
  - Add process sections, radar sections, recorder sections, endpoint defaults.

- `run_tactical_ui_video_holes_v1.py`
  - Read generated config.
  - Hide holes immediately while settings is visible.
  - Restore holes from latest geometry after settings closes.

- `tactical_ui/pipeline/zmq_bridge.py`
  - Keep JSON subscriptions.
  - Add `fusion/` subscription when fusion process is ready.
  - Do not rely on internal mock during manager-run sim.

- `tactical_ui/tactical_ui.py`
  - Route commands through manager.
  - Keep UI alive when backend missing.

- `tactical_ui/modes/mode2_command_center.py`
  - Ensure controls do not overlap side video holes.
  - Ensure radar center never exports video region.

- `geometry_contract_runtime.py`
  - Add validation helpers.
  - Support explicit zero video regions while settings is open.

## Testing Checklist

Contract tests:

- Protobuf opcode prefix roundtrip.
- JSON telemetry roundtrip.
- Manager-generated endpoints contain no duplicate bind ports.
- Recorder mask set/unset/no-change behavior.

Manager tests:

- Child requests init and receives payload.
- Child exits; manager marks degraded.
- Restart policy restarts only that child.
- SIGTERM shuts children down cleanly.

Radar tests:

- Sim radar publishes 8 installments.
- Real/protobuf radar bridge publishes UI JSON.
- Radar toggle disables one radar ID.
- Radar debug can be enabled/disabled.

Recorder tests:

- Init validates storage limits.
- Start recording creates directories.
- Stop recording closes stream writers.
- Rolling writer rotates by `max_file_bytes`.
- Janitor enforces `max_total_bytes`.

UI tests:

- Mode 1 all layouts.
- Mode 1 focus/collapse.
- Mode 2 radar center visible.
- Mode 2 side holes valid.
- Mode 3 grid/single/split/quad.
- Settings open/close ten times.
- No video region overlaps bottom bar.
- No video hole visible over settings.

Failure tests:

- Kill radar: UI lives, health degraded.
- Kill inference: raw video fallback remains if available.
- Kill recorder: radar/UI continue.
- Kill logger: system continues.
- Kill UI: manager and backend continue.
- Kill manager: children receive graceful shutdown.

## Definition of Done

The project is done when:

- One manager command starts the full system.
- Manager generates all runtime configs.
- Radar, motion, inference, recorder, logger, GPIO, fusion, and UI are independent processes.
- Children request init from manager where appropriate.
- Control plane is compatible with the team protobuf/ZMQ envelope pattern.
- UI telemetry remains JSON and stable.
- Real and simulated processes share the same UI-visible contracts.
- Real radar can be swapped with simulated radar.
- Recorder supports stream masks and rolling metadata capture.
- GPIO extender exists as a healthy stub.
- Settings and radar screens work.
- No label/control/text crosses a native video box.
- The system degrades gracefully when any single child dies.
