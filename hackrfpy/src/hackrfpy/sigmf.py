#! /usr/bin/python3

##--------------------------------------------------------------------\
#   hackrfpy
#   'src/hackrfpy/sigmf.py'
#
#   Minimal SigMF metadata writer. Writes a '<capture>.sigmf-meta' sidecar so
#   recordings are self-describing instead of headerless int8 blobs. Follows
#   the SigMF core namespace; HackRF native format is interleaved signed 8-bit
#   I/Q -> datatype "ci8".
#
#
#   Author(s): Lauren Linkous
#   Last Update: December 22, 2026
##--------------------------------------------------------------------\

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any


_OWN_NAMESPACES = {"hackrf": "1.0.0", "hackrfpy": "1.0.0"}


def file_sha256(path: str) -> str:
    # streamed, so a multi-GB capture is not read into memory
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_sigmf_meta(data_path: str, freq: float, sample_rate: float, *,
                     lna: int | None = None, vga: int | None = None,
                     amp: bool | None = None, datatype: str = "ci8",
                     extra: dict[str, Any] | None = None,
                     start_time: datetime | None = None) -> str:
    """Write a SigMF .sigmf-meta sidecar for an IQ file.

    Records datatype (ci8 by default), sample rate, center frequency,
    gains under the declared hackrf extension, and a capture timestamp.

    start_time: when the capture started (timezone-aware). Without it the
        timestamp is the moment this function runs, which for a sidecar written
        after a capture is its END.
    extra: more keys for the global object. Namespaces it uses are declared in
        core:extensions automatically (version "0.0.0"); pass your own
        core:extensions entry to set the version.
    """
    # Sidecar path: foo.iq -> foo.sigmf-meta
    base, _ = os.path.splitext(data_path)
    meta_path = base + ".sigmf-meta"

    hw = "HackRF One"
    annotations_gains = {}
    if lna is not None:
        annotations_gains["hackrf:lna_gain_db"] = lna
    if vga is not None:
        annotations_gains["hackrf:vga_gain_db"] = vga
    if amp is not None:
        annotations_gains["hackrf:amp_enabled"] = bool(amp)

    meta: dict[str, Any] = {
        "global": {
            "core:datatype": datatype,
            "core:sample_rate": float(sample_rate),
            "core:hw": hw,
            "core:version": "1.0.0",
            "core:recorder": "hackrfpy",
            **annotations_gains,
        },
        "captures": [
            {
                "core:sample_start": 0,
                "core:frequency": float(freq),
                "core:datetime": (
                    start_time.astimezone(timezone.utc) if start_time
                    else datetime.now(timezone.utc)).isoformat(),
            }
        ],
        "annotations": [],
    }
    # SigMF requires any non-core namespace used in the file to be declared in
    # core:extensions, or strict validators reject it. Declare exactly the
    # namespaces in use, keeping any declaration the caller supplied.
    # optional=True: a reader can decode the IQ without understanding them.
    if extra:
        meta["global"].update(extra)
    declared = list(meta["global"].pop("core:extensions", []))
    names = {e.get("name") for e in declared}
    for key in meta["global"]:
        ns = key.partition(":")[0]
        if ":" in key and ns != "core" and ns not in names:
            names.add(ns)
            declared.append({"name": ns, "optional": True,
                             "version": _OWN_NAMESPACES.get(ns, "0.0.0")})
    if declared:
        meta["global"]["core:extensions"] = declared

    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)
    return meta_path


def read_sigmf_meta(path: str) -> dict[str, Any]:
    """Read a .sigmf-meta sidecar back into a dict.

    Accepts either the meta path itself or the data path (foo.iq is mapped
    to foo.sigmf-meta). The reader half of write_sigmf_meta so consuming
    code can recover frequency / sample rate / gains without re-parsing.
    """
    if not path.endswith(".sigmf-meta"):
        base, _ = os.path.splitext(path)
        path = base + ".sigmf-meta"
    with open(path) as f:
        return json.load(f)
