"""ELAN Annotation Format ``.eaf`` writer (and parser helper).

Produces a minimal but schema-valid EAF 3.0 document: a ``TIME_ORDER``
holding one ``TIME_SLOT`` per distinct segment boundary (millisecond
``TIME_VALUE``s), and one or more ``TIER`` elements of ``ALIGNABLE_ANNOTATION``s that
reference those slots and carry the segment text.

ELAN (https://archive.mpi.nl/tla/elan) opens this directly: File -> Open.

Stdlib only (``xml.etree.ElementTree``).
"""
from __future__ import annotations

import math
from pathlib import Path
from xml.etree import ElementTree as ET

from .base import coerce_seconds, normalize_text, replace_lone_surrogates, sanitize_for_xml, speaker_prefix, unwrapped_text


def _media_url(audio_path: str) -> str:
    """file:// URL of the media; a name that this system cannot encode keeps its other characters."""
    try:
        return Path(audio_path).resolve().as_uri()
    except (UnicodeError, ValueError, OSError):
        # POSIX cannot encode a lone surrogate in a path (Windows can).
        return Path(replace_lone_surrogates(audio_path)).absolute().as_uri()


TIER_ID = "default"
LINGUISTIC_TYPE_REF = "default-lt"


def _ms(seconds: object) -> int:
    """Coerce a segment timestamp to a non-negative millisecond int."""
    try:
        f = float(seconds)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0
    # math.isfinite covers both NaN and Inf; Inf used to reach
    # ``int(round(inf * 1000))`` and raise OverflowError, aborting the file.
    if not math.isfinite(f) or f < 0:
        return 0
    return int(round(f * 1000))


def write(segments: list[dict], audio_path: str = "") -> str:
    """Return the ``.eaf`` XML body for *segments*.

    Each segment becomes one ``TIME_SLOT`` pair (start/end) and one
    ``ALIGNABLE_ANNOTATION`` in the corresponding tier. Empty-text segments are
    skipped (mirroring the other writers' treatment of blank cues).
    """
    root = ET.Element("ANNOTATION_DOCUMENT", {
        "AUTHOR": "whisper-transcriber-suite",
        "DATE": "1970-01-01T00:00:00+00:00",
        "FORMAT": "3.0",
        "VERSION": "3.0",
        "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
        "xsi:noNamespaceSchemaLocation": "http://www.mpi.nl/tools/elan/EAFv3.0.xsd",
    })

    header = ET.SubElement(root, "HEADER", {
        "MEDIA_FILE": "",
        "TIME_UNITS": "milliseconds",
    })
    if audio_path:
        # as_uri() percent-encodes spaces, "#" and non-ASCII names and gives
        # file:///C:/... on Windows and file:///home/... on POSIX (string
        # concatenation produced file:////home/... with raw characters).
        ET.SubElement(header, "MEDIA_DESCRIPTOR", {
            "MEDIA_URL": _media_url(audio_path),
            "MIME_TYPE": "audio/x-wav",
        })

    time_order = ET.SubElement(root, "TIME_ORDER")
    tier = ET.SubElement(root, "TIER", {
        "TIER_ID": TIER_ID,
        "LINGUISTIC_TYPE_REF": LINGUISTIC_TYPE_REF,
    })

    tiers = {0: tier}
    slot_index = 0
    annotation_index = 0
    for seg in segments:
        if not isinstance(seg, dict):
            # A hand-edited transcript JSON can carry a null / bare string
            # among the segments; skip it like the other writers do instead
            # of aborting the whole .eaf on seg.get().
            continue
        text = sanitize_for_xml(speaker_prefix(seg) + normalize_text(unwrapped_text(seg)))
        if not text:
            continue
        start_s = coerce_seconds(seg.get("start"))
        start_ms = _ms(start_s)
        end_ms = _ms(coerce_seconds(seg.get("end"), start_s))
        if end_ms < start_ms:
            end_ms = start_ms

        slot_index += 1
        ts1 = f"ts{slot_index}"
        ET.SubElement(time_order, "TIME_SLOT", {
            "TIME_SLOT_ID": ts1, "TIME_VALUE": str(start_ms),
        })
        slot_index += 1
        ts2 = f"ts{slot_index}"
        ET.SubElement(time_order, "TIME_SLOT", {
            "TIME_SLOT_ID": ts2, "TIME_VALUE": str(end_ms),
        })

        annotation_index += 1
        # Simultaneous microphones cannot share one alignable tier.
        channel = 1 if seg.get("_channel") == 1 else 0
        if channel not in tiers:
            tiers[channel] = ET.SubElement(root, "TIER", {
                "TIER_ID": "channel-2", "LINGUISTIC_TYPE_REF": LINGUISTIC_TYPE_REF,
            })
        annotation = ET.SubElement(tiers[channel], "ANNOTATION")
        aligned = ET.SubElement(annotation, "ALIGNABLE_ANNOTATION", {
            "ANNOTATION_ID": f"a{annotation_index}",
            "TIME_SLOT_REF1": ts1,
            "TIME_SLOT_REF2": ts2,
        })
        value = ET.SubElement(aligned, "ANNOTATION_VALUE")
        value.text = text

    if len(tiers) > 1:
        time_order[:] = sorted(time_order, key=lambda slot: int(slot.attrib["TIME_VALUE"]))

    # Minimal type / language / constraint scaffolding so ELAN's schema
    # validation and "Linguistic Type" panel are happy on open.
    ET.SubElement(root, "LINGUISTIC_TYPE", {
        "LINGUISTIC_TYPE_ID": LINGUISTIC_TYPE_REF,
        "TIME_ALIGNABLE": "true",
        "GRAPHIC_REFERENCES": "false",
    })
    ET.SubElement(root, "CONSTRAINT", {
        "STEREOTYPE": "Time_Subdivision",
        "DESCRIPTION": "Time subdivision of parent annotation's time interval, no time gaps allowed within this interval",
    })

    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return xml_bytes.decode("utf-8") + "\n"
