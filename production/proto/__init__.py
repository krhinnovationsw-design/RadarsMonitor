from __future__ import annotations

import os


# The Jetson image currently has protoc 3.12 while the Python protobuf package
# expects newer generated descriptors. This keeps the generated team proto
# importable until the toolchain is upgraded.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
