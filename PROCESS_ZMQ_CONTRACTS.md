# RadarsMonitor Process And ZMQ Contracts

Last updated: 2026-05-07
Primary current run:

```bash
python -m production.manager.manager --runtime runtime.yaml --profile sim --run-root /tmp/radarsmonitor_live --log-level INFO
```

This document describes the actual process graph and ZMQ message contracts in
the current codebase. It intentionally calls out partially implemented or
untested areas.

## Runtime Owner

The production manager is the runtime owner.

Source:

```text
production/manager/manager.py
production/manager/config_generator.py
production/manager/endpoint_map.py
```

The manager reads `runtime.yaml`, applies `--profile`, generates a run directory,
then starts child processes. Children should use generated config files from the
run directory, not hand-edited generated artifacts.

Typical generated run directory:

```text
/tmp/radarsmonitor_live/radarsmonitor_YYYYMMDD_HHMMSS/
  runtime.generated.yaml
  endpoints.yaml
  car_stream.generated.json
  manifest.json
  process_configs/*.json
  logs/*.log
  recordings/
  telemetry/
```

## Endpoint Map

Default endpoints are defined in `production/manager/endpoint_map.py`.

| Name | Bind | Connect | Owner | Current use |
|---|---:|---:|---|---|
| `ui_telemetry_pub` | `tcp://*:5557` | `tcp://127.0.0.1:5557` | manager | Manager publishes JSON telemetry to UI. |
| `ui_commands_pub` | `tcp://*:5558` | `tcp://127.0.0.1:5558` | manager | Manager receives JSON UI commands. |
| `telemetry_ingress` | `tcp://*:5657` | `tcp://127.0.0.1:5657` | manager | Children send JSON telemetry to manager. |
| `manager_to_radar` | `tcp://*:5601` | `tcp://127.0.0.1:5601` | manager | Protobuf radar control/config. |
| `radar_to_manager` | `tcp://*:5602` | `tcp://127.0.0.1:5602` | radar | Protobuf radar init/response messages. |
| `manager_to_recorder` | `tcp://*:5603` | `tcp://127.0.0.1:5603` | manager | Protobuf recorder control/config. |
| `recorder_to_manager` | `tcp://*:5604` | `tcp://127.0.0.1:5604` | recorder | Protobuf recorder init/response messages. |
| `manager_to_motion` | `tcp://*:5605` | `tcp://127.0.0.1:5605` | manager | Reserved; not actively used by motion process yet. |
| `motion_to_manager` | `tcp://*:5606` | `tcp://127.0.0.1:5606` | motion | Reserved; not actively used by motion process yet. |
| `manager_to_inference` | `tcp://*:5607` | `tcp://127.0.0.1:5607` | manager | JSON command channel for inference display/active streams. |
| `inference_to_manager` | `tcp://*:5608` | `tcp://127.0.0.1:5608` | inference | Reserved; not actively used by inference process yet. |
| `manager_to_gpio` | `tcp://*:5609` | `tcp://127.0.0.1:5609` | manager | Reserved; not actively used by GPIO process yet. |
| `gpio_to_manager` | `tcp://*:5610` | `tcp://127.0.0.1:5610` | gpio | Reserved; not actively used by GPIO process yet. |
| `radar_tracks` | `tcp://*:5571` | `tcp://127.0.0.1:5571` | radar | Radar publishes protobuf `radar_det` stream for bridge/recorder. |
| `radar_debug` | `tcp://*:5572` | `tcp://127.0.0.1:5572` | radar | Radar debug stream for recorder; real data not implemented/tested here. |
| `vis_detections` | `tcp://*:5573` | `tcp://127.0.0.1:5573` | inference | Inference publishes `vis_det` metadata for recorder. |
| `imu` | `tcp://*:5574` | `tcp://127.0.0.1:5574` | motion | Intended IMU stream for recorder; simulator currently does not publish it. |
| `recorder_status` | `tcp://*:5575` | `tcp://127.0.0.1:5575` | recorder | Reserved endpoint; recorder currently publishes status through telemetry ingress. |

## Message Transports

### JSON PUB/SUB

JSON messages are multipart ZMQ:

```text
[topic bytes][JSON payload bytes]
```

Most child processes use `production/common/json_pub.py`. It adds `ts_ns` to
payloads if missing.

### Protobuf PUB/SUB

Radar and recorder control uses `production/common/zmq_proto.py` and
`production/proto/communication.proto`.

Transport format:

```text
[4-byte big-endian protobuf Message oneof field number][serialized Message]
```

Consumers subscribe by protobuf payload case. For example, subscribing to
`recorder_init_req` means subscribing to the 4-byte prefix for field 13 in
`radar_manager.Message`.

## Manager

Source:

```text
production/manager/manager.py
```

Responsibilities:

- Generate and own run config.
- Start child processes.
- Publish UI-facing telemetry.
- Forward child JSON telemetry from `telemetry_ingress` to `ui_telemetry_pub`.
- Track child process lifecycle and publish `sys/health`.
- Receive UI commands and translate them into child commands.
- Serve protobuf init payloads to radar and recorder.
- Start recorder rolling capture after recorder init succeeds.
- Shut down child processes cleanly.

### Manager Receives

From UI or tests:

| Endpoint | Topic | Payload | What manager does |
|---|---|---|---|
| `ui_commands_pub` | any topic beginning `cmd/`, commonly `cmd/control` or `cmd/manager` | JSON command | Parses JSON and routes by `cmd`. Topic suffix is ignored. |

From children:

| Endpoint | Topic | Payload | What manager does |
|---|---|---|---|
| `telemetry_ingress` | `process/status` | JSON process heartbeat/status | Stores in `child_status`; does not forward directly. |
| `telemetry_ingress` | `sys/health` | JSON | Drops it; manager publishes canonical `sys/health`. |
| `telemetry_ingress` | any other topic | JSON | Forwards raw multipart frames to `ui_telemetry_pub`. |

From radar protobuf:

| Endpoint | Payload case | What manager does |
|---|---|---|
| `radar_to_manager` | `radar_init_client_req` | Sends `radar_init_req` with radar configs, log level, heartbeat interval, tracks/debug output endpoints. |
| `radar_to_manager` | `radar_init_res` | Records success/error in `control.radar.init_ack`. |
| `radar_to_manager` | `heartbeat_pong` | Updates `control.radar.last_heartbeat_ns`. |

From recorder protobuf:

| Endpoint | Payload case | What manager does |
|---|---|---|
| `recorder_to_manager` | `recorder_init_client_req` | Sends `recorder_init_req` with stream endpoints and storage caps. |
| `recorder_to_manager` | `recorder_init_res` | Records success/error; starts always-on recording if enabled. |
| `recorder_to_manager` | `recorder_record_mask_res` | Records last stream-mask acknowledgement. |
| `recorder_to_manager` | `heartbeat_pong` | Updates `control.recorder.last_heartbeat_ns`. |

### Manager Sends

To UI:

| Endpoint | Topic | Payload | Purpose |
|---|---|---|---|
| `ui_telemetry_pub` | `sys/health` | JSON | Canonical manager/process health. |
| `ui_telemetry_pub` | `sys/event` | JSON | Lifecycle events, recorder mask sent, ignored recorder stop, radar toggle sent, active video stream events. |
| `ui_telemetry_pub` | forwarded child topics | JSON | Radar, motion, inference, recorder, GPIO telemetry. |

To inference:

| Endpoint | Topic | Payload | Purpose |
|---|---|---|---|
| `manager_to_inference` | `cmd/inference` | JSON `{"cmd":"video_active_streams","stream_ids":[...],"windows":[...]}` | Tells inference which streams and native windows are active. |

To radar protobuf:

| Endpoint | Payload case | Purpose |
|---|---|---|
| `manager_to_radar` | `radar_init_req` | Reply to radar init request. |
| `manager_to_radar` | `radar_toggle_id` | Enable/disable an installment or sector. |

To recorder protobuf:

| Endpoint | Payload case | Purpose |
|---|---|---|
| `manager_to_recorder` | `recorder_init_req` | Reply to recorder init request. |
| `manager_to_recorder` | `recorder_record_mask` | Set or unset recording directories per stream. |

### Manager Command JSON

Accepted command names:

| Command | Fields | Effect |
|---|---|---|
| `video_active_streams`, `set_active_video_streams` | `stream_ids`, optional `windows` | Forward to inference as `cmd/inference`. |
| `start_process`, `manager_start_process`, `process_start` | `process`/`name`/`child` | Starts selected child if configured/enabled. |
| `stop_process`, `manager_stop_process`, `process_stop` | `process`/`name`/`child` | Terminates selected child. |
| `restart_process`, `manager_restart_process`, `process_restart` | `process`/`name`/`child` | Restarts selected child and increments restart count. |
| `enable_installment`, `disable_installment`, `set_channel_enabled` | `installment`/`r_id`, `enabled` | Sends protobuf `radar_toggle_id`. |
| `enable_sector`, `disable_sector` | `corner`/`sector` | Toggles both installments for a corner. |
| `recorder_start`, `recording_start`, `start_recording`, `record_start` | none required | Sends recorder stream mask with set paths. |
| `recorder_stop`, `recording_stop`, `stop_recording`, `record_stop` | none required | Ignored unless `recorder.allow_manual_control` is enabled. |

Missing/currently limited:

- `heartbeat_ping`, `turn_off_req`, and set-log-level protobuf messages exist in
  the schema, but the manager currently does not run a periodic heartbeat loop
  or general shutdown/log-level command path for radar/recorder.
- Motion/GPIO protobuf or JSON control endpoints are reserved but not actively
  implemented.

## Tactical UI

Sources:

```text
run_tactical_ui_video_holes_v1.py
tactical_ui/tactical_ui.py
tactical_ui/pipeline/zmq_bridge.py
```

Responsibilities:

- Display operator UI.
- Own mode switching and UI state.
- Subscribe to manager telemetry.
- Publish UI commands.
- Export video-hole geometry.
- Tell manager/inference which video streams and windows are currently active.

### UI Receives

The UI `ZmqBridge` connects to `ui_telemetry_pub` and subscribes to:

| Topic prefix | Payload | UI behavior |
|---|---|---|
| `radar/` | JSON radar tracks | Emits `radar_tracks_received`; model/radar UI updates tracks. |
| `cam/` | JSON detections | Emits `detections_received`; camera tiles/model update detections. |
| `ir/` | JSON detections | Same as `cam/` for IR/night channels. |
| `motion/` | JSON motion state | Emits `motion_state_changed`; non-parked resets detection state and returns to mode 1. |
| `video/` | JSON video health | Emits `video_health_updated`; video-hole pool updates raw/inference stream routing. |
| `sys/health` | JSON manager health | Emits `health_updated`; bottom/status UI updates process/system state. |
| `sys/mask` | JSON channel mask | Emits `mask_updated`; UI updates mask state. |
| `alert/` | JSON alert event | Emits `alert_received`; alert/radar/camera UI updates. |
| `cmd/` | JSON external command | Emits `command_received`; UI model handles external commands. |

If no telemetry appears within the bridge probe window, the UI falls back to
local presentation/mock mode. This is useful for demos but is not proof that the
backend stack is running.

### UI Sends

The UI connects to `ui_commands_pub` and sends:

```text
topic: cmd/control
payload: JSON
```

Known UI-origin commands:

| Command | Created by | Effect |
|---|---|---|
| `set_tile` | tile layout changes | Currently handled by UI model/external command path; manager logs/ignores because it has no handler. |
| `video_active_streams` | `run_tactical_ui_video_holes_v1.py` geometry loop | Manager forwards to inference as `cmd/inference`. |

Note: tests sometimes send `cmd/manager`. The manager subscribes to `cmd/`, so
both `cmd/control` and `cmd/manager` are accepted.

## Video Holes

Sources:

```text
video_holes/runtime_loader.py
video_holes/hole_pool.py
video_holes/stream_router.py
video_holes/direct_tile.py
geometry_contract_runtime.py
real_ui_geometry_debug.py
```

Responsibilities:

- Load raw and inferred stream URIs from generated runtime/video health.
- Create native GStreamer/DeepStream windows in UI regions.
- Keep video frames outside ZMQ.
- Hide holes while settings is visible.
- Apply latest validated geometry when settings closes or layout changes.

ZMQ behavior:

- Does not directly subscribe to ZMQ.
- Receives `video/health` indirectly through the UI signal.
- Sends no ZMQ directly.
- Active stream/window commands are sent by `run_tactical_ui_video_holes_v1.py`
  through `TacticalUI._publish_cmd`.

Missing/currently limited:

- Visual/operator quality must still be validated on the real screen.
- Native window layering is sensitive; preserve settings-overlay hiding logic.

## Radar Process

Source:

```text
production/radar/radar_process.py
production/tools/fake_real_radar.py
production/bridge/protobuf_to_ui_json.py
```

There are two radar paths:

1. Simulated radar path in `production/radar/radar_process.py --simulate`.
2. Real-radar wrapper path, where `production/radar/radar_process.py` launches a
   configured external binary. The repository also has `fake_real_radar.py` for
   tests.

### Sim Radar Sends

The simulator publishes directly to `telemetry_ingress`:

| Topic | Payload | Consumer |
|---|---|---|
| `process/status` | JSON status for `radar` | Manager stores in `child_status`. |
| `radar/{installment}/tracks` | JSON tracks | Manager forwards to UI. |
| `alert/event` | JSON alert | Manager forwards to UI. |

Sim radar does not use protobuf init/control.

### Real/Fake Radar Receives

Real/fake radar uses protobuf control:

| Endpoint | Payload case | Radar behavior |
|---|---|---|
| `manager_to_radar` | `radar_init_req` | Configure radar IDs, IPs, ports, config content, tracks/debug output endpoints. Fake radar marks initialized and replies success. |
| `manager_to_radar` | `radar_toggle_id` | Intended to enable/disable radar IDs. Fake radar subscribes but does not implement meaningful behavior. |
| `manager_to_radar` | `heartbeat_ping` | Fake radar replies `heartbeat_pong`. Manager currently does not send periodic pings. |
| `manager_to_radar` | `turn_off_req` | Fake radar exits. Manager currently does not expose a normal turn-off send path. |

### Real/Fake Radar Sends

| Endpoint | Topic/Payload case | Payload | Consumer |
|---|---|---|---|
| `radar_to_manager` | `radar_init_client_req` | protobuf | Manager replies with `radar_init_req`. |
| `radar_to_manager` | `radar_init_res` | protobuf success/error | Manager records init ack. |
| `radar_to_manager` | `heartbeat_pong` | protobuf | Manager records heartbeat timestamp if received. |
| `radar_tracks` | topic `radar_det` | serialized `RecordedFrame` or `RecorderRadarDetection` | Radar bridge and recorder. |
| `radar_debug` | topic `radar_debug` | intended debug payload | Recorder; not implemented/tested in this repo. |

Current tested status:

- Sim radar JSON telemetry is tested through smoke paths.
- Protobuf radar bridge is tested with fake radar data.
- Real physical radar hardware/binary is not confirmed tested here.
- `radar_toggle_id` is sent by manager, but real behavior is not confirmed.
- Real radar debug stream is not confirmed implemented/tested.

## Radar Bridge

Source:

```text
production/bridge/protobuf_to_ui_json.py
```

Responsibilities:

- Subscribe to protobuf radar detection stream.
- Decode `RecordedFrame.radar_det` or `RecorderRadarDetection`.
- Convert tracks into UI JSON.
- Publish UI telemetry through `telemetry_ingress`.

### Radar Bridge Receives

| Endpoint | Topic | Payload | Behavior |
|---|---|---|---|
| `radar_tracks` | `radar_det` | protobuf bytes | Decode radar detection frames. |

### Radar Bridge Sends

| Endpoint | Topic | Payload | Consumer |
|---|---|---|---|
| `telemetry_ingress` | `radar/{installment}/tracks` | JSON UI radar tracks | Manager forwards to UI. |
| `telemetry_ingress` | `process/status` | JSON status for `radar_bridge` | Manager stores child status. |

Tested status:

- Tested with fake protobuf radar detection payloads.
- Depends on real radar publishing compatible `radar_det` frames for live real
  radar mode.

## Motion / IMU Process

Source:

```text
production/motion/motion_process.py
```

Responsibilities:

- Publish current motion state.
- Eventually publish IMU stream for recorder.

### Motion Sends

| Endpoint | Topic | Payload | Consumer |
|---|---|---|---|
| `telemetry_ingress` | `motion/state` | JSON `{state, vote}` | Manager forwards to UI. |
| `telemetry_ingress` | `process/status` | JSON status for `motion` | Manager stores child status. |

Current tested status:

- Simulated `motion/state` is tested.
- `imu` endpoint exists but the current sim motion process does not publish IMU
  protobuf/JSON data to it.
- Motion control endpoints are reserved but unused.

## Inference Process

Source:

```text
production/inference/inference_process.py
production/inference/deepstream_config_builder.py
```

Responsibilities:

- In sim mode, publish fake detections and video health.
- In DeepStream RTSP mode, run a GStreamer/DeepStream pipeline, track detections,
  publish detection metadata, publish video health, and optionally bind display
  branches into native UI windows.
- Publish visual detection stream for recorder.

### Inference Receives

| Endpoint | Topic | Payload | Behavior |
|---|---|---|---|
| `manager_to_inference` | `cmd/inference` | JSON `video_active_streams` or `set_active_video_streams` | Sets active stream IDs; if `windows` are provided in DeepStream render mode, binds/removes native display branches. |

Only DeepStream RTSP mode currently creates a control subscriber. Sim inference
does not consume active-stream commands.

### Inference Sends

To manager/UI:

| Endpoint | Topic | Payload | Consumer |
|---|---|---|---|
| `telemetry_ingress` | `process/status` | JSON status for `inference` | Manager stores child status. |
| `telemetry_ingress` | `video/health` | JSON stream health, raw/infer state, optional `infer_uri` | Manager forwards to UI/video holes. |
| `telemetry_ingress` | `cam/{installment}/detections` | JSON day detections | Manager forwards to UI. |
| `telemetry_ingress` | `ir/{installment}/detections` | JSON IR detections | Manager forwards to UI. |

To recorder:

| Endpoint | Topic | Payload | Consumer |
|---|---|---|---|
| `vis_detections` | `vis_det` | JSON detection payload bytes | Recorder records message metadata. |

Current tested status:

- Sim inference telemetry is tested.
- DeepStream RTSP mode exists and is the configured `profiles.sim` inference
  mode, but real camera/model/hardware behavior still needs target validation.
- Model plug-and-play testing is not yet implemented.

## Recorder Process

Source:

```text
production/recorder/recorder_process.py
```

Responsibilities:

- Request init from manager.
- Subscribe to configured stream endpoints after init and record-mask set.
- Write metadata JSONL files under the run directory.
- Publish recorder status.

### Recorder Receives

Protobuf control:

| Endpoint | Payload case | Behavior |
|---|---|---|
| `manager_to_recorder` | `recorder_init_req` | Validates stream endpoints/storage, configures stream states, replies `recorder_init_res`. |
| `manager_to_recorder` | `recorder_record_mask` | Sets/unsets per-stream output directories and SUB sockets, replies `recorder_record_mask_res`. |
| `manager_to_recorder` | `heartbeat_ping` | Replies `heartbeat_pong`; manager currently does not send periodic pings. |
| `manager_to_recorder` | `turn_off_req` | Stops loop; manager currently does not expose normal turn-off send path. |

Data streams after record mask:

| Endpoint | Topic | Payload | Behavior |
|---|---|---|---|
| `vis_detections` | configured topic, currently empty string | JSON detection multipart frames | Writes metadata record with frame count/sizes. |
| `radar_tracks` | configured topic, currently empty string | radar protobuf multipart frames | Writes metadata record with frame count/sizes. |
| `radar_debug` | configured topic, currently empty string | debug frames | Writes metadata if stream exists. |
| `imu` | configured topic, currently empty string | IMU frames | Writes metadata if stream exists. |

### Recorder Sends

| Endpoint | Topic/Payload case | Payload | Consumer |
|---|---|---|---|
| `recorder_to_manager` | `recorder_init_client_req` | protobuf | Manager replies with `recorder_init_req`. |
| `recorder_to_manager` | `recorder_init_res` | protobuf success/error | Manager records init ack and starts always-on recording. |
| `recorder_to_manager` | `recorder_record_mask_res` | protobuf success/error | Manager records last mask ack. |
| `recorder_to_manager` | `heartbeat_pong` | protobuf | Manager records heartbeat timestamp if received. |
| `telemetry_ingress` | `process/status` | JSON status for `recorder` | Manager stores child status. |
| `telemetry_ingress` | `recorder/status` | JSON recorder state and stream status | Manager forwards to UI. |

Current tested status:

- Python simulated recorder init, record-mask behavior, metadata JSONL, and
  status topic are tested.
- Real recorder binary is not implemented in this repo path unless configured
  externally and wrapped.
- Recorder records metadata about messages, not full rolling binary stream files
  in the Python simulator.

## GPIO Process

Source:

```text
production/gpio/gpio_extender_process.py
```

Responsibilities:

- Stub current GPIO/mask state.
- Publish mask telemetry for UI.

### GPIO Sends

| Endpoint | Topic | Payload | Consumer |
|---|---|---|---|
| `telemetry_ingress` | `process/status` | JSON status for `gpio` | Manager stores child status. |
| `telemetry_ingress` | `sys/mask` | JSON channel mask | Manager forwards to UI. |

Current tested status:

- Stub GPIO mask telemetry is tested through smoke paths.
- Real GPIO extender/control is not implemented here.
- `manager_to_gpio` and `gpio_to_manager` are reserved but unused.

## Legacy / Direct Simulator

Source:

```text
production/sim/sim_server.py
```

This is a standalone metadata simulator. It can either bind directly for UI demos
or connect to manager telemetry ingress.

Sends:

- `motion/state`
- `sys/health`
- `video/health`
- `radar/{installment}/tracks`
- `alert/event`

Important caveat:

- Manager drops incoming `sys/health` from children/sim and publishes its own
  canonical health.
- The current production manager child set normally uses dedicated radar,
  motion, inference, recorder, and GPIO processes rather than this all-in-one
  simulator.

## Message Catalog

### UI-Facing JSON Topics

| Topic | Sender | Receiver | Purpose |
|---|---|---|---|
| `sys/health` | manager | UI | Canonical system/process health. |
| `sys/event` | manager | UI | Lifecycle/control events. |
| `sys/mask` | GPIO stub or simulator | UI via manager | Channel mask state. |
| `process/status` | children | manager only | Child status heartbeat; manager stores, does not forward. |
| `motion/state` | motion or simulator | UI via manager | Vehicle motion state. |
| `video/health` | inference or simulator | UI/video holes via manager | Raw/inference stream health and inferred stream URIs. |
| `radar/{n}/tracks` | sim radar or radar bridge | UI via manager | UI radar tracks per installment. |
| `cam/{n}/detections` | inference | UI via manager | Day camera detections. |
| `ir/{n}/detections` | inference | UI via manager | IR/night detections. |
| `alert/event` | sim radar or simulator | UI via manager | Alert event. |
| `recorder/status` | recorder | UI via manager | Recorder init/recording/stream state. |

### JSON Command Topics

| Topic | Sender | Receiver | Purpose |
|---|---|---|---|
| `cmd/control` | UI | manager | UI command topic used by `TacticalUI._publish_cmd`. |
| `cmd/manager` | tests/tools | manager | Alternate manager command topic; accepted because manager subscribes to `cmd/`. |
| `cmd/inference` | manager | inference | Active streams/window binding command. |

### Protobuf Message Payload Cases

Implemented/active:

| Payload case | Direction | Current behavior |
|---|---|---|
| `radar_init_client_req` | radar -> manager | Real/fake radar requests init. |
| `radar_init_req` | manager -> radar | Manager sends radar configs/endpoints. |
| `radar_init_res` | radar -> manager | Manager records radar init ack. |
| `radar_toggle_id` | manager -> radar | Sent for UI enable/disable commands; real behavior not confirmed. |
| `recorder_init_client_req` | recorder -> manager | Recorder requests init. |
| `recorder_init_req` | manager -> recorder | Manager sends stream endpoints/storage. |
| `recorder_init_res` | recorder -> manager | Manager records init ack, starts always-on recording. |
| `recorder_record_mask` | manager -> recorder | Sets/unsets recording dirs per stream. |
| `recorder_record_mask_res` | recorder -> manager | Manager records mask ack. |
| `heartbeat_pong` | radar/recorder -> manager | Handler exists, but manager does not currently send periodic pings. |

Defined but not generally active in the manager:

| Payload case | Intended direction | Current status |
|---|---|---|
| `heartbeat_ping` | manager -> radar/recorder | Builder/child support exists; no manager periodic loop. |
| `turn_off_req`, `turn_off_res` | manager <-> child | Schema/child support exists; no normal manager send path. |
| `set_log_level_client_req`, `set_log_level_req`, `set_log_level_res` | manager <-> child | Schema exists; not wired into manager behavior. |
| `radar_set_debug` | manager -> radar | Schema exists; not wired into manager command handling. |
| `recorder_data_record` | stream payload/envelope | Schema exists; radar bridge can decode envelope form; not the common simulator path. |

## Current Tested / Untested Summary

Tested enough to rely on for current sim/profile work:

- Manager run-directory generation.
- Manager child lifecycle supervision.
- Manager JSON telemetry forwarding.
- UI telemetry subscription.
- Sim radar JSON tracks and alerts.
- Radar bridge with fake protobuf radar detections.
- Sim motion JSON telemetry.
- Inference sim telemetry.
- DeepStream inference code path exists and starts as configured, but needs live
  operator validation on target hardware/cameras.
- Recorder simulator init, stream mask, status, and metadata JSONL.
- GPIO stub mask telemetry.

Not complete or not confirmed tested:

- Real physical radar hardware and real C++ radar binary.
- Real radar toggle/debug behavior.
- Real radar debug stream.
- Real recorder binary and rolling binary stream files.
- Motion/IMU real data and `imu` stream publishing.
- GPIO real hardware/control path.
- Periodic protobuf heartbeat from manager.
- Protobuf turn-off/log-level/debug manager commands.
- Plug-and-play model testing for YOLO11 or other model swaps.
- Full operator-screen cosmetic/readability validation.

