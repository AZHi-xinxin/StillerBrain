"""Synthetic ST gateway → host → grant checks for one independently approved star."""
from contextlib import closing
import hashlib
import hmac
import json
import sqlite3
import unittest
from unittest.mock import patch

import httpx

from runtime.atlas_device_grants import AtlasDeviceGrants, AtlasGrantError
from stillerbrain_gateway.atlas import AtlasGateway, SUMMARY, project_response
from stillerbrain_gateway.tests import test_atlas_end_to_end as fixture
from stillerbrain_gateway.tests.test_gateway_atlas import (
    INTENT, REVOKE, REVOKE_REQUEST, SNAPSHOT, TOKEN, VERIFIER, response,
)


HOST_PATH = "/v1/host/atlas/summary"
HEADER = "X-Atlas-Summary-Proof"
SCHEMA = "orbis.st.atlas-summary/1"
RESULT = "orbis.st.atlas-summary-result/1"
PROBE = "0" * 64
STAR = "c" * 64
LINE = "合成测试，冬天的第一场雪。"


def proof(key, verifier=VERIFIER):
    return hmac.new(key.encode("ascii"), (SCHEMA + "\n" + verifier).encode("ascii"), hashlib.sha256).hexdigest()


class AtlasLineTests(unittest.TestCase):
    # Reuse the isolated SQLite and two real loopback HTTP servers without
    # inheriting the legacy test methods.
    start_server = fixture.AtlasEndToEndTests.start_server
    call = fixture.AtlasEndToEndTests.call
    register = fixture.AtlasEndToEndTests.register
    tearDown = fixture.AtlasEndToEndTests.tearDown

    def setUp(self):
        fixture.AtlasEndToEndTests.setUp(self)
        self.proof = proof(self.config.gateway_token)
        self.register()

    def request(self, star=STAR, token=TOKEN, extra=(), **kw):
        return self.call(SUMMARY, "POST", token, {"schema": SCHEMA, "id": star},
                         extra=((HEADER, self.proof), *extra), **kw)

    def test_summary_read_only_bound_to_requested_star_and_owner(self):
        graph = self.call(SNAPSHOT, token=TOKEN)[2]
        star = graph["stars"][0]["id"]
        self.assertEqual({"type", "storedAt", "id"}, set(graph["stars"][0]))
        with closing(sqlite3.connect(self.database)) as db:
            before = list(db.iterdump())
        with patch("runtime.atlas_line.read_line", return_value=LINE) as read:
            status, headers, result = self.request(star)
        self.assertEqual((200, {"schema": RESULT, "id": star, "line": LINE}), (status, result))
        self.assertEqual("no-store", headers["Cache-Control"])
        read.assert_called_once()
        scope, opaque = read.call_args.args
        self.assertEqual((self.database, "synthetic-owner", "synthetic-model", star),
                         (scope.database, scope.owner_id, scope.model_id, opaque))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(before, list(db.iterdump()))

    def test_probe_checks_grant_without_reading_any_memory(self):
        with patch("runtime.atlas_line.read_line") as read, patch.object(self.grants, "_reader") as graph:
            self.assertEqual({"schema": RESULT, "id": PROBE, "line": None}, self.request(PROBE)[2])
            self.assertEqual(200, self.call(REVOKE, "POST", TOKEN, REVOKE_REQUEST)[0])
            self.assertEqual(401, self.request(PROBE)[0])
            self.assertEqual(401, self.request()[0])
            read.assert_not_called()
            graph.assert_not_called()

    def test_unavailable_line_is_null(self):
        with patch("runtime.atlas_line.read_line", return_value=None):
            self.assertEqual({"schema": RESULT, "id": STAR, "line": None}, self.request()[2])

    def test_real_reader_on_visible_star_then_archive(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("""UPDATE emotion_memories SET summary=?, sensitivity='internal',
                          context_policy='normal', recall_mode='summary_only',
                          default_decision='background_reference', disclosure='summary_only',
                          explicit_request_override='allow_after_confirmation',
                          allow_contexts_json='[]', deny_contexts_json='[]'
                          WHERE memory_id='synthetic-emotion'""", (LINE,))
            db.commit()
            graph = self.call(SNAPSHOT, token=TOKEN)[2]
            star = next(node["id"] for node in graph["stars"] if node["type"] == "情感")
            self.assertNotIn(LINE, json.dumps(graph, ensure_ascii=False))
            self.assertEqual({"schema": RESULT, "id": star, "line": LINE}, self.request(star)[2])
            self.assertEqual({"schema": RESULT, "id": STAR, "line": None}, self.request(STAR)[2])
            db.execute("UPDATE emotion_memories SET lifecycle='archived' WHERE memory_id='synthetic-emotion'")
            db.commit()
            self.assertEqual({"schema": RESULT, "id": star, "line": None}, self.request(star)[2])

    def test_authority_proof_is_mandatory_device_bound_and_unique(self):
        body = {"schema": SCHEMA, "id": STAR}
        wrong_proofs = ("", self.proof.upper(), self.proof + "0", proof(self.config.host_token),
                        proof(self.config.gateway_token, "3" * 64), "z" * 64)
        with patch.object(self.app.atlas, "request") as host:
            for value in [None, *wrong_proofs]:
                extra = () if value is None else ((HEADER, value),)
                self.assertEqual(401, self.call(SUMMARY, "POST", TOKEN, body, extra=extra)[0])
            self.assertEqual(401, self.request(extra=((HEADER.lower(), self.proof),))[0])
            self.assertEqual(401, self.request(extra=(("Authorization", "Bearer " + TOKEN),))[0])
            for other in (None, "orb_atlas_" + "B" * 43, self.config.gateway_token, self.config.host_token):
                self.assertEqual(401, self.request(token=other)[0])
            host.assert_not_called()
        self.assertEqual(200, self.call(SNAPSHOT, token=TOKEN)[0])

    def test_duplicates_junk_and_invalid_ids_never_reach_host(self):
        with patch.object(self.app.atlas, "request") as host:
            for identity in ("", STAR.upper(), STAR + "0", STAR[:-1], [], None, VERIFIER, self.proof):
                self.assertEqual(400, self.request(identity)[0])
            for fields in ({"schema": "other"}, {"extra": True}, {"owner_id": "elsewhere"},
                           {"verifier": VERIFIER}, {"proof": self.proof}, {"token": TOKEN}):
                raw = json.dumps({"schema": SCHEMA, "id": STAR, **fields}).encode()
                self.assertEqual(400, self.request(raw=raw)[0])
            duplicate = ('{"schema":"' + SCHEMA + '","id":"' + STAR + '","id":"' + STAR + '"}').encode()
            self.assertEqual(400, self.request(raw=duplicate)[0])
            self.assertEqual(413, self.request(raw=b" " * 2049)[0])
            self.assertEqual(400, self.request(extra=(("Origin", "https://untrusted.invalid"),))[0])
            self.assertEqual(405, self.call(SUMMARY, "GET", TOKEN)[0])
            self.assertEqual(400, self.call(SUMMARY + "?foo=bar", "POST", TOKEN)[0])
            host.assert_not_called()

    def test_host_gets_only_verifier_and_fixed_request(self):
        app = self.control_server.application
        with patch.object(app, "handle", wraps=app.handle) as handle:
            self.assertEqual(200, self.request(PROBE)[0])
        handle.assert_called_once()
        method, path, headers, body = handle.call_args.args
        self.assertEqual(("POST", HOST_PATH), (method, path))
        self.assertEqual({"schema": SCHEMA, "id": PROBE, "verifier": VERIFIER}, json.loads(body))
        self.assertNotIn(HEADER, headers)
        self.assertEqual("Bearer " + self.config.host_token, headers["Authorization"])
        for secret in (TOKEN, self.proof, self.config.gateway_token):
            self.assertNotIn(secret, str(headers) + body.decode())
        auth = {"Authorization": "Bearer " + self.config.host_token, "Content-Type": "application/json"}
        for token in (self.config.gateway_token, TOKEN, app.human_token):
            self.assertEqual(401, app.handle("POST", path, {**auth, "Authorization": "Bearer " + token}, body)[0])
        self.assertEqual(400, app.handle("POST", path, {**auth, HEADER: self.proof}, body)[0])
        extra = json.dumps({**json.loads(body), "owner_id": "elsewhere"}).encode()
        self.assertEqual(400, app.handle("POST", path, auth, extra)[0])

    def test_busy_disabled_foreign_and_rotated_credential(self):
        self.grants.enabled = False
        self.assertEqual(403, self.request(PROBE)[0])
        self.grants.enabled = True
        with self.grants._reads:
            self.assertEqual(503, self.request(PROBE)[0])
        foreign = AtlasDeviceGrants(self.database, "different-owner", "synthetic-model",
                                    enabled=True, id_key=b"k" * 32)
        with self.assertRaises(AtlasGrantError) as denied:
            foreign.summary(VERIFIER, PROBE)
        self.assertEqual(401, denied.exception.status)
        self.register({**INTENT, "requestId": "d" * 32, "verifier": "f" * 64})
        self.assertEqual(401, self.request(PROBE)[0])

    def test_revocation_during_line_read_invalidates_inflight_result(self):
        other = AtlasDeviceGrants(self.database, "synthetic-owner", "synthetic-model",
                                  enabled=True, id_key=b"k" * 32)
        def revoke(*args):
            other.revoke(VERIFIER, REVOKE_REQUEST)
            return LINE
        with patch("runtime.atlas_line.read_line", side_effect=revoke):
            status, _, body = self.request()
        self.assertEqual((401, {"error": {"code": "unauthorized"}}), (status, body))

    def test_only_short_plain_line_permitted_even_from_internal_service(self):
        for invalid in ("", " ", "雪" * 59, "x\u2028y", "x\u2029y", "x\u202ey", "x\ry", "x\ny",
                        "<b>雪</b>", "x\x00y", "x\ud800y", TOKEN, False, 0, {}, []):
            with patch("runtime.atlas_line.read_line", return_value=invalid):
                self.assertEqual(503, self.request()[0])
            with self.assertRaises(AtlasGrantError):
                project_response(SUMMARY, {"schema": RESULT, "line": invalid, "id": STAR}, {"id": STAR})
        for value in ("雪", "🌙" * 58):
            with patch("runtime.atlas_line.read_line", return_value=value):
                self.assertEqual(value, self.request()[2]["line"])

    def test_secrets_and_reader_errors_are_opaque(self):
        for value in (self.config.gateway_token, self.config.host_token, self.control_server.application.human_token,
                      self.config.upstream_api_key):
            with patch("runtime.atlas_line.read_line", return_value=value):
                status, _, body = self.request()
                self.assertEqual((503, {"error": {"code": "atlas_unavailable"}}), (status, body))
        with patch("runtime.atlas_line.read_line", side_effect=RuntimeError("private text")):
            self.assertEqual({"error": {"code": "atlas_unavailable"}}, self.request()[2])

    def test_no_redirects_or_mismatched_or_extra_response_fields(self):
        reply = {"schema": RESULT, "line": LINE, "id": STAR}
        for candidate in (response({}, 307, {"Location": "https://untrusted.invalid"}),
                          response({**reply, "id": PROBE}), response({**reply, "text": "extra"}),
                          response({**reply, "schema": "wrong"}), response({**reply, "line": "<html>"})):
            requests = []
            def serve(request):
                requests.append(request)
                return candidate
            gate = AtlasGateway("http://control.test", "synthetic-host",
                                transport=httpx.MockTransport(serve))
            with self.assertRaises(AtlasGrantError):
                gate.request(SUMMARY, {"schema": SCHEMA, "id": STAR, "verifier": VERIFIER})
            self.assertEqual(1, len(requests))
        with self.assertRaises(AtlasGrantError):
            project_response(SUMMARY, {**reply, "id": PROBE}, {"id": PROBE})


if __name__ == "__main__":
    unittest.main()
