from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

import gi
gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo

from PyQt6.QtCore import Qt, QRect
from PyQt6.QtWidgets import QLabel, QWidget

from video_holes.runtime_loader import StreamConfig, mask_uri

LATENCY = 100


def make(factory: str, name: str):
    e = Gst.ElementFactory.make(factory, name)
    if e is None:
        raise RuntimeError(f"Could not create {factory} name={name}")
    print(f"CREATE {factory} name={name}", flush=True)
    return e


def link(a, b):
    print(f"LINK {a.get_name()} -> {b.get_name()}", flush=True)
    if not a.link(b):
        raise RuntimeError(f"Failed to link {a.get_name()} -> {b.get_name()}")


def link_many(elements):
    for a, b in zip(elements, elements[1:]):
        link(a, b)


def configure_low_latency_queue(queue):
    try:
        queue.set_property("leaky", 2)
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


def codec_parts(codec: str):
    codec = codec.lower()
    if codec in ("h264", "avc"):
        return "rtph264depay", "h264parse"
    if codec in ("h265", "hevc"):
        return "rtph265depay", "h265parse"
    raise ValueError(f"Unsupported codec: {codec}")


def rtp_caps(codec: str, payload: int) -> Gst.Caps:
    encoding = "H264" if codec.lower() in ("h264", "avc") else "H265"
    return Gst.Caps.from_string(
        f"application/x-rtp, media=video, clock-rate=90000, encoding-name={encoding}, payload={int(payload)}"
    )


class VideoHole(QWidget):
    """Native QWidget that acts as a real video target.

    It is intentionally a child of the tactical content area.
    """
    def __init__(self, parent, slot: int):
        super().__init__(parent)
        self.slot = slot
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self.setStyleSheet("background:black; border:1px solid #00BCD4;")
        self.hide()

        # Small status label outside the native video surface is unreliable if on top,
        # so keep it as sibling-like child but do not rely on it for production.
        self._last_rect = QRect()

    def set_region(self, x: int, y: int, w: int, h: int):
        # Shrink a little so the original tactical tile border is still visible.
        # Native video can cover Qt chrome, so this leaves the UI frame readable.
        pad = 3
        nx, ny = int(x) + pad, int(y) + pad
        nw, nh = max(32, int(w) - pad * 2), max(32, int(h) - pad * 2)
        rect = QRect(nx, ny, nw, nh)
        if rect != self._last_rect:
            print(f"HOLE slot={self.slot} rect=({nx},{ny},{nw},{nh})", flush=True)
            self.setGeometry(rect)
            self._last_rect = rect
        self.show()
        self.raise_()

    def hide_hole(self):
        self.lower()
        self.hide()
        self.setGeometry(0, 0, 1, 1)
        self._last_rect = QRect()


class DirectRtspTile:
    """One RTSP pipeline bound to one VideoHole."""

    def __init__(self, hole: VideoHole, name: str):
        self.hole = hole
        self.name = name
        self.pipeline = None
        self.sink = None
        self.bus = None
        self.stream_id: int | None = None
        self.stream: StreamConfig | None = None
        self.state = "EMPTY"
        self.last_error = ""
        self.started_at = 0.0

    def ensure_stream(self, stream: StreamConfig):
        if self.stream_id == stream.id and self.stream and self.stream.uri == stream.uri and self.pipeline is not None:
            return
        self.start(stream)

    def start(self, stream: StreamConfig):
        self.stop()
        self.stream = stream
        self.stream_id = stream.id
        self.state = "STARTING"
        self.last_error = ""
        self.started_at = time.time()

        print(f"{self.name} START stream={stream.id} {stream.label} {mask_uri(stream.uri)}", flush=True)
        self.pipeline, self.sink = self._build_pipeline(stream)

        winid = int(self.hole.winId())
        print(f"{self.name} WINID={winid}", flush=True)
        GstVideo.VideoOverlay.set_window_handle(self.sink, winid)
        print(f"{self.name} OK set_window_handle", flush=True)

        self.bus = self.pipeline.get_bus()
        self.bus.add_signal_watch()
        self.bus.connect("message", self._on_bus)

        ret = self.pipeline.set_state(Gst.State.PLAYING)
        print(f"{self.name} set_state PLAYING: {ret.value_nick}", flush=True)

    def stop(self):
        if self.pipeline is not None:
            print(f"{self.name} STOP pipeline stream={self.stream_id}", flush=True)
            try:
                self.pipeline.set_state(Gst.State.NULL)
            except Exception as e:
                print(f"{self.name} STOP error: {e}", flush=True)
            if self.bus is not None:
                try:
                    self.bus.remove_signal_watch()
                except Exception:
                    pass
            self.pipeline = None
        self.sink = None
        self.bus = None
        self.stream_id = None
        self.stream = None
        self.state = "EMPTY"

    def _build_pipeline(self, stream: StreamConfig):
        parsed = urlparse(stream.uri)
        if parsed.scheme in {"rtp", "udp"}:
            return self._build_rtp_pipeline(stream, parsed)
        return self._build_rtsp_pipeline(stream)

    def _build_rtp_pipeline(self, stream: StreamConfig, parsed):
        query = parse_qs(parsed.query)
        codec = (query.get("codec", [stream.codec])[0] or stream.codec).lower()
        payload = int(query.get("payload", ["96"])[0])
        port = parsed.port
        if port is None:
            raise RuntimeError(f"RTP annotated stream URI is missing a port: {stream.uri}")

        depay_name, parse_name = codec_parts(codec)
        pipeline = Gst.Pipeline.new(f"{self.name}_direct_rtp_{stream.id}")

        src = make("udpsrc", f"{self.name}_udpsrc")
        queue = make("queue", f"{self.name}_rtp_queue")
        depay = make(depay_name, f"{self.name}_depay")
        parse = make(parse_name, f"{self.name}_parse")
        dec = make("nvv4l2decoder", f"{self.name}_decoder")
        caps = make("capsfilter", f"{self.name}_nvmm_caps")
        sink = make("nveglglessink", f"{self.name}_sink")

        src.set_property("port", port)
        try:
            src.set_property("buffer-size", 65536)
        except Exception:
            pass
        if parsed.hostname and parsed.hostname not in {"0.0.0.0", "127.0.0.1", "localhost"}:
            src.set_property("address", parsed.hostname)
        src.set_property("caps", rtp_caps(codec, payload))
        configure_low_latency_queue(queue)
        try:
            dec.set_property("enable-max-performance", True)
        except Exception:
            pass

        caps.set_property("caps", Gst.Caps.from_string("video/x-raw(memory:NVMM)"))
        sink.set_property("sync", False)
        sink.set_property("async", False)

        for e in [src, queue, depay, parse, dec, caps, sink]:
            pipeline.add(e)
        link_many([src, queue, depay, parse, dec, caps, sink])
        return pipeline, sink

    def _build_rtsp_pipeline(self, stream: StreamConfig):
        depay_name, parse_name = codec_parts(stream.codec)
        pipeline = Gst.Pipeline.new(f"{self.name}_direct_rtsp_{stream.id}")

        src = make("rtspsrc", f"{self.name}_rtspsrc")
        depay = make(depay_name, f"{self.name}_depay")
        parse = make(parse_name, f"{self.name}_parse")
        dec = make("nvv4l2decoder", f"{self.name}_decoder")
        caps = make("capsfilter", f"{self.name}_nvmm_caps")
        sink = make("nveglglessink", f"{self.name}_sink")

        src.set_property("location", stream.uri)
        src.set_property("latency", LATENCY)
        src.set_property("protocols", 4)
        try:
            src.set_property("drop-on-latency", True)
        except Exception:
            pass
        try:
            dec.set_property("enable-max-performance", True)
        except Exception:
            pass

        # Variant A from the hardening tests: no nvvideoconvert.
        caps.set_property("caps", Gst.Caps.from_string("video/x-raw(memory:NVMM)"))
        sink.set_property("sync", False)
        sink.set_property("async", False)

        for e in [src, depay, parse, dec, caps, sink]:
            pipeline.add(e)

        link_many([depay, parse, dec, caps, sink])

        def on_pad_added(_src, pad):
            caps_obj = pad.get_current_caps()
            print(f"{self.name} RTSP pad-added:", caps_obj.to_string() if caps_obj else "", flush=True)
            sink_pad = depay.get_static_pad("sink")
            if sink_pad and not sink_pad.is_linked():
                ret = pad.link(sink_pad)
                print(f"{self.name} rtspsrc -> depay:", ret, flush=True)

        src.connect("pad-added", on_pad_added)
        return pipeline, sink

    def _on_bus(self, _bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            self.state = "ERROR"
            self.last_error = str(err)
            print(f"{self.name} GST ERROR:", err, flush=True)
            print(f"{self.name} GST DEBUG:", dbg, flush=True)
        elif msg.type == Gst.MessageType.WARNING:
            err, dbg = msg.parse_warning()
            print(f"{self.name} GST WARNING:", err, flush=True)
            print(f"{self.name} GST WARNING DEBUG:", dbg, flush=True)
        elif msg.type == Gst.MessageType.STATE_CHANGED and msg.src == self.pipeline:
            old, new, pending = msg.parse_state_changed()
            print(f"{self.name} PIPELINE STATE: {old.value_nick} -> {new.value_nick}", flush=True)
            if new == Gst.State.PLAYING:
                self.state = "PLAYING"
