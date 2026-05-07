# Team Car Streamer Architecture Notes

Source reviewed: `/home/nevo/Downloads/car_streamer-organize.zip`

Date reviewed: 2026-05-06

These notes capture the production patterns we should reuse while building the RadarsMonitor manager and process graph.

## Main Decisions To Reuse

### Manager-mediated init

Radar and recorder do not receive their full runtime config on the command line. They start with only manager communication endpoints, then send an init-client request over ZMQ. The manager replies with a typed protobuf init payload.

This is the right shape for our final system because children can restart independently and ask the manager for the same current config again.

Existing examples:

- `RadarInitClientRequest -> RadarInitRequest -> RadarInitResponse`
- `RecorderInitClientRequest -> RecorderInitRequest -> RecorderInitResponse`

### Protobuf control envelope

The team control protocol uses `communication.proto`. All control messages are wrapped in one `radar_manager.Message` envelope with a `oneof payload`.

The ZMQ frame shape is:

```text
[4-byte big-endian payload field number][serialized Message protobuf]
```

SUB sockets subscribe to the 4-byte prefix for the payload case they want. This gives a compact typed control plane while keeping ZMQ PUB/SUB semantics.

### Retry init requests

Both radar and recorder retry init-client requests every 500 ms until the manager response arrives. This handles the normal ZMQ PUB/SUB slow-joiner behavior and makes startup order more forgiving.

### Radar process shape

The real radar code is a threaded C++ pipeline:

```text
hardware reader
  -> raw queue
  -> TI mmWave packet parser
  -> parsed queue
  -> tracker thread
  -> tracks queue
  -> ZMQ sender
```

The manager can send heartbeat, log-level, turn-off, debug toggle, per-radar enable/disable, and runtime re-init messages.

### Recorder stream masks

Recorder init declares available streams and storage caps. Recording itself is controlled later with `RecorderRecordMask`.

Each stream update has three meanings:

- `PathSet`: enable stream and write under the absolute directory.
- `PathUnset`: disable stream and close its socket/writer.
- no `kind`: leave this stream unchanged.

This is a strong model for continuous recording, event clips, and partial stream capture.

### Rolling storage

The recorder writes rolling segment files, rotates by `max_file_bytes`, and evicts old segments by `max_total_bytes`. We should reuse this storage model for protobuf/binary metadata. JSON logs should stay separate in the logger process.

### No frames over ZMQ

Both systems agree: ZMQ carries control, metadata, telemetry, and recorder payloads. Video frames stay in RTSP/GStreamer/DeepStream/native sinks.

## How This Maps To RadarsMonitor

Keep two planes during the transition:

- Protobuf control plane for manager/radar/recorder and later motion/inference/GPIO.
- JSON telemetry plane for the tactical UI, because the current UI already consumes `radar/*`, `motion/state`, `video/health`, `sys/health`, and `alert/event`.

If the real C++ radar publishes protobuf recorder frames, add a bridge process that decodes them and republishes UI-compatible JSON radar tracks.

## Endpoint Rule

The team sample runner has a possible `5561` collision between recorder responses and radar track data depending on defaults. Our generated endpoint map must validate duplicate bind ports before starting any process.

Also, our current tactical UI uses:

- telemetry SUB on `5557`
- command PUB on `5558`

So Phase 1 keeps those two ports for the UI and moves internal manager control channels to a clean range above `5600`.

