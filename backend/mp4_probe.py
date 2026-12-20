from __future__ import annotations

import struct
from dataclasses import dataclass, asdict
from typing import Iterator

import httpx

CODEC_LABELS = {
    "avc1": "H.264",
    "avc3": "H.264",
    "hvc1": "H.265 / HEVC",
    "hev1": "H.265 / HEVC",
    "av01": "AV1",
    "vp09": "VP9",
    "mp4a": "AAC",
    "ac-3": "AC-3",
    "ec-3": "E-AC-3",
    "opus": "Opus",
}


@dataclass
class Mp4ProbeInfo:
    total_bytes: int = 0
    width: int = 0
    height: int = 0
    duration_sec: float = 0.0
    fps: float = 0.0
    video_codec_raw: str = ""
    video_codec: str = ""
    audio_codec_raw: str = ""
    audio_codec: str = ""
    bitrate_kbps: int = 0
    has_audio: bool = False
    is_faststart: bool = False
    content_type: str = ""
    probed: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _iter_boxes(data: bytes, start: int = 0, end: int | None = None) -> Iterator[tuple[str, int, int, int]]:
    """Yield (box_type, box_start, payload_start, box_end)."""
    if end is None:
        end = len(data)
    pos = start
    while pos + 8 <= end:
        size, raw_type = struct.unpack(">I4s", data[pos : pos + 8])
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            break
        box_type = raw_type.decode("latin1", errors="ignore")
        yield box_type, pos, pos + hdr, pos + size
        pos += size


def _parse_moov_bytes(buf: bytes, start: int, end: int, info: Mp4ProbeInfo) -> None:
    for btype, _, pstart, bend in _iter_boxes(buf, start, end):
        if btype == "mvhd" and bend - pstart >= 20:
            ver = buf[pstart]
            if ver == 0 and bend - pstart >= 20:
                ts, dur = struct.unpack(">II", buf[pstart + 12 : pstart + 20])
            elif ver == 1 and bend - pstart >= 32:
                ts, dur = struct.unpack(">IQ", buf[pstart + 20 : pstart + 32])
            else:
                ts, dur = 0, 0
            if ts > 0 and dur > 0:
                info.duration_sec = round(dur / ts, 3)

        elif btype == "trak":
            width = 0
            height = 0
            mts = 0
            mdur = 0
            handler = ""
            codecs: list[str] = []
            sample_count = 0
            for ttype, _, tpstart, tbend in _iter_boxes(buf, pstart, bend):
                if ttype == "tkhd" and tbend - tpstart >= 84:
                    w_fixed, h_fixed = struct.unpack(">II", buf[tbend - 8 : tbend])
                    w = w_fixed >> 16
                    h = h_fixed >> 16
                    # Check rotation matrix for 90°/270° rotated phone videos
                    ver = buf[tpstart]
                    mat_offset = tpstart + (52 if ver == 1 else 40)
                    if mat_offset + 20 <= tbend:
                        a, b, _, c, d = struct.unpack(">iiiii", buf[mat_offset : mat_offset + 20])
                        if abs(a) < 100 and abs(d) < 100 and (abs(b) > 0 or abs(c) > 0):
                            w, h = h, w
                    width, height = w, h
                elif ttype == "mdia":
                    for mtype, _, mpstart, mbend in _iter_boxes(buf, tpstart, tbend):
                        if mtype == "mdhd":
                            ver = buf[mpstart]
                            if ver == 0 and mbend - mpstart >= 20:
                                mts, mdur = struct.unpack(">II", buf[mpstart + 12 : mpstart + 20])
                            elif ver == 1 and mbend - mpstart >= 32:
                                mts, mdur = struct.unpack(">IQ", buf[mpstart + 20 : mpstart + 32])
                        elif mtype == "hdlr" and mbend - mpstart >= 12:
                            handler = buf[mpstart + 8 : mpstart + 12].decode("latin1", errors="ignore")
                        elif mtype == "minf":
                            for itype, _, ipstart, ibend in _iter_boxes(buf, mpstart, mbend):
                                if itype == "stbl":
                                    for stype, _, spstart, sbend in _iter_boxes(buf, ipstart, ibend):
                                        if stype == "stsd" and sbend - spstart >= 8:
                                            for etype, _, _, _ in _iter_boxes(buf, spstart + 8, sbend):
                                                codecs.append(etype)
                                        elif stype == "stsz" and sbend - spstart >= 12:
                                            sample_count = struct.unpack(">I", buf[spstart + 8 : spstart + 12])[0]
            if handler == "vide" or (width > 0 and height > 0 and not handler):
                if width > 0 and height > 0:
                    info.width = width
                    info.height = height
                if codecs:
                    raw = codecs[0].strip()
                    info.video_codec_raw = raw
                    info.video_codec = CODEC_LABELS.get(raw, raw.upper())
                if sample_count > 0 and mts > 0 and mdur > 0:
                    fps = sample_count / (mdur / mts)
                    if 1 <= fps <= 240:
                        info.fps = round(fps, 2)
            elif handler == "soun" or (codecs and codecs[0].strip() in ("mp4a", "ac-3", "ec-3", "opus")):
                info.has_audio = True
                if codecs:
                    raw = codecs[0].strip()
                    info.audio_codec_raw = raw
                    info.audio_codec = CODEC_LABELS.get(raw, raw.upper())


def _parse_total_from_headers(headers: httpx.Headers) -> int:
    cr = headers.get("content-range", "")
    if "/" in cr:
        tail = cr.rsplit("/", 1)[-1].strip()
        if tail.isdigit():
            return int(tail)
    cl = headers.get("content-length", "").strip()
    if cl.isdigit():
        return int(cl)
    return 0


def probe_mp4_url(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    chunk_bytes: int = 163840,
) -> Mp4ProbeInfo:
    """Inspect remote MP4 metadata via lightweight Range requests (no ffprobe needed)."""
    info = Mp4ProbeInfo()
    try:
        req_headers = dict(headers)
        req_headers["Range"] = f"bytes=0-{chunk_bytes - 1}"
        with client.stream("GET", url, headers=req_headers, follow_redirects=True) as resp:
            if resp.status_code not in (200, 206):
                return info
            info.content_type = resp.headers.get("content-type", "")
            info.total_bytes = _parse_total_from_headers(resp.headers)
            head = resp.read()
    except httpx.HTTPError:
        return info

    # Walk top-level boxes in head (allow truncated moov check)
    moov_found = False
    pos = 0
    while pos + 8 <= len(head):
        size, raw_type = struct.unpack(">I4s", head[pos : pos + 8])
        hdr = 8
        if size == 1 and pos + 16 <= len(head):
            size = struct.unpack(">Q", head[pos + 8 : pos + 16])[0]
            hdr = 16
        btype = raw_type.decode("latin1", errors="ignore")
        if btype == "moov":
            moov_found = True
            info.is_faststart = True
            moov_end = pos + size
            if size > 0 and moov_end > len(head) and size <= 4 * 1024 * 1024:
                try:
                    req_headers = dict(headers)
                    req_headers["Range"] = f"bytes={pos}-{moov_end - 1}"
                    with client.stream("GET", url, headers=req_headers, follow_redirects=True) as resp2:
                        if resp2.status_code in (200, 206):
                            moov_full = resp2.read()
                            _parse_moov_bytes(moov_full, hdr, len(moov_full), info)
                            info.probed = True
                except httpx.HTTPError:
                    pass
            elif moov_end <= len(head):
                _parse_moov_bytes(head, pos + hdr, moov_end, info)
                info.probed = True
            break
        if size < hdr:
            break
        pos += size

    # If moov is at the tail (common for raw tos-cn-v-* master files!)
    if not moov_found and info.total_bytes > chunk_bytes:
        tail_len = min(262144, info.total_bytes)
        tail_start = max(0, info.total_bytes - tail_len)
        try:
            req_headers = dict(headers)
            req_headers["Range"] = f"bytes={tail_start}-{info.total_bytes - 1}"
            with client.stream("GET", url, headers=req_headers, follow_redirects=True) as resp3:
                if resp3.status_code in (200, 206):
                    tail = resp3.read()
            # Scan backwards for valid 'moov' box header
            search_from = len(tail)
            while True:
                idx = tail.rfind(b"moov", 4, search_from)
                if idx < 4:
                    break
                box_size = struct.unpack(">I", tail[idx - 4 : idx])[0]
                box_start = idx - 4
                if 16 <= box_size <= len(tail) - box_start:
                    _parse_moov_bytes(tail, idx + 4, box_start + box_size, info)
                    if info.width > 0 or info.duration_sec > 0 or info.video_codec:
                        info.probed = True
                        break
                elif 16 <= box_size <= 4 * 1024 * 1024 and box_start + box_size > len(tail):
                    # Tail chunk wasn't big enough; fetch exact moov range
                    abs_start = tail_start + box_start
                    abs_end = min(info.total_bytes - 1, abs_start + box_size - 1)
                    req_headers = dict(headers)
                    req_headers["Range"] = f"bytes={abs_start}-{abs_end}"
                    with client.stream("GET", url, headers=req_headers, follow_redirects=True) as resp4:
                        if resp4.status_code in (200, 206):
                            moov_full = resp4.read()
                            _parse_moov_bytes(moov_full, 8, len(moov_full), info)
                            if info.width > 0 or info.duration_sec > 0:
                                info.probed = True
                                break
                search_from = idx
        except httpx.HTTPError:
            pass

    if info.total_bytes > 0 and info.duration_sec > 0:
        info.bitrate_kbps = int((info.total_bytes * 8) / info.duration_sec / 1000)

    return info
