"""Bounded, request-local MP4 decoder for Responses client video reads."""
from __future__ import annotations

import base64
from fractions import Fraction
import io
import math
import struct
import sys
import time
import wave

from .native_video import MAX_VIDEO_BYTES, MAX_VIDEO_DURATION_MS, MAX_VIDEO_PIXELS

try:
    import av
    from PIL import Image
except (ImportError, OSError):
    av = Image = None


_MAX_SECONDS = MAX_VIDEO_DURATION_MS // 1000
_MAX_VIDEO_FRAMES = _MAX_SECONDS * 120
_MAX_AUDIO_FRAMES = _MAX_SECONDS * 192
_MAX_READ_FRAMES = 64
_MAX_READ_PIXELS = 48 * 1024 * 1024
_MAX_URL_BYTES = 16 * 1024 * 1024
_AUDIO_RATE = 16000
# H.264 decoders may align a 1080p frame to 1088 lines internally.
_CODEC_OPTIONS = {"max_pixels": "2097152", "threads": "1", "err_detect": "explode"}
_LOCAL_DREF = struct.pack(">III4sI", 0, 1, 12, b"url ", 1)


class VideoReadError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def available() -> bool:
    return av is not None and Image is not None


def _check(ok, code="invalid_input_video"):
    if not ok:
        raise VideoReadError(code)


def _boxes(buf):
    """Walk one bounded level of ISO BMFF boxes, never searching inside media."""
    pos = count = 0
    while pos < len(buf):
        _check(count < 256 and len(buf) - pos >= 8)
        size, kind = struct.unpack_from(">I4s", buf, pos)
        header = 8
        if size == 1:
            size, = struct.unpack_from(">Q", buf, pos + 8)
            header = 16
        if size == 0:
            size = len(buf) - pos
        _check(header <= size <= len(buf) - pos)
        yield kind, buf[pos + header:pos + size]
        pos += size
        count += 1


def _only(buf, kind):
    matches = [body for name, body in _boxes(buf) if kind == name]
    _check(len(matches) == 1)
    return matches[0]


def _check_size(width, height):
    _check(0 < width <= 4096 and 0 < height <= 4096 and width * height <= MAX_VIDEO_PIXELS)


def _validate_mp4(data):
    boxes = list(_boxes(memoryview(data)))
    _check(boxes and boxes[0][0] == b"ftyp" and boxes[0][1][:4] in (
        b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42",
        b"avc1", b"M4V ", b"MSNV"))
    _check(all(kind in (b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid")
               for kind, _ in boxes))
    _check(any(name == b"mdat" and body for name, body in boxes))
    moov = _only(memoryview(data), b"moov")
    tracks = [body for name, body in _boxes(moov) if name == b"trak"]
    _check(1 <= len(tracks) <= 2)
    for track in tracks:
        table = _only(_only(track, b"mdia"), b"minf")
        # One self-contained URL entry and one sample description, bound to it.
        dref = _only(_only(table, b"dinf"), b"dref")
        _check(dref == _LOCAL_DREF)
        samples = _only(table, b"stbl")
        stsd = _only(samples, b"stsd")
        desc = list(_boxes(stsd[8:]))
        _check(stsd[:8] == b"\0\0\0\0\0\0\0\1" and len(desc) == 1 and desc[0][1][6:8] == b"\0\1")
        codec = desc[0][0]
        _check(codec in (b"avc1", b"avc3", b"hvc1", b"hev1", b"mp4v", b"mp4a"))
        if codec != b"mp4a":
            _check_size(*struct.unpack_from(">HH", desc[0][1], 24))
        count, = struct.unpack_from(">I", _only(samples, b"stsz"), 8)
        _check(0 < count <= (_MAX_AUDIO_FRAMES if codec == b"mp4a" else _MAX_VIDEO_FRAMES))


def _reject_open(*args):
    raise VideoReadError("invalid_input_video")


def _open(data):
    # BytesIO is the only source. Disable MOV external references and all protocol I/O.
    return av.open(io.BytesIO(data), mode="r", format="mov", io_open=_reject_open,
                   options={"protocol_whitelist": "none", "enable_drefs": "0", "use_absolute_path": "0",
                            "max_streams": "2", **_CODEC_OPTIONS}, timeout=5.0)


def _decode(container, stream, limit, deadline):
    stream.codec_context.options = _CODEC_OPTIONS.copy()
    for index, frame in enumerate(container.decode(stream)):
        _check(index < limit and time.monotonic() <= deadline, "video_decode_limit")
        _check(frame.pts is not None and not frame.is_corrupt, "video_decode_failed")
        yield frame


def _number(value):
    _check(type(value) in (float, int) and 0 <= value <= 1e9, "invalid_video_read")
    return Fraction(str(value))


def _dimensions(obj, *keys):
    _check(isinstance(obj, dict) and all(type(obj.get(key)) is int for key in keys),
           "invalid_video_read")
    return tuple(obj[key] for key in keys)


def _url(mime, blob, remaining):
    prefix = f"data:{mime};base64,"
    _check(len(prefix) + 4 * ((len(blob) + 2) // 3) <= remaining, "video_read_too_large")
    return prefix + base64.b64encode(blob).decode("ascii")


class VideoReader:
    def __init__(self, data: bytes):
        _check(available(), "video_decoder_unavailable")
        _check(type(data) is bytes and data)
        _check(len(data) <= MAX_VIDEO_BYTES, "input_video_too_large")
        self._data = data
        try:
            _validate_mp4(data)
            with av.logging.Capture(), _open(data) as container:
                _check(len(container.streams.video) == 1 and len(container.streams.audio) <= 1)
                _check(len(container.streams) == 1 + len(container.streams.audio))
                _check(0 < container.duration <= _MAX_SECONDS * av.time_base)
                video = container.streams.video[0]
                _check(video.name in ("h264", "hevc", "mpeg4") and 0 < video.frames <= _MAX_VIDEO_FRAMES)
                _check_size(video.width, video.height)
                self._source_size = video.width, video.height
                self._duration = video.duration * video.time_base
                _check(0 < self._duration <= _MAX_SECONDS)
                self._fps = video.average_rate or video.frames / self._duration
                _check(0 < self._fps <= 120)
                self._has_audio = bool(container.streams.audio)
                if self._has_audio:
                    audio = container.streams.audio[0]
                    _check(audio.name == "aac" and 0 < audio.frames <= _MAX_AUDIO_FRAMES
                           and 0 < audio.channels <= 2 and 8000 <= audio.sample_rate <= 96000
                           and 0 < audio.duration * audio.time_base <= _MAX_SECONDS)
                first = next(_decode(container, video, 1, time.monotonic() + 5))
                _check((first.width, first.height) == self._source_size and first.rotation % 90 == 0)
                self._origin = first.pts * first.time_base
                self._rotation = first.rotation
                self._width, self._height = (self._source_size[::-1] if self._rotation % 180
                                             else self._source_size)
        except VideoReadError:
            raise
        except Exception:
            raise VideoReadError("invalid_input_video") from None

    def metadata(self) -> dict:
        return {"duration_seconds": float(self._duration), "source_fps": float(self._fps),
                "width": self._width, "height": self._height, "has_audio": self._has_audio}

    def read(self, call: dict) -> dict:
        _check(isinstance(call, dict), "invalid_video_read")
        modes = call.get("modalities")
        _check(isinstance(modes, list) and 1 <= len(modes) <= 2
               and all(mode in ("frames", "audio") for mode in modes)
               and len(set(modes)) == len(modes), "invalid_video_read")
        start = _number(call.get("start_seconds"))
        end = min(_number(call.get("end_seconds")), self._duration)
        _check(start < end, "invalid_video_read")
        output = {}
        remaining = _MAX_URL_BYTES
        deadline = time.monotonic() + 15
        try:
            with av.logging.Capture():
                if "frames" in modes:
                    frames = self._frames(call.get("frames"), start, end, deadline)
                    output["frames"] = frames
                    remaining -= sum(len(f["image_url"]) for f in frames)
                if "audio" in modes and self._has_audio:
                    output["audio"] = self._audio(start, end, remaining, deadline)
                _check(output, "video_no_audio")
                return output
        except VideoReadError:
            raise
        except Exception:
            raise VideoReadError("video_decode_failed") from None

    def _frames(self, spec, start, end, deadline):
        _check(isinstance(spec, dict), "invalid_video_read")
        rate = _number(spec.get("fps"))
        _check(0 < rate <= 120, "invalid_video_read")
        count = math.ceil((end - start) * rate)
        _check(count <= _MAX_READ_FRAMES, "video_read_too_large")
        x, y, w, h = 0, 0, self._width, self._height
        if spec.get("crop") is not None:
            x, y, w, h = _dimensions(spec["crop"], "x", "y", "width", "height")
            _check(0 <= x < x + w <= self._width and 0 <= y < y + h <= self._height, "invalid_video_read")
        size = (w, h) if spec.get("size") is None else _dimensions(spec["size"], "width", "height")
        _check(all(0 < v <= 4096 for v in size) and math.prod(size) <= MAX_VIDEO_PIXELS
               and count * math.prod(size) <= _MAX_READ_PIXELS, "video_read_too_large")
        results = []
        remaining = _MAX_URL_BYTES
        with _open(self._data) as container:
            video = container.streams.video[0]
            if start:
                container.seek(math.floor((self._origin + start) / video.time_base), stream=video)
            decoded = _decode(container, video, _MAX_VIDEO_FRAMES, deadline)
            previous = None
            following = next(decoded, None)
            for i in range(count):
                target = start + i / rate
                while following is not None and following.pts * following.time_base <= self._origin + target:
                    previous, following = following, next(decoded, None)
                _check(previous is not None and (previous.width, previous.height) == self._source_size
                       and previous.rotation == self._rotation, "video_decode_failed")
                image = previous.to_image()
                if self._rotation:
                    image = image.rotate(self._rotation, expand=True)
                if (w, h) != image.size:
                    image = image.crop((x, y, x + w, y + h))
                if image.size != size:
                    image = image.resize(size, Image.Resampling.BILINEAR)
                encoded = io.BytesIO()
                image.save(encoded, format="JPEG", quality=87)
                url = _url("image/jpeg", encoded.getvalue(), remaining)
                remaining -= len(url)
                results.append({"timestamp_seconds": float(target), "image_url": url})
        return results

    def _audio(self, start, end, remaining, deadline):
        samples = math.floor((end - start) * _AUDIO_RATE)
        _check(samples >= _AUDIO_RATE // 80, "video_audio_too_short")
        pcm = bytearray(2 * samples)
        offset = round((self._origin + start) * _AUDIO_RATE)
        copied = 0
        resampler = av.AudioResampler(format="s16", layout="mono", rate=_AUDIO_RATE)

        def copy_chunk(chunk):
            nonlocal copied
            pos = round(chunk.pts * chunk.time_base * _AUDIO_RATE) - offset
            lo, hi = max(0, pos), min(samples, pos + chunk.samples)
            if hi > lo:
                raw = bytes(chunk.planes[0])[2 * (lo - pos):2 * (hi - pos)]
                if sys.byteorder == "big":
                    raw = bytes(b for a in zip(raw[1::2], raw[::2]) for b in a)
                pcm[2 * lo:2 * hi] = raw
                copied += hi - lo

        with _open(self._data) as container:
            audio = container.streams.audio[0]
            for frame in _decode(container, audio, _MAX_AUDIO_FRAMES, deadline):
                if frame.pts * frame.time_base >= self._origin + end:
                    break
                for chunk in resampler.resample(frame):
                    copy_chunk(chunk)
            for chunk in resampler.resample(None):
                copy_chunk(chunk)
        _check(copied > 0, "video_no_audio")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, _AUDIO_RATE, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        return {"start_seconds": float(start), "audio_url": _url("audio/wav", buf.getvalue(), remaining)}
