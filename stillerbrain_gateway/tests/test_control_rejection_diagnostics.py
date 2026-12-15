"""Content-free Control failure diagnostics; mock transport, no external requests."""
import unittest
import httpx
from stillerbrain_gateway.server import ControlClient, GatewayError

class ControlRejectionDiagnosticsTests(unittest.TestCase):
    def failure(self, status, body, path="/v1/host/context/prepare"):
        def handler(request):
            return httpx.Response(status, content=body, headers={"Content-Type": "application/json"})
        with httpx.Client(transport=httpx.MockTransport(handler)) as transport:
            client=ControlClient("http://control.invalid", "synthetic-private-token", client=transport)
            with self.assertRaises(GatewayError) as caught:
                client.post(path, {})
            error=caught.exception
            self.assertEqual("st_control_rejected", error.code)
            return str(error), error.payload()["error"]["message"]
    def test_known_code_retains_stage_and_status(self):
        import json
        _,message=self.failure(400,json.dumps({"error":"invalid_request","detail":"protected_persistence_value"}).encode())
        self.assertIn("准备记忆上下文", message)
        self.assertIn("HTTP 400", message)
        self.assertIn("protected_persistence_value", message)
    def test_arbitrary_details_and_untrusted_paths_are_never_reflected(self):
        import json
        secret="synthetic-private-token"
        for body in [json.dumps({"error":"invalid_request","detail":secret}).encode(),
                     json.dumps({"error":secret}).encode(), b'<html>synthetic-private-token</html>',
                     json.dumps({"error":{"code":secret}}).encode(),
                     b'"synthetic-private-token"',
                     json.dumps({"error":"invalid_request","detail":"protected_persistence_value","padding":"x"*5000}).encode()]:
            text,message=self.failure(400,body,"/"+secret)
            self.assertNotIn(secret,text+message)
            self.assertIn("unclassified",message)
            self.assertIn("内部控制",message)
    def test_auth_failure_is_distinguishable_without_token(self):
        _,message=self.failure(401,b'{"error":"unauthorized"}',"/v1/host/wakes")
        self.assertIn("建立本轮会话",message)
        self.assertIn("unauthorized",message)
        self.assertNotIn("synthetic-private-token",message)

    def test_source_location_is_strictly_typed_and_never_arbitrary(self):
        import json
        for diagnostic in [{"type":{}}, {"type":"validation","sites":[{"source":[],"line":5}]},
                           {"type":"validation","sites":[{"source":"secret-private-file","line":5}]},
                           {"type":"validation","sites":[{"source":"onboarding","line":"private-content"}]}]:
            _,message=self.failure(400,json.dumps({"error":"invalid_request","detail":"private-body","diagnostic":diagnostic}).encode())
            self.assertNotIn("private",message)
            self.assertNotIn("位置",message)
        _,message=self.failure(400,json.dumps({"error":"invalid_request","diagnostic":{"type":"validation","sites":[{"source":"onboarding","line":3137}]}}).encode())
        self.assertIn("onboarding:3137",message)
    def test_control_exposes_only_allowlisted_trace_sites(self):
        from mcp_server.control_server import _control_rejection_site
        try:
            raise ValueError("synthetic-private-token")
        except ValueError as exc:
            result=_control_rejection_site(exc)
        self.assertEqual({"type":"validation","sites":[]},result)
