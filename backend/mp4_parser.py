"""Pure-Python MP4 box and Tesla H.264 SEI telemetry parser."""

from __future__ import annotations

import math
import os
import struct
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

SEI_MAGIC = b"BBBi"
CONTAINER_BOXES = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"udta", b"meta", b"ilst"}
MAX_MOOV_BYTES = 64 * 1024 * 1024
_HEADER_CACHE_MAX = 2000
_HEADER_CACHE: OrderedDict[str, tuple[int, int, "ClipHeader"]] = OrderedDict()
_HEADER_CACHE_LOCK = threading.Lock()  # API endpoints run in a thread pool


@dataclass(slots=True)
class ClipHeader:
    """Lightweight MP4 header metadata parsed from the moov atom."""

    duration: float
    width: int
    height: int
    fps: float
    frame_count: int
    street: str
    city: str


def _iter_boxes(buf: bytes, start: int = 0, end: int | None = None):
    """Yield (box_type, header_len, payload_start, box_end) for MP4 boxes."""
    limit = len(buf) if end is None else end
    pos = start
    while pos + 8 <= limit:
        size, btype = struct.unpack(">I4s", buf[pos : pos + 8])
        hdr_len = 8
        if size == 1:
            if pos + 16 > limit:
                break
            size = struct.unpack(">Q", buf[pos + 8 : pos + 16])[0]
            hdr_len = 16
        elif size == 0:
            size = limit - pos
        if size < hdr_len or pos + size > limit:
            break
        yield btype, hdr_len, pos + hdr_len, pos + size
        pos += size


def _read_moov_bytes(path: str) -> bytes | None:
    """Locate and read the top-level moov atom from an MP4 file."""
    try:
        file_size = os.path.getsize(path)
        pos = 0
        with open(path, "rb") as f:
            while pos + 8 <= file_size:
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                size, btype = struct.unpack(">I4s", hdr[:8])
                if size == 1:
                    if len(hdr) < 16:
                        break
                    size = struct.unpack(">Q", hdr[8:16])[0]
                elif size == 0:
                    size = file_size - pos
                if size < 8 or pos + size > file_size:
                    break
                if btype == b"moov":
                    if size > MAX_MOOV_BYTES:
                        return None
                    f.seek(pos)
                    return f.read(size)
                pos += size
    except (OSError, struct.error, ValueError):
        return None
    return None


def _find_box_payload(buf: bytes, path_types: list[bytes], start: int = 0, end: int | None = None) -> bytes | None:
    """Traverse a sequence of nested MP4 box types and return the final payload."""
    cur_start = start
    cur_end = len(buf) if end is None else end
    for idx, target in enumerate(path_types):
        found = None
        for btype, _hlen, pstart, bend in _iter_boxes(buf, cur_start, cur_end):
            if btype == target:
                found = (pstart, bend)
                break
        if found is None:
            return None
        pstart, bend = found
        if idx == len(path_types) - 1:
            return buf[pstart:bend]
        # FullBox 'meta' starts with 4-byte version/flags before child boxes
        cur_start = pstart + 4 if target == b"meta" else pstart
        cur_end = bend
    return None


def _parse_ilst_strings(moov: bytes) -> tuple[str, str]:
    """Extract street (©cmt) and city (©nam) from trak/moov udta metadata."""
    street = ""
    city = ""
    candidates = [
        _find_box_payload(moov, [b"moov", b"trak", b"udta", b"meta", b"ilst"]),
        _find_box_payload(moov, [b"moov", b"udta", b"meta", b"ilst"]),
    ]
    for ilst in candidates:
        if not ilst:
            continue
        for btype, _hlen, pstart, bend in _iter_boxes(ilst):
            data_payload = _find_box_payload(ilst, [b"data"], pstart, bend)
            if not data_payload or len(data_payload) <= 8:
                continue
            text = data_payload[8:].decode("utf-8", errors="ignore").strip("\x00 \t\r\n")
            if btype == b"\xa9cmt" and text and not street:
                street = text
            elif btype == b"\xa9nam" and text and not city:
                city = text
    return street, city


def _parse_timescale_duration(payload: bytes) -> tuple[int, int]:
    """Parse timescale and duration from mvhd or mdhd payload."""
    if not payload:
        return 1, 0
    version = payload[0]
    if version == 0 and len(payload) >= 20:
        timescale, duration = struct.unpack(">II", payload[12:20])
        return max(1, timescale), duration
    if version == 1 and len(payload) >= 32:
        timescale, duration = struct.unpack(">IQ", payload[20:32])
        return max(1, timescale), duration
    return 1, 0


def parse_clip_header(path: str) -> ClipHeader:
    """Parse lightweight MP4 metadata (duration, resolution, fps, location) with LRU cache."""
    default_hdr = ClipHeader(0.0, 1280, 960, 36.0, 0, "", "")
    try:
        st = os.stat(path)
        with _HEADER_CACHE_LOCK:
            cached = _HEADER_CACHE.get(path)
            if cached and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
                _HEADER_CACHE.move_to_end(path)
                return cached[2]

        moov = _read_moov_bytes(path)
        if not moov:
            return default_hdr

        mvhd = _find_box_payload(moov, [b"moov", b"mvhd"])
        m_scale, m_dur = _parse_timescale_duration(mvhd or b"")
        duration = m_dur / m_scale if m_dur else 0.0

        mdhd = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"mdhd"])
        if mdhd:
            t_scale, t_dur = _parse_timescale_duration(mdhd)
            if t_dur > 0:
                duration = t_dur / t_scale

        width, height = 1280, 960
        tkhd = _find_box_payload(moov, [b"moov", b"trak", b"tkhd"])
        if tkhd and len(tkhd) >= 8:
            w_fp, h_fp = struct.unpack(">II", tkhd[-8:])
            if w_fp >> 16 > 0 and h_fp >> 16 > 0:
                width, height = w_fp >> 16, h_fp >> 16

        frame_count = 0
        stsz = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsz"])
        if stsz and len(stsz) >= 12:
            _, _, frame_count = struct.unpack(">III", stsz[:12])

        fps = round(frame_count / duration, 3) if duration > 0 and frame_count > 0 else 36.0
        street, city = _parse_ilst_strings(moov)
        hdr = ClipHeader(
            duration=round(duration, 4),
            width=width,
            height=height,
            fps=fps,
            frame_count=frame_count,
            street=street,
            city=city,
        )
        with _HEADER_CACHE_LOCK:
            _HEADER_CACHE[path] = (st.st_size, st.st_mtime_ns, hdr)
            _HEADER_CACHE.move_to_end(path)
            while len(_HEADER_CACHE) > _HEADER_CACHE_MAX:
                _HEADER_CACHE.popitem(last=False)
        return hdr
    except (OSError, struct.error, ValueError):
        return default_hdr


def _compute_sample_offsets_and_times(moov: bytes) -> tuple[list[tuple[int, int]], list[float], float]:
    """Return [(file_offset, byte_size), ...], [pts_seconds, ...], total_duration."""
    mdhd = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"mdhd"])
    timescale, total_dur_ticks = _parse_timescale_duration(mdhd or b"")
    stbl_base = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"minf", b"stbl"])
    if not stbl_base:
        return [], [], 0.0

    stsz = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsz"])
    stsc = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsc"])
    stts = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stts"])
    stco = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stco"])
    co64 = _find_box_payload(moov, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"co64"])

    if not stsz or len(stsz) < 12:
        return [], [], 0.0

    _, fixed_size, count = struct.unpack(">III", stsz[:12])
    if fixed_size > 0:
        sizes = [fixed_size] * count
    else:
        avail_count = min(count, max(0, (len(stsz) - 12) // 4))
        sizes = list(struct.unpack(f">{avail_count}I", stsz[12 : 12 + avail_count * 4]))
        count = len(sizes)

    chunk_offsets: list[int] = []
    if stco and len(stco) >= 8:
        c_count = min(struct.unpack(">I", stco[4:8])[0], max(0, (len(stco) - 8) // 4))
        chunk_offsets = list(struct.unpack(f">{c_count}I", stco[8 : 8 + c_count * 4]))
    elif co64 and len(co64) >= 8:
        c_count = min(struct.unpack(">I", co64[4:8])[0], max(0, (len(co64) - 8) // 8))
        chunk_offsets = list(struct.unpack(f">{c_count}Q", co64[8 : 8 + c_count * 8]))

    # Map samples to file offsets via stsc
    stsc_entries: list[tuple[int, int]] = []
    if stsc and len(stsc) >= 8:
        e_count = min(struct.unpack(">I", stsc[4:8])[0], max(0, (len(stsc) - 8) // 12))
        for idx in range(e_count):
            base = 8 + idx * 12
            if base + 12 > len(stsc):
                break
            first_chunk, samples_per_chunk, _ = struct.unpack(">III", stsc[base : base + 12])
            stsc_entries.append((first_chunk, samples_per_chunk))

    sample_spans: list[tuple[int, int]] = []
    if chunk_offsets and stsc_entries:
        s_idx = 0
        num_chunks = len(chunk_offsets)
        for c_idx in range(num_chunks):
            chunk_num = c_idx + 1
            spc = stsc_entries[0][1]
            for fc, spc_val in stsc_entries:
                if chunk_num >= fc:
                    spc = spc_val
                else:
                    break
            cur_off = chunk_offsets[c_idx]
            for _ in range(spc):
                if s_idx >= count:
                    break
                sz = sizes[s_idx]
                sample_spans.append((cur_off, sz))
                cur_off += sz
                s_idx += 1
            if s_idx >= count:
                break
    elif chunk_offsets:
        cur_off = chunk_offsets[0]
        for sz in sizes:
            sample_spans.append((cur_off, sz))
            cur_off += sz

    # Build presentation timestamps from stts
    pts: list[float] = []
    cur_ticks = 0
    if stts and len(stts) >= 8:
        t_count = min(struct.unpack(">I", stts[4:8])[0], max(0, (len(stts) - 8) // 8))
        for idx in range(t_count):
            base = 8 + idx * 8
            if base + 8 > len(stts):
                break
            sc_run, delta = struct.unpack(">II", stts[base : base + 8])
            for _ in range(sc_run):
                if len(pts) >= count:
                    break
                pts.append(cur_ticks / timescale)
                cur_ticks += delta

    total_dur = total_dur_ticks / timescale if total_dur_ticks > 0 else (cur_ticks / timescale)
    while len(pts) < len(sample_spans):
        pts.append((len(pts) / max(1, len(sample_spans))) * total_dur)

    return sample_spans, pts, total_dur


def _remove_emulation_prevention_bytes(data: bytes) -> bytes:
    """Strip H.264 0x000003 emulation prevention bytes from NAL payload."""
    if b"\x00\x00\x03" not in data:
        return data
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        if i + 2 < n and data[i] == 0 and data[i + 1] == 0 and data[i + 2] == 3:
            out.append(0)
            out.append(0)
            i += 3
        else:
            out.append(data[i])
            i += 1
    return bytes(out)


def _decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Decode an unsigned protobuf varint starting at pos."""
    val = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    return val, pos


def _decode_tesla_sei_protobuf(payload: bytes) -> dict[str, Any] | None:
    """Decode Tesla SEI protobuf fields (fields 1..16) into a telemetry dict."""
    if not payload:
        return None
    # Strip rbsp_trailing_bits byte (typically 0x80)
    if payload[-1] == 0x80:
        payload = payload[:-1]

    pos = 0
    n = len(payload)
    gear = 0
    seq_no = 0
    speed_mps = 0.0
    throttle = 0.0
    steering_deg = 0.0
    blinker_left = False
    blinker_right = False
    brake = False
    autopilot = 0
    lat = 0.0
    lon = 0.0
    heading = 0.0
    acc_x = 0.0
    acc_y = 0.0
    acc_z = 0.0

    while pos < n:
        tag, pos = _decode_varint(payload, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07

        if wire_type == 0:
            val, pos = _decode_varint(payload, pos)
            if field_num == 2:
                gear = val
            elif field_num == 3:
                seq_no = val
            elif field_num == 7:
                blinker_left = bool(val)
            elif field_num == 8:
                blinker_right = bool(val)
            elif field_num == 9:
                brake = bool(val)
            elif field_num == 10:
                autopilot = val
        elif wire_type == 5:
            if pos + 4 > n:
                break
            fval = struct.unpack_from("<f", payload, pos)[0]
            pos += 4
            if not math.isfinite(fval):
                fval = 0.0
            if field_num == 4:
                speed_mps = fval
            elif field_num == 5:
                throttle = fval
            elif field_num == 6:
                steering_deg = fval
        elif wire_type == 1:
            if pos + 8 > n:
                break
            dval = struct.unpack_from("<d", payload, pos)[0]
            pos += 8
            if not math.isfinite(dval):
                dval = 0.0
            if field_num == 11:
                lat = dval
            elif field_num == 12:
                lon = dval
            elif field_num == 13:
                heading = dval
            elif field_num == 14:
                acc_x = dval
            elif field_num == 15:
                acc_y = dval
            elif field_num == 16:
                acc_z = dval
        elif wire_type == 2:
            length, pos = _decode_varint(payload, pos)
            pos += length
        else:
            break

    return {
        "gear": gear,
        "seq": seq_no,
        "speed_mps": round(max(0.0, speed_mps), 3),
        "throttle": round(max(0.0, min(100.0, throttle)), 1),
        "steering": round(steering_deg, 1),
        "bl": 1 if blinker_left else 0,
        "br": 1 if blinker_right else 0,
        "brake": 1 if brake else 0,
        "ap": autopilot,
        "lat": round(lat, 6) if lat else 0.0,
        "lon": round(lon, 6) if lon else 0.0,
        "hdg": round(heading, 1),
        "ax": round(acc_x, 3),
        "ay": round(acc_y, 3),
        "az": round(acc_z, 3),
    }


def extract_clip_sei(path: str) -> dict[str, Any]:
    """Extract frame-level SEI telemetry and sequence bounds from a single MP4 clip."""
    try:
        moov = _read_moov_bytes(path)
        if not moov:
            return {"duration": 0.0, "seq_start": None, "seq_end": None, "frames": []}

        spans, pts, total_dur = _compute_sample_offsets_and_times(moov)
        if not spans:
            return {"duration": total_dur, "seq_start": None, "seq_end": None, "frames": []}

        frames: list[dict[str, Any]] = []
        seq_start: int | None = None
        seq_end: int | None = None

        with open(path, "rb") as f:
            for idx, (offset, size) in enumerate(spans):
                if size < 10:
                    continue
                f.seek(offset)
                # Only the first ~512 bytes of a sample contain SEI NALs (before IDR/slice data)
                head = f.read(min(size, 512))
                pos = 0
                hlen = len(head)
                while pos + 5 <= hlen:
                    nal_len = struct.unpack_from(">I", head, pos)[0]
                    if nal_len <= 0:
                        break
                    nal_hdr = head[pos + 4]
                    nal_type = nal_hdr & 0x1F
                    if nal_type == 6 and pos + 4 + nal_len <= hlen:
                        raw = _remove_emulation_prevention_bytes(head[pos + 4 : pos + 4 + nal_len])
                        magic_idx = raw.find(SEI_MAGIC)
                        if magic_idx != -1:
                            decoded = _decode_tesla_sei_protobuf(raw[magic_idx + len(SEI_MAGIC) :])
                            if decoded is not None:
                                seq_val = decoded["seq"]
                                if seq_val > 0:
                                    if seq_start is None:
                                        seq_start = seq_val
                                    seq_end = seq_val
                                decoded["t"] = round(pts[idx], 3)
                                frames.append(decoded)
                                break
                    if pos + 4 + nal_len >= hlen:
                        break
                    pos += 4 + nal_len

        return {
            "duration": round(total_dur, 4),
            "seq_start": seq_start,
            "seq_end": seq_end,
            "frames": frames,
        }
    except (OSError, struct.error, ValueError):
        return {"duration": 0.0, "seq_start": None, "seq_end": None, "frames": []}


def extract_clip_seq_bounds(path: str) -> tuple[int | None, int | None]:
    """Quickly read just the first and last SEI sequence number of a clip."""
    try:
        moov = _read_moov_bytes(path)
        if not moov:
            return None, None
        spans, _, _ = _compute_sample_offsets_and_times(moov)
        if not spans:
            return None, None

        def _read_seq_at(f, span_idx: int) -> int | None:
            offset, size = spans[span_idx]
            f.seek(offset)
            head = f.read(min(size, 512))
            pos = 0
            while pos + 5 <= len(head):
                nal_len = struct.unpack_from(">I", head, pos)[0]
                if nal_len <= 0:
                    break
                if (head[pos + 4] & 0x1F) == 6 and pos + 4 + nal_len <= len(head):
                    raw = _remove_emulation_prevention_bytes(head[pos + 4 : pos + 4 + nal_len])
                    magic_idx = raw.find(SEI_MAGIC)
                    if magic_idx != -1:
                        decoded = _decode_tesla_sei_protobuf(raw[magic_idx + len(SEI_MAGIC) :])
                        if decoded and decoded["seq"] > 0:
                            return decoded["seq"]
                if pos + 4 + nal_len >= len(head):
                    break
                pos += 4 + nal_len
            return None

        with open(path, "rb") as f:
            s_first = None
            for idx in range(min(5, len(spans))):
                s_first = _read_seq_at(f, idx)
                if s_first is not None:
                    break
            s_last = None
            for idx in range(len(spans) - 1, max(-1, len(spans) - 6), -1):
                s_last = _read_seq_at(f, idx)
                if s_last is not None:
                    break
        return s_first, s_last
    except (OSError, struct.error, ValueError):
        return None, None
