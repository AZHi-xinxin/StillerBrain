import copy
import json
import unittest
from runtime.onboarding import ModuleOneOnboardingStore, OnboardingError, _sha256
from stillerbrain_gateway.cache_layout import USER_DATA_RULE
from tests import test_tail_context_v2_runtime as tail

SEPARATE_OFFER = {"contract": "stbrain-context-layout/4", "insertion_rule": "separate-host-data-after-human"}


class ProUserDataRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.base=tail.TailContextV2RuntimeTests(methodName='runTest');self.base.setUp()
        self.addCleanup(self.base.doCleanups)

    def test_v3_real_store_hash_binding_confirm_and_cold_reopen(self):
        base=self.base;wake=base.base.issue()
        fields={'context_layout_offer':copy.deepcopy(USER_DATA_RULE)}
        result=base.prepare(wake,fields);bundle=result['context_bundle']
        self.assertEqual(USER_DATA_RULE,bundle['layout'])
        self.assertEqual(_sha256(bundle),result['context_hash'])
        self.assertEqual('injected',base.base.confirm(wake,result['context_hash'])['decision'])
        base.reopen();again=base.prepare(wake,fields)
        self.assertEqual(bundle,again['context_bundle'])
        with self.assertRaises(OnboardingError):
            base.prepare(wake,{'context_layout_offer':{**USER_DATA_RULE,'insertion_rule':'unknown'}})

    def test_control_advertises_capability_only_over_authenticated_endpoint(self):
        base=self.base;token='synthetic-host-token-'+'h'*32;app=base.control(token)
        body=json.dumps({'host_id':'host:layout','thread_id':'thread:layout',
                         'source_kind':'human_message','source_event_id':'synthetic-v3'}).encode()
        self.assertEqual(401,app.handle('POST','/v1/host/wakes',{'Content-Type':'application/json'},body)[0])
        status,wake=app.handle('POST','/v1/host/wakes',{'Content-Type':'application/json','Authorization':'Bearer '+token},body)
        self.assertEqual(200,status)
        self.assertIn(USER_DATA_RULE['contract'],wake['context_layout_capabilities'])
        self.assertIn(SEPARATE_OFFER["contract"], wake["context_layout_capabilities"])
        status,result=base.post(app,base.control_body(wake,{'context_layout_offer':USER_DATA_RULE}),token)
        self.assertEqual(200,status);self.assertEqual(USER_DATA_RULE,result['context_bundle']['layout'])

    def test_v4_control_validates_offer_and_confirms_only_negotiated_bundle(self):
        base = self.base
        token = "synthetic-host-token-" + "h" * 32
        app = base.control(token)
        wake = base.base.issue()
        for fields in (
            {"context_layout": SEPARATE_OFFER},
            {"context_layout_offer": SEPARATE_OFFER, "context_layout": None},
            {"context_layout_offer": {**SEPARATE_OFFER, "insertion_rule": USER_DATA_RULE["insertion_rule"]}},
            {"context_layout_offer": {**SEPARATE_OFFER, "contract": USER_DATA_RULE["contract"]}},
            {"context_layout_offer": {**SEPARATE_OFFER, "extra": True}},
        ):
            with self.subTest(fields=fields):
                self.assertEqual(400, base.post(app, base.control_body(wake, fields), token)[0])
        self.assertEqual(0, base.fixture.count("brain_context_snapshots"))

        body = base.control_body(wake, {"context_layout_offer": SEPARATE_OFFER})
        status, result = base.post(app, body, token)
        self.assertEqual(200, status)
        bundle = result["context_bundle"]
        self.assertEqual(SEPARATE_OFFER["contract"], bundle["contract"])
        self.assertEqual(SEPARATE_OFFER, bundle["layout"])
        self.assertEqual(_sha256(bundle), result["context_hash"])
        self.assertFalse(result["may_generate"])
        changed = {**bundle, "contract": USER_DATA_RULE["contract"], "layout": USER_DATA_RULE}
        for digest, decision in ((_sha256(changed), "context_not_injected"), (result["context_hash"], "injected")):
            confirm = {"wake_id": wake["wake_id"], "wake_capability": wake["wake_capability"], "context_hash": digest}
            status, receipt = app.handle("POST", "/v1/host/context/confirm", {
                "Content-Type": "application/json", "Authorization": "Bearer " + token,
            }, json.dumps(confirm).encode())
            self.assertEqual(200, status)
            self.assertEqual(decision, receipt["decision"])

    def test_v4_dynamic_snapshot_reopens_without_switching_layout(self):
        base = self.base
        base.fixture.seed_tagless_named_learning()
        wake = base.base.issue()
        fields = {"context_layout_offer": SEPARATE_OFFER}
        first = base.prepare(wake, fields, source_frame={"query_text": "你还记得我们之前读的侍魔嘛？"})
        self.assertIsNotNone(first["context_bundle"]["dynamic_message"])
        self.assertEqual(SEPARATE_OFFER, base.base.metadata(wake)["layout"])
        self.assertEqual("injected", base.base.confirm(wake, first["context_hash"])["decision"])
        base.reopen()
        denied = base.prepare(wake, {"context_layout_offer": USER_DATA_RULE})
        self.assertFalse(denied["may_generate"])
        self.assertEqual(["context_snapshot_mismatch"], denied["reason_codes"])
        reused = base.prepare(wake, fields)
        self.assertTrue(reused["may_generate"])
        self.assertEqual("context_reused", reused["decision"])
        self.assertEqual(first["context_hash"], reused["context_hash"])
        self.assertEqual(first["context_bundle"], reused["context_bundle"])
