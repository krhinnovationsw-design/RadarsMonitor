from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
import re
import yaml

@dataclass
class StreamConfig:
    id: int
    key: str
    label: str
    raw_uri: str
    infer_uri: str | None = None
    codec: str = "h264"

    @property
    def uri(self) -> str:
        return self.raw_uri

def mask_uri(uri: str) -> str:
    return re.sub(r"(rtsp://[^:/@]+:)[^@/]+@", r"\1****@", uri)

def load_streams(runtime_path: str | Path = "runtime.yaml") -> dict[int, StreamConfig]:
    data = yaml.safe_load(Path(runtime_path).read_text()) or {}
    user = str(data.get("camera_usr", "admin"))
    password = str(data.get("camera_pass", "password"))
    port = int(data.get("camera_rtsp_port", 554))
    subtype = str(data.get("camera_subtype", "0"))
    templates = data.get("camera_rtsp_templates") or [
        "rtsp://{user}:{password}@{ip}:{port}/cam/realmonitor?channel={channel}&subtype={subtype}"
    ]
    template = templates[0]
    streams: dict[int, StreamConfig] = {}
    for idx, cam in enumerate(data.get("camera_streams", [])):
        raw_uri = str(cam.get("rtsp_url") or template.format(
            user=quote(user, safe=""),
            password=quote(password, safe=""),
            ip=cam["ip"],
            port=port,
            channel=cam.get("channel", 1),
            subtype=cam.get("subtype", subtype),
        ))
        streams[idx] = StreamConfig(
            id=idx,
            key=str(cam.get("key", f"cam_{idx:02d}")),
            label=str(cam.get("label", f"CAM {idx:02d}")),
            raw_uri=raw_uri,
            infer_uri=cam.get("infer_rtsp_url") or cam.get("annotated_rtsp_url"),
            codec=str(cam.get("codec", "h264")).lower(),
        )
    return streams
