"""Authored JSON projection and immutable runtime contracts; synthetic data only."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from runtime.self_thought_history import (HISTORY_CONTRACT, BUNDLE_CONTRACT, project_self_thought_segments,
    stable_history, history_messages, prepare_history, valid_history, native_messages)
from runtime.onboarding import ModuleOneOnboardingStore, _sha256
from tests import test_self_thought_projection as projection_fixture
pair = projection_fixture.pair


class NativeProjectionTests(unittest.TestCase):
    def test_order_paths_atomic_nested_pair_and_extra_are_lossless(self):
        source = {"left": ["plain", pair({"nested": pair("INNER T", "INNER D")},
                    {"nested": ["D", None]}, extra={"empty": [], "nested": pair("EXTRA T", "EXTRA D")})],
                  "right/a~b": pair("SECOND T", "SECOND D"), "empty": {}, "count": 0}
        before = deepcopy(source)
        segments = project_self_thought_segments(source)
        samples = [s for s in segments if s["kind"] == "sample"]
        self.assertEqual(["/left/1", "/right~1a~0b"], [s["source_path"] for s in samples])
        self.assertEqual(source["left"][1]["thought"], samples[0]["thought"])
        self.assertEqual(source["left"][1]["definition"], samples[0]["definition"])
        self.assertEqual(source["left"][1]["extra"], samples[0]["extra"]["extra"])
        messages = history_messages({"segments": segments})
        self.assertEqual(2, len([m for m in messages if m["role"] == "assistant"]))
        wire = json.dumps(messages, ensure_ascii=False)
        for marker in ("INNER T", "INNER D", "EXTRA T", "EXTRA D", "SECOND T", "SECOND D"):
            self.assertEqual(1, wire.count(marker), marker)
        self.assertNotIn("object_keys", wire); self.assertNotIn("array_length", wire)
        self.assertIn('"empty":{}', "".join(m["content"] for m in messages))
        self.assertEqual(before, source)

    def test_empty_unknown_unmarked_values_use_exact_legacy_projection(self):
        from runtime.self_content import project_thought_entries
        for value in (pair("", "D"), pair(None, "D"), {"thought": "T", "definition": "D"},
                      {"$st_entry": "thought_definition/v2", "thought": "T", "definition": "D"},
                      [], {}, False, "思考：不是协议字段"):
            with self.subTest(value=value):
                self.assertEqual([{"kind": "value", "source_path": "", "value": project_thought_entries(value, enabled=True)}],
                                 project_self_thought_segments(value))

    def test_framework_metadata_unselected_facets_and_nested_lookalikes(self):
        content = {**pair("ROOT T", "ROOT D", authored={"facets": "NESTED KEEP"}),
                   "facets": {"hidden": pair("HIDDEN T", "HIDDEN D")}, "schema_version": "META"}
        source = stable_history(content, {"selected": pair("SELECT T", "SELECT D")}, revision_id="r", content_hash="a"*64)
        self.assertTrue(valid_history(source))
        wire = json.dumps(history_messages(source))
        for marker in ("ROOT T", "ROOT D", "SELECT T", "SELECT D", "NESTED KEEP"):
            self.assertEqual(1, wire.count(marker))
        self.assertNotIn("HIDDEN", wire); self.assertNotIn("META", wire)

    def test_selected_dynamic_summary_never_substitutes_full_body(self):
        from runtime.facet_recall import facet_body, facet_summary
        from runtime.self_thought_history import has_samples
        active = {"revision_id": "r", "content_hash": "a"*64,
                  "content": {"active_identity_capsule": "ORDINARY", "facets": {
                      "full": pair("FULL T", "FULL D"),
                      "summary": {"text": "UNSELECTED FULL", "summary": pair("SUM T", "SUM D")},
                      "hidden": pair("HIDDEN T", "HIDDEN D")}}}
        dynamic = {"self_facets": {
            "facets": {"full": facet_body(active["content"]["facets"]["full"], thought_enabled=True)},
            "summaries": {"summary": facet_summary(active["content"]["facets"]["summary"], thought_enabled=True)},
            "summary_separator": "SEPARATOR",
        }, "people_memory": {"untouched": pair("FOREIGN T", "FOREIGN D")}}
        source = prepare_history(active, [], dynamic)
        self.assertTrue(valid_history(source))
        self.assertEqual([], source["dynamic_entries"])
        self.assertFalse(has_samples(source))
        prefix, tail = native_messages(source, {"role": "system", "content": "ORDINARY"}, dynamic,
                                      compact=False, pinned_text="", details_text="")
        # Dynamic facets/summaries must stay in tail and never mutate stable prefix.
        prefix_wire = json.dumps(prefix, ensure_ascii=False)
        tail_wire = json.dumps(tail, ensure_ascii=False)
        self.assertEqual([{"role": "system", "content": "ORDINARY"}], prefix)
        self.assertFalse(any(m.get("role") == "assistant" for m in prefix))
        for marker in ("FULL T", "FULL D", "SUM T", "SUM D", "FOREIGN T", "FOREIGN D", "SEPARATOR"):
            self.assertNotIn(marker, prefix_wire)
            self.assertEqual(1, tail_wire.count(marker), marker)
        self.assertNotIn("UNSELECTED FULL", prefix_wire + tail_wire)
        self.assertNotIn("HIDDEN", prefix_wire + tail_wire)


class NativeSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.fixture = projection_fixture.SnapshotProjectionTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.mode(True)
        self.f = self.fixture.f

    def prepare(self, layout=None):
        wake = self.f.store.issue_wake(**self.fixture.scope, host_id="native-host", thread_id="native-thread",
            source_kind="human_message", source_event_id="native-event-" + str(layout))
        args = {**self.fixture.scope, "wake_id": wake["wake_id"], "wake_capability": wake["wake_capability"],
                "source_digest": "source", "host_contract_digest": "host", "facet_names": ["selected"],
                "self_thought_history": HISTORY_CONTRACT}
        if layout:
            rules = {
                "stbrain-context-layout/2": "after-client-messages",
                "stbrain-context-layout/3": "within-current-human-data",
                "stbrain-context-layout/4": "separate-host-data-after-human",
            }
            args["context_layout_offer"] = {"contract": layout, "insertion_rule": rules[layout]}
        return args, self.f.store.build_pre_generation_context(**args)

    def test_new_contract_replay_and_restart_keep_same_hash_for_all_layouts(self):
        for layout in (None, "stbrain-context-layout/2", "stbrain-context-layout/3", "stbrain-context-layout/4"):
            with self.subTest(layout=layout):
                args, result = self.prepare(layout)
                self.assertEqual("context_prepared", result["decision"])
                bundle = result["context_bundle"]
                self.assertEqual(BUNDLE_CONTRACT, bundle["contract"])
                self.assertEqual(args.get("context_layout_offer"), bundle["layout"])
                self.assertEqual(7, len(bundle)); self.assertEqual(_sha256(bundle), result["context_hash"])
                self.assertTrue(valid_history(bundle["self_thought_history"]["source"]))
                restarted = ModuleOneOnboardingStore(self.f.database, capability_secret=self.f.store.capability_secret,
                    wake_ttl_seconds=300, edit_challenge_ttl_seconds=300)
                again = restarted.build_pre_generation_context(**args)
                self.assertEqual("context_reused", again["decision"])
                self.assertEqual(bundle, again["context_bundle"])
                self.assertEqual(result["context_hash"], again["context_hash"])

    def test_native_pinned_rebuild_preserves_pin_once_and_legacy_fallback(self):
        args, result = self.prepare("stbrain-context-layout/2")
        with self.f.store._connect() as db:
            snapshot = db.execute("SELECT * FROM brain_context_snapshots WHERE wake_id=?", (args["wake_id"],)).fetchone()
        stable, dynamic = json.loads(snapshot["stable_json"]), json.loads(snapshot["dynamic_json"])
        source = result["context_bundle"]["self_thought_history"]["source"]
        with patch("runtime.onboarding.pinned_context_text", return_value="SYNTHETIC PIN"):
            message = self.f.store._context_message(stable=stable, dynamic=dynamic, compact=2)
            bundle = self.f.store._context_bundle(stable=stable, dynamic=dynamic, message=message,
                history=source, compact=2, layout=result["context_bundle"]["layout"],
                wake=result["context_bundle"]["binding"], source_digest="source", host_contract_digest="host")
        self.assertEqual(1, json.dumps(bundle["self_thought_history"]["stable_messages"]).count("SYNTHETIC PIN"))
        self.assertEqual(1, bundle["stable_message"]["content"].count("SYNTHETIC PIN"))
        self.assertIn("CAP T", bundle["stable_message"]["content"])

    def test_snapshot_cannot_change_projection_contract_after_prepare(self):
        args, result = self.prepare()
        args.pop("self_thought_history")
        rejected = self.f.store.build_pre_generation_context(**args)
        self.assertEqual(["context_snapshot_mismatch"], rejected["reason_codes"])
        self.assertFalse(rejected["may_generate"])
