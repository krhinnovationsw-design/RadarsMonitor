#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import signal
import subprocess
import time
from queue import Empty, SimpleQueue
from pathlib import Path
from typing import Any

import zmq

from production.common.json_pub import JsonPublisher


LOG = logging.getLogger("radars.inference")
UNTRACKED_OBJECT_ID = (1 << 64) - 1


def _make(factory: str, name: str):
    from gi.repository import Gst

    element = Gst.ElementFactory.make(factory, name)
    if element is None:
        raise RuntimeError(f"Could not create GStreamer element {factory} name={name}")
    return element


def _codec_parts(codec: str) -> tuple[str, str]:
    codec = codec.lower()
    if codec in ("h264", "avc"):
        return "rtph264depay", "h264parse"
    if codec in ("h265", "hevc"):
        return "rtph265depay", "h265parse"
    raise ValueError(f"Unsupported codec: {codec}")


def _link_many(elements: list[Any]) -> None:
    for left, right in zip(elements, elements[1:]):
        if not left.link(right):
            raise RuntimeError(f"Failed to link {left.get_name()} -> {right.get_name()}")


def _configure_low_latency_queue(queue: Any) -> None:
    try:
        queue.set_property("leaky", 2)  # downstream: drop old buffers if a consumer stalls
    except Exception:
        pass
    for prop, value in (
        ("max-size-buffers", 1),
        ("max-size-bytes", 0),
        ("max-size-time", 0),
    ):
        try:
            queue.set_property(prop, value)
        except Exception:
            pass


def _set_if_supported(element: Any, prop: str, value: Any) -> None:
    try:
        if element.find_property(prop) is None:
            return
        element.set_property(prop, value)
    except Exception as exc:
        LOG.debug("%s property %s=%s ignored: %s", element.get_name(), prop, value, exc)


class SimInferenceProcess:
    def __init__(
        self,
        endpoint: str,
        *,
        connect: bool = False,
        config_path: str | Path | None = None,
        vis_bind: str = "tcp://*:5573",
    ) -> None:
        self.running = True
        self.pub = JsonPublisher(endpoint, connect=connect)
        self.config = self._load_config(config_path)
        self.streams = list(self.config.get("streams") or [])
        if not self.streams:
            self.streams = [{"id": i, "key": f"cam_{i:02d}", "label": f"CAM {i:02d}", "infer_uri": None} for i in range(16)]
        self.ctx = zmq.Context.instance()
        self.vis_pub = self.ctx.socket(zmq.PUB)
        self.vis_pub.bind(vis_bind)
        self.vis_bind = vis_bind
        self.phase = random.random() * math.tau
        self._closed = False

    @staticmethod
    def _load_config(config_path: str | Path | None) -> dict[str, Any]:
        if not config_path:
            return {}
        path = Path(config_path)
        if not path.exists():
            LOG.warning("inference config not found: %s", path)
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            LOG.warning("could not load inference config %s: %s", path, exc)
            return {}
        return payload if isinstance(payload, dict) else {}

    def loop(self) -> None:
        LOG.info("sim inference publishing to %s; vis metadata on %s", self.pub.endpoint, self.vis_bind)
        time.sleep(0.4)
        last_health = 0.0
        last_detection = 0.0
        try:
            while self.running:
                now = time.time()
                if now - last_health >= 1.0:
                    last_health = now
                    annotated = sum(1 for stream in self.streams if stream.get("infer_uri"))
                    self.pub.status("inference", mode="sim", streams=len(self.streams), annotated_streams=annotated)
                    self.pub.publish("video/health", {"schema": "radarsmonitor.video.health.v1", "streams": self._stream_health()})
                if now - last_detection >= 0.35:
                    last_detection = now
                    self._publish_detections()
                time.sleep(0.05)
        finally:
            self.close()

    def stop(self) -> None:
        self.running = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.vis_pub.close(linger=0)
        self.pub.close()

    def _stream_health(self) -> list[dict[str, Any]]:
        health: list[dict[str, Any]] = []
        for stream in self.streams:
            sid = int(stream.get("id", len(health)))
            infer_uri = stream.get("infer_uri")
            item = {
                "stream_id": sid,
                "key": stream.get("key", f"cam_{sid:02d}"),
                "raw_ok": True,
                "infer_ok": bool(infer_uri),
                "reason": "sim_annotated" if infer_uri else "sim_raw_only",
            }
            if infer_uri:
                item["infer_uri"] = str(infer_uri)
            health.append(item)
        return health

    def _publish_detections(self) -> None:
        self.phase += 0.08
        active_count = min(8, len(self.streams))
        for inst in range(active_count):
            mode = "ir" if inst % 2 else "cam"
            distance = 18.0 + math.sin(self.phase + inst) * 3.0
            payload = {
                "schema": "radarsmonitor.inference.detections.v1",
                "corner": inst // 2,
                "installment": inst,
                "channel": inst,
                "mode": "ir" if mode == "ir" else "day",
                "objects": [
                    {
                        "track_id": f"vis-{inst}",
                        "class": "person",
                        "conf": round(0.62 + random.random() * 0.18, 2),
                        "range_m": round(distance, 1),
                    }
                ],
            }
            self.pub.publish(f"{mode}/{inst}/detections", payload)
            self.vis_pub.send_multipart(
                [
                    b"vis_det",
                    json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                ]
            )


class DeepStreamRtspInferenceProcess:
    def __init__(
        self,
        endpoint: str,
        *,
        connect: bool = False,
        config_path: str | Path,
        control_connect: str = "",
        vis_bind: str = "",
    ) -> None:
        self.running = True
        self.pub = JsonPublisher(endpoint, connect=connect)
        self.config = SimInferenceProcess._load_config(config_path)
        self.streams = list(self.config.get("streams") or [])
        self.live = self.config.get("deepstream_live") or {}
        self.rtsp = self.config.get("rtsp_output") or {}
        self.render_mode = str(self.rtsp.get("render_mode", "deepstream")).lower()
        self.stream_by_source_id = {int(stream.get("id", idx)): stream for idx, stream in enumerate(self.streams)}
        configured_active = self.rtsp.get("active_stream_ids", [])
        self.max_active_outputs = max(0, int(self.rtsp.get("max_active_outputs", 4)))
        self.active_stream_ids: set[int] = set()
        self.output_valves: dict[int, Any] = {}
        self.output_tees: dict[int, Any] = {}
        self.display_valves: dict[int, Any] = {}
        self.display_sinks: dict[int, Any] = {}
        self.display_elements: dict[int, list[Any]] = {}
        self.display_tee_pads: dict[int, Any] = {}
        self.display_windows: dict[int, int] = {}
        self._set_active_streams([int(stream_id) for stream_id in configured_active], log_change=False)
        self.detection_queue: SimpleQueue[dict[str, Any]] = SimpleQueue()
        self.last_detection_emit: dict[int, float] = {}
        self.frame_counts: dict[int, int] = {}
        self.detection_counts: dict[int, int] = {}
        self.raw_object_counts: dict[int, int] = {}
        self.raw_class_counts: dict[int, dict[str, int]] = {}
        self.last_detection_counts_log = 0.0
        self.detection_publish_interval_sec = float(self.live.get("detection_publish_interval_sec", 0.25))
        self.person_min_confidence = float(self.live.get("person_min_confidence", 0.35))
        self.ir_person_min_confidence = float(self.live.get("ir_person_min_confidence", self.person_min_confidence))
        self.tracked_person_carry_sec = float(self.live.get("tracked_person_carry_sec", 1.2))
        self.bbox_linger_sec = float(self.live.get("bbox_linger_sec", 0.8))
        self.accepted_person_tracks: dict[tuple[int, int], tuple[float, float]] = {}
        self.recent_person_boxes: dict[int, dict[str, tuple[float, dict[str, Any]]]] = {}
        self.pipeline = None
        self.loop_obj = None
        self.bus = None
        self.control_sub = None
        self.vis_pub = zmq.Context.instance().socket(zmq.PUB)
        self.vis_pub.bind(str(vis_bind or self.config.get("vis_detections_bind", "tcp://*:5573")))
        self._closed = False
        if control_connect:
            self.control_sub = zmq.Context.instance().socket(zmq.SUB)
            self.control_sub.connect(control_connect)
            self.control_sub.setsockopt(zmq.SUBSCRIBE, b"cmd/")

    def loop(self) -> int:
        if not self.streams:
            LOG.error("No streams configured for inference")
            return 2
        try:
            self._start_pipeline()
        except Exception as exc:
            LOG.exception("failed to start DeepStream RTSP inference: %s", exc)
            return 2
        next_status = 0.0
        try:
            while self.running:
                self._drain_control()
                self._drain_detection_events()
                now = time.monotonic()
                if now >= next_status:
                    next_status = now + 1.0
                    self.pub.status(
                        "inference",
                        mode="deepstream_rtsp",
                        state="running",
                        streams=len(self.streams),
                        output_protocol=str(self.rtsp.get("protocol", "rtp")),
                        render_mode=self.render_mode,
                        udp_base_port=int(self.rtsp.get("udp_base_port", 5400)),
                        active_outputs=sorted(self.active_stream_ids),
                        frame_counts=self._frame_counts_snapshot(),
                        detection_counts=self._detection_counts_snapshot(),
                        raw_object_counts=self._raw_object_counts_snapshot(),
                    )
                    self.pub.publish("video/health", {"schema": "radarsmonitor.video.health.v1", "streams": self._stream_health()})
                time.sleep(0.1)
        finally:
            self.stop()
            self.close()
        return 0

    def _start_pipeline(self) -> None:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        self.pipeline = Gst.Pipeline.new("radarsmonitor_inference_annotated_rtp")
        if self.pipeline is None:
            raise RuntimeError("Could not create inference pipeline")

        mux = _make("nvstreammux", "streammux")
        mux.set_property("batch-size", len(self.streams))
        mux.set_property("live-source", 1)
        mux.set_property("width", int(self.live.get("streammux_width", 640)))
        mux.set_property("height", int(self.live.get("streammux_height", 640)))
        mux.set_property("batched-push-timeout", int(self.live.get("batched_push_timeout_usec", 33000)))
        mux.set_property("enable-padding", 1 if self.live.get("enable_padding", True) else 0)

        pgie = _make("nvinfer", "primary_gie")
        pgie.set_property("config-file-path", str(self.config["pgie_config_path"]))
        pgie_interval = int(self.live.get("pgie_interval", 0))
        pgie.set_property("interval", pgie_interval)
        LOG.info("DeepStream PGIE interval=%d", pgie_interval)
        try:
            pgie.set_property("batch-size", len(self.streams))
        except Exception:
            pass

        post_pgie: list[Any] = [pgie]
        if self.config.get("use_tracker") and self.config.get("tracker_config_path"):
            tracker = self._make_tracker()
            post_pgie.append(tracker)

        conv = _make("nvvideoconvert", "osd_convert")
        osd = _make("nvdsosd", "osd")
        demux = _make("nvstreamdemux", "streamdemux")
        self._attach_red_bbox_probe(osd)

        for element in [mux, *post_pgie, conv, osd, demux]:
            self.pipeline.add(element)
        _link_many([mux, *post_pgie, conv, osd, demux])

        self._add_sources(mux)
        self._add_output_branches(demux)

        self.bus = self.pipeline.get_bus()
        self.bus.add_signal_watch()
        self.bus.connect("message", self._on_bus)

        ret = self.pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("Failed to set inference pipeline to PLAYING")
        if self.render_mode == "deepstream":
            LOG.info("DeepStream direct display outputs enabled; no UI-side decode or RTP encode")
        elif self.max_active_outputs > 0:
            LOG.info(
                "DeepStream annotated RTP outputs available for up to %d streams on UDP ports %d-%d",
                self.max_active_outputs,
                int(self.rtsp.get("udp_base_port", 5400)),
                int(self.rtsp.get("udp_base_port", 5400)) + max(0, len(self.streams) - 1),
            )
        else:
            LOG.info("DeepStream annotated RTP outputs disabled; inference metadata remains active for all streams")

    def _attach_red_bbox_probe(self, osd: Any) -> None:
        from gi.repository import Gst

        try:
            import pyds
        except Exception as exc:
            LOG.warning("pyds unavailable; using default nvdsosd bbox colors: %s", exc)
            return
        sink_pad = osd.get_static_pad("sink")
        if sink_pad is None:
            LOG.warning("nvdsosd has no sink pad; cannot force red bbox color")
            return
        sink_pad.add_probe(Gst.PadProbeType.BUFFER, self._metadata_probe, pyds)
        LOG.info("DeepStream OSD bbox color forced to red; detection metadata publishing enabled")

    def _metadata_probe(self, _pad: Any, info: Any, pyds: Any) -> Any:
        from gi.repository import Gst

        gst_buffer = info.get_buffer()
        if not gst_buffer:
            return Gst.PadProbeReturn.OK
        batch_meta = pyds.gst_buffer_get_nvds_batch_meta(hash(gst_buffer))
        if not batch_meta:
            return Gst.PadProbeReturn.OK
        l_frame = batch_meta.frame_meta_list
        while l_frame is not None:
            try:
                frame_meta = pyds.NvDsFrameMeta.cast(l_frame.data)
            except StopIteration:
                break
            source_id = int(getattr(frame_meta, "source_id", getattr(frame_meta, "pad_index", 0)) or 0)
            min_person_confidence = self.ir_person_min_confidence if self._source_is_ir(source_id) else self.person_min_confidence
            now = time.monotonic()
            self.frame_counts[source_id] = self.frame_counts.get(source_id, 0) + 1
            self._log_detection_counts(now)
            objects: list[dict[str, Any]] = []
            current_track_ids: set[str] = set()
            raw_classes: dict[str, int] = {}
            l_obj = frame_meta.obj_meta_list
            while l_obj is not None:
                try:
                    obj_meta = pyds.NvDsObjectMeta.cast(l_obj.data)
                except StopIteration:
                    break
                obj_meta.rect_params.border_width = 3
                obj_meta.rect_params.border_color.set(1.0, 0.0, 0.0, 1.0)
                rect = obj_meta.rect_params
                class_name = str(getattr(obj_meta, "obj_label", "") or "").strip() or f"class_{int(obj_meta.class_id)}"
                confidence = float(getattr(obj_meta, "confidence", 0.0) or 0.0)
                raw_class_name = class_name.lower()
                raw_classes[raw_class_name] = raw_classes.get(raw_class_name, 0) + 1
                is_person = int(obj_meta.class_id) == 0 or class_name.lower() in {"person", "pedestrian", "human"}
                try:
                    raw_object_id = int(getattr(obj_meta, "object_id", -1))
                except Exception:
                    raw_object_id = -1
                has_tracker_id = raw_object_id >= 0 and raw_object_id != UNTRACKED_OBJECT_ID
                track_key = (source_id, raw_object_id)
                carried_confidence = confidence
                if is_person and confidence >= min_person_confidence and has_tracker_id:
                    self.accepted_person_tracks[track_key] = (now, confidence)
                elif is_person and has_tracker_id:
                    last_seen, last_confidence = self.accepted_person_tracks.get(track_key, (0.0, 0.0))
                    if now - last_seen <= self.tracked_person_carry_sec:
                        carried_confidence = last_confidence
                    else:
                        is_person = False
                if not is_person or carried_confidence < min_person_confidence:
                    obj_meta.rect_params.border_width = 0
                    obj_meta.rect_params.border_color.set(0.0, 0.0, 0.0, 0.0)
                    try:
                        obj_meta.text_params.display_text = ""
                    except Exception:
                        pass
                    try:
                        l_obj = l_obj.next
                    except StopIteration:
                        break
                    continue
                object_id = raw_object_id
                if not has_tracker_id:
                    object_id = int(obj_meta.class_id)
                track_id = f"vis-{source_id}-{object_id}"
                current_track_ids.add(track_id)
                item = {
                    "track_id": track_id,
                    "class": class_name.lower(),
                    "class_id": int(obj_meta.class_id),
                    "conf": round(carried_confidence, 4),
                    "bbox": {
                        "left": round(float(rect.left), 2),
                        "top": round(float(rect.top), 2),
                        "width": round(float(rect.width), 2),
                        "height": round(float(rect.height), 2),
                    },
                }
                objects.append(item)
                self._remember_person_box(source_id, now, item)
                try:
                    obj_meta.text_params.display_text = f"person {carried_confidence:.2f}"
                    obj_meta.text_params.set_bg_clr = 1
                    obj_meta.text_params.text_bg_clr.set(1.0, 0.0, 0.0, 0.55)
                except Exception:
                    pass
                try:
                    l_obj = l_obj.next
                except StopIteration:
                    break
            if raw_classes:
                self._record_raw_object_counts(source_id, raw_classes)
            held_objects = self._held_person_boxes(source_id, now, current_track_ids)
            for held in held_objects:
                try:
                    self._add_held_person_meta(batch_meta, frame_meta, held, pyds)
                except Exception as exc:
                    LOG.debug("could not add held person bbox source=%s track=%s: %s", source_id, held.get("track_id"), exc)
            if held_objects:
                objects.extend(held_objects)
            if objects:
                self._queue_detection_payload(source_id, objects)
            if len(self.accepted_person_tracks) > 4096:
                cutoff = now - max(5.0, self.tracked_person_carry_sec * 4.0)
                self.accepted_person_tracks = {
                    key: value for key, value in self.accepted_person_tracks.items() if value[0] >= cutoff
                }
            try:
                l_frame = l_frame.next
            except StopIteration:
                break
        return Gst.PadProbeReturn.OK

    def _remember_person_box(self, source_id: int, now: float, item: dict[str, Any]) -> None:
        track_id = str(item.get("track_id") or "")
        bbox = item.get("bbox")
        if not track_id or not isinstance(bbox, dict):
            return
        by_track = self.recent_person_boxes.setdefault(source_id, {})
        by_track[track_id] = (now, dict(item))

    def _held_person_boxes(self, source_id: int, now: float, current_track_ids: set[str]) -> list[dict[str, Any]]:
        by_track = self.recent_person_boxes.get(source_id)
        if not by_track:
            return []
        cutoff = now - max(0.0, self.bbox_linger_sec)
        held: list[dict[str, Any]] = []
        stale: list[str] = []
        for track_id, (last_seen, item) in by_track.items():
            if last_seen < cutoff:
                stale.append(track_id)
                continue
            if track_id in current_track_ids:
                continue
            held_item = dict(item)
            held_item["held"] = True
            held.append(held_item)
        for track_id in stale:
            by_track.pop(track_id, None)
        if not by_track:
            self.recent_person_boxes.pop(source_id, None)
        return held

    def _add_held_person_meta(self, batch_meta: Any, frame_meta: Any, item: dict[str, Any], pyds: Any) -> None:
        bbox = item.get("bbox")
        if not isinstance(bbox, dict):
            return
        obj_meta = pyds.nvds_acquire_obj_meta_from_pool(batch_meta)
        obj_meta.unique_component_id = 1
        obj_meta.class_id = 0
        obj_meta.object_id = UNTRACKED_OBJECT_ID
        obj_meta.confidence = float(item.get("conf", 0.0) or 0.0)
        try:
            obj_meta.obj_label = "person"
        except Exception:
            pass
        rect = obj_meta.rect_params
        rect.left = float(bbox.get("left", 0.0) or 0.0)
        rect.top = float(bbox.get("top", 0.0) or 0.0)
        rect.width = float(bbox.get("width", 0.0) or 0.0)
        rect.height = float(bbox.get("height", 0.0) or 0.0)
        rect.border_width = 3
        rect.border_color.set(1.0, 0.0, 0.0, 0.9)
        try:
            obj_meta.text_params.display_text = f"person {obj_meta.confidence:.2f}"
            obj_meta.text_params.set_bg_clr = 1
            obj_meta.text_params.text_bg_clr.set(1.0, 0.0, 0.0, 0.45)
        except Exception:
            pass
        pyds.nvds_add_obj_meta_to_frame(frame_meta, obj_meta, None)

    def _source_is_ir(self, source_id: int) -> bool:
        stream = self.stream_by_source_id.get(source_id, {})
        key = str(stream.get("key", f"cam_{source_id:02d}")).lower()
        mode = str(stream.get("mode", "")).lower()
        return mode == "ir" or any(token in key for token in ("night", "ir", "thermal"))

    def _queue_detection_payload(self, source_id: int, objects: list[dict[str, Any]]) -> None:
        now = time.monotonic()
        self.detection_counts[source_id] = self.detection_counts.get(source_id, 0) + len(objects)
        self._log_detection_counts(now)
        last_emit = self.last_detection_emit.get(source_id, 0.0)
        if now - last_emit < self.detection_publish_interval_sec:
            return
        self.last_detection_emit[source_id] = now
        stream = self.stream_by_source_id.get(source_id, {})
        is_ir = self._source_is_ir(source_id)
        installment = int(stream.get("installment", source_id // 2))
        payload = {
            "schema": "radarsmonitor.inference.detections.v1",
            "corner": installment // 2,
            "installment": installment,
            "channel": source_id,
            "stream_id": source_id,
            "mode": "ir" if is_ir else "day",
            "objects": objects,
        }
        self.detection_queue.put(payload)

    def _record_raw_object_counts(self, source_id: int, raw_classes: dict[str, int]) -> None:
        now = time.monotonic()
        self.raw_object_counts[source_id] = self.raw_object_counts.get(source_id, 0) + sum(raw_classes.values())
        per_class = self.raw_class_counts.setdefault(source_id, {})
        for class_name, count in raw_classes.items():
            per_class[class_name] = per_class.get(class_name, 0) + count
        self._log_detection_counts(now)

    def _log_detection_counts(self, now: float) -> None:
        if now - self.last_detection_counts_log < 5.0:
            return
        self.last_detection_counts_log = now
        LOG.info(
            "DeepStream detection counts frames=%s person=%s raw=%s classes=%s",
            self._frame_counts_snapshot(),
            self._detection_counts_snapshot(),
            self._raw_object_counts_snapshot(),
            self._top_raw_class_counts_snapshot(),
        )

    def _frame_counts_snapshot(self) -> dict[str, int]:
        return {str(stream_id): int(self.frame_counts.get(stream_id, 0)) for stream_id in sorted(self.stream_by_source_id)}

    def _detection_counts_snapshot(self) -> dict[str, int]:
        return {str(stream_id): int(self.detection_counts.get(stream_id, 0)) for stream_id in sorted(self.stream_by_source_id)}

    def _raw_object_counts_snapshot(self) -> dict[str, int]:
        return {str(stream_id): int(self.raw_object_counts.get(stream_id, 0)) for stream_id in sorted(self.stream_by_source_id)}

    def _top_raw_class_counts_snapshot(self) -> dict[str, dict[str, int]]:
        snapshot: dict[str, dict[str, int]] = {}
        for stream_id in sorted(self.stream_by_source_id):
            classes = self.raw_class_counts.get(stream_id, {})
            top = sorted(classes.items(), key=lambda item: item[1], reverse=True)[:5]
            snapshot[str(stream_id)] = {name: int(count) for name, count in top}
        return snapshot

    def _drain_detection_events(self) -> None:
        while True:
            try:
                payload = self.detection_queue.get_nowait()
            except Empty:
                return
            mode = "ir" if str(payload.get("mode", "day")).lower() == "ir" else "cam"
            topic = f"{mode}/{int(payload.get('installment', 0))}/detections"
            self.pub.publish(topic, payload)
            self.vis_pub.send_multipart(
                [
                    b"vis_det",
                    json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                ]
            )

    def _make_tracker(self):
        import yaml

        tracker = _make("nvtracker", "tracker")
        path = Path(str(self.config["tracker_config_path"]))
        settings = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(settings, dict):
            settings = settings.get("tracker", settings)
        if not isinstance(settings, dict):
            settings = {}
        prop_map = {
            "tracker-width": "tracker-width",
            "tracker-height": "tracker-height",
            "ll-lib-file": "ll-lib-file",
            "ll-config-file": "ll-config-file",
            "enable-batch-process": "enable-batch-process",
            "display-tracking-id": "display-tracking-id",
        }
        for key, prop in prop_map.items():
            if key not in settings:
                continue
            value = settings[key]
            if key == "ll-config-file":
                cfg_path = Path(str(value))
                if not cfg_path.is_absolute():
                    cfg_path = (path.parent / cfg_path).resolve()
                value = str(cfg_path)
            try:
                tracker.set_property(prop, value)
            except Exception as exc:
                LOG.debug("tracker property %s=%s ignored: %s", prop, value, exc)
        return tracker

    def _add_sources(self, mux: Any) -> None:
        from gi.repository import Gst

        latency = int(self.live.get("rtsp_latency_ms", 100))
        drop_interval = int(self.live.get("source_drop_frame_interval", 0))
        for index, stream in enumerate(self.streams):
            codec = str(stream.get("codec", "h264"))
            depay_name, parse_name = _codec_parts(codec)
            src = _make("rtspsrc", f"src_{index}")
            depay = _make(depay_name, f"depay_{index}")
            parse = _make(parse_name, f"parse_{index}")
            decoder = _make("nvv4l2decoder", f"decoder_{index}")
            queue = _make("queue", f"src_queue_{index}")
            _configure_low_latency_queue(queue)

            src.set_property("location", str(stream["raw_uri"]))
            src.set_property("latency", latency)
            src.set_property("drop-on-latency", True)
            src.set_property("protocols", 4)
            if drop_interval > 0:
                decoder.set_property("drop-frame-interval", drop_interval)
            try:
                decoder.set_property("enable-max-performance", True)
            except Exception:
                pass

            for element in [src, depay, parse, decoder, queue]:
                self.pipeline.add(element)
            _link_many([depay, parse, decoder, queue])

            sink_pad = mux.get_request_pad(f"sink_{index}")
            if sink_pad is None:
                raise RuntimeError(f"Could not get nvstreammux sink_{index}")
            src_pad = queue.get_static_pad("src")
            if src_pad is None:
                raise RuntimeError(f"Source queue {index} has no src pad")
            if src_pad.link(sink_pad) != Gst.PadLinkReturn.OK:
                raise RuntimeError(f"Could not link source queue {index} to streammux")

            def on_pad_added(_src: Any, pad: Any, depay_element: Any = depay) -> None:
                pad_caps = pad.get_current_caps()
                if pad_caps and "video" not in pad_caps.to_string():
                    return
                sink = depay_element.get_static_pad("sink")
                if sink and not sink.is_linked():
                    pad.link(sink)

            src.connect("pad-added", on_pad_added)

    def _add_output_branches(self, demux: Any) -> None:
        from gi.repository import Gst

        codec = str(self.rtsp.get("codec", "h264")).lower()
        bitrate = int(self.rtsp.get("bitrate", 4_000_000))
        udp_base = int(self.rtsp.get("udp_base_port", 5400))
        for index, _stream in enumerate(self.streams):
            tee = _make("tee", f"out_tee_{index}")
            self.output_tees[index] = tee
            if self.render_mode == "deepstream":
                queue = _make("queue", f"display_drop_queue_{index}")
                sink = _make("fakesink", f"display_drop_sink_{index}")
                _configure_low_latency_queue(queue)
                sink.set_property("sync", False)
                sink.set_property("async", False)
                for element in [tee, queue, sink]:
                    self.pipeline.add(element)
                _link_many([queue, sink])
            else:
                valve = _make("valve", f"annotated_valve_{index}")
                queue = _make("queue", f"rtsp_queue_{index}")
                conv = _make("nvvideoconvert", f"out_convert_{index}")
                caps = _make("capsfilter", f"out_caps_{index}")
                encoder = _make("nvv4l2h264enc" if codec == "h264" else "nvv4l2h265enc", f"encoder_{index}")
                parser = _make("h264parse" if codec == "h264" else "h265parse", f"out_parse_{index}")
                pay = _make("rtph264pay" if codec == "h264" else "rtph265pay", f"pay_{index}")
                sink = _make("udpsink", f"udp_sink_{index}")

                _configure_low_latency_queue(queue)
                caps.set_property("caps", Gst.Caps.from_string("video/x-raw(memory:NVMM), format=NV12"))
                self._configure_encoder(encoder, bitrate)
                pay.set_property("pt", 96)
                sink.set_property("host", "127.0.0.1")
                sink.set_property("port", udp_base + index)
                sink.set_property("sync", False)
                sink.set_property("async", False)
                valve.set_property("drop", index not in self.active_stream_ids)
                self.output_valves[index] = valve

                for element in [tee, valve, queue, conv, caps, encoder, parser, pay, sink]:
                    self.pipeline.add(element)
                _link_many([valve, queue, conv, caps, encoder, parser, pay, sink])

            src_pad = demux.get_request_pad(f"src_{index}")
            tee_sink_pad = tee.get_static_pad("sink")
            if src_pad is None or tee_sink_pad is None:
                raise RuntimeError(f"Could not create demux branch {index}")
            if src_pad.link(tee_sink_pad) != Gst.PadLinkReturn.OK:
                raise RuntimeError(f"Could not link demux branch {index} to tee")
            tee_src_pad = tee.get_request_pad("src_%u")
            branch_sink_pad = queue.get_static_pad("sink")
            if tee_src_pad is None or branch_sink_pad is None:
                raise RuntimeError(f"Could not create RTSP tee branch {index}")
            if tee_src_pad.link(branch_sink_pad) != Gst.PadLinkReturn.OK:
                raise RuntimeError(f"Could not link tee branch {index} to RTSP queue")

    def _configure_encoder(self, encoder: Any, bitrate: int) -> None:
        _set_if_supported(encoder, "bitrate", bitrate)
        _set_if_supported(encoder, "peak-bitrate", bitrate)
        _set_if_supported(encoder, "vbv-size", bitrate)
        _set_if_supported(encoder, "control-rate", 0)
        _set_if_supported(encoder, "maxperf-enable", True)
        _set_if_supported(encoder, "preset-level", 1)
        _set_if_supported(encoder, "num-B-Frames", 0)
        _set_if_supported(encoder, "num-Ref-Frames", 1)
        _set_if_supported(encoder, "iframeinterval", 30)
        _set_if_supported(encoder, "idrinterval", 30)
        _set_if_supported(encoder, "insert-sps-pps", True)
        _set_if_supported(encoder, "copy-timestamp", True)
        _set_if_supported(encoder, "qos", True)
        _set_if_supported(encoder, "output-io-mode", 5)

    def _drain_control(self) -> None:
        if self.control_sub is None:
            return
        while True:
            try:
                frames = self.control_sub.recv_multipart(flags=zmq.NOBLOCK)
            except zmq.Again:
                return
            if len(frames) < 2:
                continue
            try:
                payload = json.loads(frames[1].decode("utf-8"))
            except Exception:
                continue
            if str(payload.get("cmd", "")) not in {"video_active_streams", "set_active_video_streams"}:
                continue
            stream_ids = payload.get("stream_ids", [])
            if not isinstance(stream_ids, list):
                continue
            windows = payload.get("windows", [])
            if isinstance(windows, list):
                LOG.info("received display control streams=%s windows=%d", stream_ids, len(windows))
                self._set_display_windows(windows)
            else:
                LOG.info("received display control streams=%s windows=0", stream_ids)
            self._set_active_streams([int(stream_id) for stream_id in stream_ids])

    def _set_display_windows(self, windows: list[Any]) -> None:
        if self.render_mode != "deepstream":
            return
        import gi

        gi.require_version("GstVideo", "1.0")
        from gi.repository import GstVideo

        next_windows: dict[int, int] = {}
        for item in windows:
            if not isinstance(item, dict):
                LOG.warning("invalid display window item: %s", item)
                continue
            try:
                stream_id = int(item["stream_id"])
                window_id = int(item["window_id"])
            except Exception:
                LOG.warning("invalid display window payload item: %s", item)
                continue
            if stream_id not in self.display_sinks or window_id <= 0:
                if stream_id not in self.output_tees:
                    LOG.warning("display window references unknown stream_id=%s item=%s", stream_id, item)
                    continue
            next_windows[stream_id] = window_id
        if next_windows == self.display_windows:
            return
        for stream_id in sorted(set(self.display_sinks) - set(next_windows)):
            self._remove_display_branch(stream_id)
        self.display_windows = next_windows
        for stream_id, window_id in self.display_windows.items():
            try:
                self._ensure_display_branch(stream_id, window_id, GstVideo)
            except Exception as exc:
                LOG.error("could not bind DeepStream display branch stream=%s window=%s: %s", stream_id, window_id, exc)
        for index, valve in self.display_valves.items():
            valve.set_property("drop", index not in self.active_stream_ids or index not in self.display_windows)
        LOG.info("DeepStream display windows now %s", self.display_windows)

    def _ensure_display_branch(self, stream_id: int, window_id: int, GstVideo: Any) -> None:
        from gi.repository import Gst

        if self.pipeline is None:
            return
        if stream_id in self.display_sinks:
            GstVideo.VideoOverlay.set_window_handle(self.display_sinks[stream_id], window_id)
            return
        tee = self.output_tees.get(stream_id)
        if tee is None:
            return

        valve = _make("valve", f"display_valve_{stream_id}")
        queue = _make("queue", f"display_queue_{stream_id}")
        sink = _make("nveglglessink", f"display_sink_{stream_id}")
        _configure_low_latency_queue(queue)
        valve.set_property("drop", True)
        display_sync = bool(self.live.get("display_sink_sync", False))
        display_qos = bool(self.live.get("display_qos", False))
        display_max_lateness = int(self.live.get("display_max_lateness_ns", -1))
        sink.set_property("sync", display_sync)
        sink.set_property("async", False)
        _set_if_supported(sink, "create-window", False)
        _set_if_supported(sink, "qos", display_qos)
        if display_max_lateness >= 0:
            _set_if_supported(sink, "max-lateness", display_max_lateness)
        _set_if_supported(sink, "processing-deadline", 0)
        _set_if_supported(sink, "force-aspect-ratio", True)
        GstVideo.VideoOverlay.set_window_handle(sink, window_id)

        for element in [valve, queue, sink]:
            self.pipeline.add(element)
        _link_many([valve, queue, sink])
        tee_src_pad = tee.get_request_pad("src_%u")
        valve_sink_pad = valve.get_static_pad("sink")
        if tee_src_pad is None or valve_sink_pad is None:
            raise RuntimeError(f"Could not create display tee branch {stream_id}")
        if tee_src_pad.link(valve_sink_pad) != Gst.PadLinkReturn.OK:
            raise RuntimeError(f"Could not link display tee branch {stream_id}")
        for element in [valve, queue, sink]:
            element.sync_state_with_parent()
        self.display_valves[stream_id] = valve
        self.display_sinks[stream_id] = sink
        self.display_elements[stream_id] = [valve, queue, sink]
        self.display_tee_pads[stream_id] = tee_src_pad

    def _remove_display_branch(self, stream_id: int) -> None:
        from gi.repository import Gst

        if self.pipeline is None:
            return
        valve = self.display_valves.pop(stream_id, None)
        if valve is not None:
            try:
                valve.set_property("drop", True)
            except Exception:
                pass
        tee = self.output_tees.get(stream_id)
        tee_pad = self.display_tee_pads.pop(stream_id, None)
        if tee is not None and tee_pad is not None:
            try:
                tee.release_request_pad(tee_pad)
            except Exception as exc:
                LOG.debug("could not release display tee pad stream=%s: %s", stream_id, exc)
        self.display_sinks.pop(stream_id, None)
        elements = self.display_elements.pop(stream_id, [])
        for element in elements:
            try:
                element.set_state(Gst.State.NULL)
            except Exception:
                pass
        for element in elements:
            try:
                self.pipeline.remove(element)
            except Exception as exc:
                LOG.debug("could not remove display element stream=%s element=%s: %s", stream_id, element, exc)

    def _set_active_streams(self, stream_ids: list[int], *, log_change: bool = True) -> None:
        valid_ids = {int(stream.get("id", idx)) for idx, stream in enumerate(self.streams)}
        ordered: list[int] = []
        for stream_id in stream_ids:
            if stream_id in valid_ids and stream_id not in ordered:
                ordered.append(stream_id)
        if self.max_active_outputs > 0:
            ordered = ordered[: self.max_active_outputs]
        else:
            ordered = []
        next_ids = set(ordered)
        if next_ids == self.active_stream_ids:
            return
        self.active_stream_ids = next_ids
        for index, valve in self.output_valves.items():
            valve.set_property("drop", index not in self.active_stream_ids)
        for index, valve in self.display_valves.items():
            valve.set_property("drop", index not in self.active_stream_ids or index not in self.display_windows)
        if log_change:
            label = "display" if self.render_mode == "deepstream" else "annotated"
            LOG.info("active %s outputs now %s (requested=%s max=%d)", label, ordered, stream_ids, self.max_active_outputs)

    def _on_bus(self, _bus: Any, msg: Any) -> None:
        from gi.repository import Gst

        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            LOG.error("inference pipeline error: %s debug=%s", err, dbg)
            self.running = False
        elif msg.type == Gst.MessageType.EOS:
            LOG.warning("inference pipeline EOS")
            self.running = False

    def _stream_health(self) -> list[dict[str, Any]]:
        health: list[dict[str, Any]] = []
        for stream in self.streams:
            sid = int(stream.get("id", len(health)))
            infer_uri = stream.get("infer_uri")
            infer_ok = sid in self.active_stream_ids
            health.append(
                {
                    "stream_id": sid,
                    "key": stream.get("key", f"cam_{sid:02d}"),
                    "raw_ok": True,
                    "infer_ok": infer_ok,
                    "infer_uri": str(infer_uri),
                    "reason": "deepstream_annotated_rtp_active" if infer_ok else "deepstream_annotated_rtp_inactive",
                }
            )
        return health

    def stop(self) -> None:
        from gi.repository import Gst

        self.running = False
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.control_sub is not None:
            self.control_sub.close(linger=0)
        self.vis_pub.close(linger=0)
        self.pub.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Inference process")
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--deepstream-rtsp", action="store_true", help="run one DeepStream pipeline and publish annotated RTSP outputs")
    parser.add_argument("--endpoint", default="tcp://127.0.0.1:5557")
    parser.add_argument("--connect", action="store_true")
    parser.add_argument("--config", default=os.environ.get("RADARSMONITOR_INFERENCE_CONFIG", ""))
    parser.add_argument("--control-connect", default=os.environ.get("RADARSMONITOR_INFERENCE_CONTROL_CONNECT", ""))
    parser.add_argument("--vis-bind", default=os.environ.get("RADARSMONITOR_VIS_DETECTIONS_BIND", "tcp://*:5573"))
    parser.add_argument("--binary", default=os.environ.get("RADARSMONITOR_INFERENCE_BINARY", ""))
    parser.add_argument("--binary-arg", action="append", default=[])
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    if args.deepstream_rtsp:
        proc_ds = DeepStreamRtspInferenceProcess(
            args.endpoint,
            connect=args.connect,
            config_path=args.config,
            control_connect=args.control_connect,
            vis_bind=args.vis_bind,
        )
        signal.signal(signal.SIGTERM, lambda *_: proc_ds.stop())
        signal.signal(signal.SIGINT, lambda *_: proc_ds.stop())
        return proc_ds.loop()
    if not args.simulate:
        binary = Path(args.binary).expanduser() if args.binary else None
        if binary is None or not binary.exists():
            raise SystemExit(f"real inference binary not found: {args.binary or '<unset>'}")
        command = [str(binary.resolve()), *args.binary_arg]
        LOG.info("starting real inference binary: %s", command)
        proc_real = subprocess.Popen(command, start_new_session=True)

        def stop_real(*_: object) -> None:
            if proc_real.poll() is None:
                proc_real.terminate()

        signal.signal(signal.SIGTERM, stop_real)
        signal.signal(signal.SIGINT, stop_real)
        try:
            return int(proc_real.wait())
        except KeyboardInterrupt:
            stop_real()
            return int(proc_real.wait(timeout=4.0))
    proc = SimInferenceProcess(args.endpoint, connect=args.connect, config_path=args.config, vis_bind=args.vis_bind)
    signal.signal(signal.SIGTERM, lambda *_: proc.stop())
    signal.signal(signal.SIGINT, lambda *_: proc.stop())
    proc.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
