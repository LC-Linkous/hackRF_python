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

import numpy as np

from .exceptions import HackRFValueError


_OWN_NAMESPACES = {"hackrf": "1.0.0", "hackrfpy": "1.0.0"}


def file_sha256(path: str) -> str:
    # streamed, so a multi-GB capture is not read into memory
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _plain(value: Any) -> Any:
    # json.dumps: numpy numbers and arrays, as computed metadata often is
    if isinstance(value, (np.generic, np.ndarray)):
        return value.tolist()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def _sidecar_path(data_path: str) -> str:
    # foo.iq -> foo.sigmf-meta. "fm_98.1MHz" has no extension: a real one starts
    # with a letter, and dropping ".1MHz" gives every fm_98.* the same sidecar.
    # A .wav keeps its extension here: the .iq it was made from has another one.
    base, ext = os.path.splitext(data_path)
    return (base if ext[1:2].isalpha() and ext.lower() != ".wav" else data_path) + ".sigmf-meta"


def write_sigmf_meta(data_path: str, freq: float, sample_rate: float, *,
                     lna: int | None = None, vga: int | None = None,
                     amp: bool | None = None, datatype: str = "ci8",
                     extra: dict[str, Any] | None = None,
                     start_time: datetime | None = None,
                     header_bytes: int = 0) -> str:
    """Write a SigMF .sigmf-meta sidecar for an IQ file.

    Records datatype (ci8 by default), sample rate, center frequency,
    gains under the declared hackrf extension, and a capture timestamp.

    start_time: when the capture started (timezone-aware). Without it the
        timestamp is the moment this function runs, which for a sidecar written
        after a capture is its END.
    header_bytes: length of what comes before the samples in the data file, for
        one that is not just samples, such as a .wav.
    extra: more keys for the global object. Namespaces it uses are declared in
        core:extensions automatically (version "0.0.0"); pass your own
        core:extensions entry to set the version.
    """
    meta_path = _sidecar_path(data_path)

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
                    else datetime.now(timezone.utc)
                    # the SigMF spec wants Z, not an offset
                    ).isoformat().replace("+00:00", "Z"),
            }
        ],
        "annotations": [],
    }
    if header_bytes:
        meta["captures"][0]["core:header_bytes"] = int(header_bytes)
    # Readers look for foo.sigmf-data; any other name has to be given here.
    if not data_path.endswith(".sigmf-data"):
        meta["global"]["core:dataset"] = os.path.basename(data_path)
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

    # before opening the file, so that a bad value can't leave half a sidecar
    try:
        text = json.dumps(meta, indent=2, allow_nan=False, default=_plain)
    except (TypeError, ValueError) as e:
        raise HackRFValueError(f"can't write SigMF metadata as JSON: {e}")
    with open(meta_path, "w") as f:
        f.write(text)
    return meta_path


def read_sigmf_meta(path: str) -> dict[str, Any]:
    """Read a .sigmf-meta sidecar back into a dict.

    Accepts either the meta path itself or the data path (foo.iq is mapped
    to foo.sigmf-meta). The reader half of write_sigmf_meta so consuming
    code can recover frequency / sample rate / gains without re-parsing.
    """
    if not path.endswith(".sigmf-meta"):
        found = _sidecar_path(path)
        old = os.path.splitext(path)[0] + ".sigmf-meta"   # as before 1.4
        path = old if not os.path.exists(found) and os.path.exists(old) else found
    with open(path, encoding="utf-8") as f:
        return json.load(f)
