"""In-memory synthetic media and offline checks for client video reads."""
import base64
import io
import math
import struct
import unittest
from unittest.mock import patch
import wave
from fractions import Fraction

from stillerbrain_gateway import video_reader as reader
from stillerbrain_gateway.video_reader import VideoReader, VideoReadError, available

if available():
    import av
    from PIL import Image


def make_clip(sound=True, rotation=0, rate=8, seconds=2, width=192, height=128, audio_rate=16000):
    buf = io.BytesIO()
    with av.open(buf, "w", format="mp4") as out:
        video = out.add_stream("libx264", rate=rate)
        video.width = width
        video.height = height
        video.pix_fmt = "yuv420p"
        video.options = {"preset": "ultrafast", "crf": "17"}
        if rotation:
            video.set_display_rotation(rotation)
        if sound:
            audio = out.add_stream("aac", rate=audio_rate)
            audio.layout = "mono"
        for i in range(rate * seconds):
            color = ("red", "lime", "blue", "yellow")[i * 2 // rate % 4]
            image = Image.new("RGB", (width, height), color)
            image.paste("white", (0, 0, 32, 128))
            frame = av.VideoFrame.from_image(image)
            frame.pts = i
            frame.time_base = Fraction(1, rate)
            for packet in video.encode(frame):
                out.mux(packet)
        for packet in video.encode():
            out.mux(packet)
        if sound:
            total = seconds * audio_rate
            for start in range(0, total, 1024):
                n = min(1024, total - start)
                frame = av.AudioFrame(format="s16", layout="mono", samples=n)
                frame.sample_rate = audio_rate
                frame.time_base = Fraction(1, audio_rate)
                frame.pts = start
                samples = [int(12000 * math.sin(2 * math.pi * i * (440 if i < audio_rate else 880) / audio_rate))
                           for i in range(start, start + n)]
                frame.planes[0].update(struct.pack(f"<{n}h", *samples))
                for packet in audio.encode(frame):
                    out.mux(packet)
            for packet in audio.encode():
                out.mux(packet)
    return buf.getvalue()


def request(start=0, end=2, modes=("frames", "audio"), **frame_spec):
    return {"start_seconds": start, "end_seconds": end, "modalities": list(modes),
            "frames": {"fps": 2, **frame_spec}, "compression": 0.05}


def image(frame):
    url = frame["image_url"]
    if not url.startswith("data:image/jpeg;base64,"):
        raise AssertionError("unexpected image encoding")
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1], validate=True)))


def clip(audio):
    url = audio["audio_url"]
    if not url.startswith("data:audio/wav;base64,"):
        raise AssertionError("unexpected audio encoding")
    return wave.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1], validate=True)), "rb")


class VideoAvailabilityTests(unittest.TestCase):
    def test_optional_dependency(self):
        for module in ("av", "Image"):
            with patch.object(reader, module, None):
                self.assertFalse(available())
                with self.assertRaisesRegex(VideoReadError, "^video_decoder_unavailable$"):
                    VideoReader(b"mp4")


@unittest.skipUnless(available(), "requires the optional video decoder")
class VideoReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = make_clip()
        cls.source = VideoReader(cls.data)

    def test_metadata_and_half_open_read(self):
        self.assertEqual(self.source.metadata(), dict(width=192, height=128, has_audio=True,
                                                     duration_seconds=2, source_fps=8))
        output = self.source.read(request())
        self.assertEqual(set(output), {"frames", "audio"})
        self.assertEqual([f["timestamp_seconds"] for f in output["frames"]], [0, .5, 1, 1.5])
        for frame, expected in zip(output["frames"], [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0)]):
            self.assertEqual(tuple(int(ch > 127) for ch in image(frame).getpixel((90, 32))), expected)
        with clip(output["audio"]) as wav:
            self.assertEqual(wav.getnframes(), 32000)
            self.assertEqual(wav.getframerate(), 16000)
            self.assertEqual(wav.getsampwidth(), 2)
            self.assertEqual(wav.getnchannels(), 1)

    def test_noninteger_time_and_clamp_to_source_end(self):
        out = self.source.read(request(.3, 1.2, ["frames"], fps=10))
        self.assertEqual([f["timestamp_seconds"] for f in out["frames"]], [i / 10 for i in range(3, 12)])
        self.assertNotIn("audio", out)
        out = self.source.read(request(1.25, 7, fps=4))
        self.assertEqual([f["timestamp_seconds"] for f in out["frames"]], [1.25, 1.5, 1.75])
        self.assertEqual(out["audio"]["start_seconds"], 1.25)
        with clip(out["audio"]) as wav:
            self.assertEqual(wav.getnframes(), 12000)

    def test_crop_in_display_coordinates_then_resize(self):
        for rotation, box in [(0, dict(x=0, y=0, width=26, height=128)),
                              (90, dict(x=0, y=166, width=128, height=26))]:
            src = VideoReader(make_clip(False, rotation))
            meta = src.metadata()
            self.assertEqual((meta["width"], meta["height"]), (128, 192) if rotation else (192, 128))
            out = src.read(request(.5, 1, crop=box, size=dict(width=96, height=40)))
            self.assertEqual(len(out["frames"]), 1)
            pic = image(out["frames"][0])
            self.assertEqual(pic.size, (96, 40))
            self.assertGreater(min(pic.getpixel((48, 20))), 240)

    def test_audio_only_selects_the_right_tone_and_resamples(self):
        src = VideoReader(make_clip(audio_rate=44100))
        for start, expected in ((0.2, 440), (1.2, 880)):
            out = src.read(request(start, start + .5, ["audio"]))
            self.assertEqual(set(out), {"audio"})
            with clip(out["audio"]) as wav:
                self.assertEqual(wav.getnframes(), 8000)
                samples = struct.unpack("<8000h", wav.readframes(8000))
                crossings = sum(a < 0 <= b for a, b in zip(samples, samples[1:]))
                self.assertAlmostEqual(2 * crossings, expected, delta=4)

    def test_short_and_unavailable_audio(self):
        src = VideoReader(make_clip(False))
        self.assertFalse(src.metadata()["has_audio"])
        self.assertEqual(set(src.read(request())), {"frames"})
        with self.assertRaisesRegex(VideoReadError, "^video_no_audio$"):
            src.read(request(modes=["audio"]))
        with self.assertRaisesRegex(VideoReadError, "^video_audio_too_short$"):
            self.source.read(request(1, 1.01249, ["audio"]))
        with clip(self.source.read(request(1, 1.0125, ["audio"]))["audio"]) as wav:
            self.assertEqual(wav.getnframes(), 200)

    def test_nonlocal_and_invalid_inputs_are_rejected_before_decode(self):
        other = self.data.replace(b"url \0\0\0\1", b"url \0\0\0\0", 1)
        self.assertNotEqual(other, self.data)
        cases = (None, "file:///not-a-path", b"", b"https://invalid.example/clip.mp4",
                 b"#EXTM3U\n", self.data[:-100], self.data + b"junk", other,
                 self.data.replace(b"ftyp", b"moof", 1), self.data.replace(b"avc1", b"encv"))
        with patch.object(av, "open") as opener:
            for i, data in enumerate(cases):
                with self.subTest(i=i), self.assertRaisesRegex(VideoReadError, "^invalid_input_video$"):
                    VideoReader(data)
            with self.assertRaisesRegex(VideoReadError, "^input_video_too_large$"):
                VideoReader(b"x" * (reader.MAX_VIDEO_BYTES + 1))
            opener.assert_not_called()

    def test_source_limits(self):
        for oversize in (dict(rate=1, seconds=61), dict(rate=1, seconds=1, width=1920, height=1082)):
            with self.subTest(oversize=oversize), self.assertRaises(VideoReadError):
                VideoReader(make_clip(False, **oversize))
        src = VideoReader(make_clip(False, rate=1, seconds=1, width=1920, height=1080))
        self.assertEqual(src.metadata()["width"], 1920)

    def test_invalid_read_and_limits_before_decode(self):
        cases = (None, {}, request(1, 1), request(2, 3), request(-.01), request(True),
                 request(float("nan")), request(end=float("inf")), request(modes=[]),
                 request(modes=["audio", "audio"]), request(modes=["url"]), request(fps=0),
                 request(fps=False), request(fps=33), request(crop=dict(x=1, y=0, width=192, height=128)),
                 request(size=dict(width=0, height=100)), request(size=dict(width=999999, height=20)),
                 request(fps=16, size=dict(width=1920, height=1080)))
        with patch.object(av, "open") as opener:
            for i, call in enumerate(cases):
                with self.subTest(i=i), self.assertRaises(VideoReadError):
                    self.source.read(call)
            opener.assert_not_called()

    def test_backend_errors_do_not_include_source_or_paths(self):
        with patch.object(av, "open", side_effect=RuntimeError("contains a private path")):
            with self.assertRaisesRegex(VideoReadError, "^invalid_input_video$"):
                VideoReader(self.data)
            with self.assertRaisesRegex(VideoReadError, "^video_decode_failed$"):
                self.source.read(request())

    def test_encoded_result_budget(self):
        for modes in (["frames"], ["audio"]):
            with patch.object(reader, "_MAX_URL_BYTES", 64), self.assertRaisesRegex(
                    VideoReadError, "^video_read_too_large$"):
                self.source.read(request(modes=modes))
