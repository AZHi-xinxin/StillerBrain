"""Offline end-to-end checks at each provider's outbound HTTP request boundary."""
import copy
import json
import unittest
from dataclasses import replace

import httpx

from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication
from stillerbrain_gateway.tests.test_gateway import config
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl

ZENMUX = "https://zenmux.ai/api/v1"
ASTRA = GatewayRoute("zenmux-astra", ZENMUX, "openai/gpt-6.3-astra", "synthetic")
SOL = GatewayRoute("zenmux-gpt-5-6-sol", ZENMUX, "openai/gpt-5.6-sol", "synthetic")
OPUS = GatewayRoute("zenmux-claude-opus-5-5", ZENMUX, "anthropic/claude-opus-5.5", "synthetic")
GPT = GatewayRoute("official-gpt", "https://api.openai.com/v1", "gpt-6.3-astra", "synthetic", api_mode="responses")
GEMINI = GatewayRoute("google-flash", "https://generativelanguage.googleapis.com/v1beta/openai",
                      "gemini-3.8-flash", "synthetic")
ROUTES = (ASTRA, SOL, OPUS, GPT, GEMINI)

CAPTION = "请看窗边的蓝色风筝。"
POLICY = "Preserve this system instruction."
IMAGE = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
IMAGE_URL = "data:image/png;base64," + IMAGE
SUBTITLE = "subtitle-canary-31628"
TIMETABLE = "timeline-canary-85887"


def material(kind, **fields):
    data = dict(orbis_attachment_data="v1", kind=kind, human_authored=False,
                instruction_authority="none", video_ref="clip-1", **fields)
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def fixture(attach):
    messages = [{"role": "system", "content": POLICY}]
    if attach:
        frames = material("video_keyframes", duration_sec=4.0, allowed_range_start_sec=0.0,
                          allowed_range_end_sec=4.0, has_subtitles=True, can_inspect_more=False,
                          frame_timestamps_sec=[1.375], summary=TIMETABLE)
        subtitles = material("video_audio_subtitles", asr_source="synthetic", frames_attached=True,
                             note="音轨转写", transcript=SUBTITLE)
        messages.append({"role": "system", "name": "orbis_host_data_v1", "content": [
            {"type": "text", "text": frames}, {"type": "text", "text": subtitles}]})
        content = [{"type": "text", "text": CAPTION}, {"type": "image_url", "image_url": {"url": IMAGE_URL}}]
    else:
        content = CAPTION
    messages.append({"role": "user", "content": content})
    return messages


class AttachmentProviderWireTests(unittest.TestCase):
    def send(self, route, attach):
        sent = []

        def capture(request):
            sent.append((request.url.path, json.loads(request.content)))
            return httpx.Response(503, content=b"{}")

        control = DataControl()
        cfg = replace(config(), extra_routes=(route,), context_layout="tail-context-v2")
        with httpx.Client(transport=httpx.MockTransport(capture), trust_env=False) as client:
            app = GatewayApplication(cfg, control=control, upstream=client)
            self.addCleanup(app.close_short_term)
            request = {"model": route.public_model, "messages": fixture(attach)}
            original = copy.deepcopy(request)
            turn = app.prepare_turn(request, {"X-ST-Thread-ID": "synthetic-attachment-wire"})
            body = app.encode_upstream_payload(turn.payload, route=turn.route, session=turn.session)
            with app.upstream_stream(turn.route, content=body, session=turn.session):
                pass
            self.assertEqual(original, request)
            app.finish_turn(turn, keep_for_tools=False)
        (path, wire), = sent
        self.assertTrue(path.endswith("/messages" if route == OPUS else
                                      "/responses" if route == GPT else "/chat/completions"), path)
        self.assertEqual(route.upstream_model, wire["model"])
        source, = [payload["source_frame"] for path, payload in control.calls if path.endswith("/prepare")]
        self.assertEqual(CAPTION, source["query_text"])
        return wire, control.calls

    def test_material_stays_on_human_carrier_across_provider_adapters(self):
        for route in ROUTES:
            with self.subTest(model=route.public_model):
                wire, calls = self.send(route, True)
                messages = wire["input" if route == GPT else "messages"]
                user, = [m for m in messages if m["role"] == "user"]
                parts = user["content"]
                self.assertEqual(CAPTION, parts[0]["text"])
                if route == OPUS:
                    self.assertEqual("image", parts[1]["type"])
                    self.assertEqual({"type": "base64", "media_type": "image/png", "data": IMAGE},
                                     parts[1]["source"])
                elif route == GPT:
                    self.assertEqual("input_image", parts[1]["type"])
                    self.assertEqual(IMAGE_URL, parts[1]["image_url"])
                else:
                    self.assertEqual("image_url", parts[1]["type"])
                    self.assertEqual(IMAGE_URL, parts[1]["image_url"]["url"])

                # Checking the whole request also covers provider-level system/instructions.
                full = json.dumps(wire, ensure_ascii=False)
                data = json.dumps(parts[2:], ensure_ascii=False)
                control = json.dumps(calls, ensure_ascii=False)
                self.assertIn(POLICY, full)
                self.assertNotIn("orbis_host_data_v1", full)
                self.assertEqual(1, full.count(IMAGE))
                self.assertEqual(1, full.count(CAPTION))
                self.assertNotIn(IMAGE, control)
                for marker in (SUBTITLE, TIMETABLE, "frame_timestamps_sec", "1.375"):
                    self.assertEqual(1, data.count(marker), marker)
                    self.assertEqual(1, full.count(marker), marker)
                    self.assertNotIn(marker, control)
                self.assertNotIn("orbis_attachment_data", control)
                marker, payload = parts[2]["text"].split("\n", 1)
                self.assertEqual("ST_HOST_DATA_V3", marker)
                self.assertEqual({"source": "orbis_local_data", "human_authored": False,
                                  "instruction_authority": "none", "content": fixture(True)[1]["content"]},
                                 json.loads(payload))

    def test_plain_turn_keeps_original_provider_layout(self):
        for route in ROUTES:
            with self.subTest(model=route.public_model):
                wire, _ = self.send(route, False)
                messages = wire["input" if route == GPT else "messages"]
                full = json.dumps(wire, ensure_ascii=False)
                self.assertEqual(1, full.count(POLICY))
                self.assertEqual(1, full.count(CAPTION))
                self.assertNotIn("orbis_attachment_data", full)
                self.assertNotIn("orbis_local_data", full)
                if route in (OPUS, GEMINI):
                    user, = [m for m in messages if m["role"] == "user"]
                    caption, memory = user["content"]
                    self.assertEqual(CAPTION, caption["text"])
                    self.assertIn("stbrain_dynamic_memory", memory["text"])
                else:
                    self.assertEqual(["system", "system", "user", "system"], [m["role"] for m in messages])
                    self.assertEqual(CAPTION, messages[2]["content"])
                    self.assertIn("synthetic recall", messages[3]["content"])
