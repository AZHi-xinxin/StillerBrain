"""Synthetic group labels/costs and frozen legacy snapshot compatibility."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from runtime.onboarding import ModuleOneOnboardingStore
from runtime.ordinary_access import authenticated_ordinary_operation
from runtime.people_memory import (
    PeopleMemoryStore, canonical, estimate_tokens, pinned_context_text, people_dynamic_text,
)
from tests import test_onboarding as fixtures


def legacy_projection(projected):
    """The l106 JSON shape, without the additive new presentation fields."""
    result = deepcopy(projected)
    result.pop("presentation_version", None)
    if result:
        result["receipt"].pop("groups", None)
        result["receipt"].pop("unique_people_count", None)
    return result


def legacy_dynamic_text(dynamic):
    """Frozen l106 rendering contract, independent of the candidate renderer."""
    people = dynamic.get("people_memory", {})
    result = {}
    if people.get("details"):
        result["我眼中的人"] = people["details"]
    if people.get("ambiguous"):
        result["人物候选（须选明确ID，不猜指代）"] = people["ambiguous"]
    return canonical(result) if result else ""


class PeopleGroupPresentationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.store = PeopleMemoryStore(self.directory / "synthetic.db")
        self.identity = {"owner_id": "synthetic-owner", "model_id": "synthetic-model"}

    def save(self, values, *, store=None, **kwargs):
        store = store or self.store
        with authenticated_ordinary_operation(**self.identity, scope="people_memory"):
            return store.save(**self.identity, patch=values, **kwargs)["item"]

    def project(self, query="", *, store=None):
        store = store or self.store
        with store._connect() as connection:
            return store.project(connection, **self.identity, query=query)

    def model_receipt(self, result):
        return json.loads(people_dynamic_text({"people_memory": result}))["人物分组回执"]

    def test_summary_full_and_different_person_match_matrix_keeps_prefix_and_prose(self):
        body = '  原文\r\n"引号" \\ 路径 😀  '
        for summary in ("作者原概述", ""):
            for match in (False, True):
                with self.subTest(summary=bool(summary), match=match):
                    store = PeopleMemoryStore(self.directory / f"matrix-{bool(summary)}-{match}.db")
                    pin = self.save({"name": "Iris", "pinned": True, "understanding": body,
                                     "summary": summary, "extra": {"old": [False, 0]}}, store=store)
                    ordinary = self.save({"name": "Sage", "understanding": {"view": "原判断"},
                                          "extra": ["补充", None]}, store=store)
                    before = self.project("unrelated", store=store)
                    result = self.project("Sage" if match else "unrelated", store=store)
                    self.assertEqual(2, result["presentation_version"])
                    self.assertEqual(before["pinned"], result["pinned"])
                    self.assertEqual(pinned_context_text({"people_memory": before}),
                                     pinned_context_text({"people_memory": result}))
                    expected_pin = {"person_id": pin["person_id"], "name": "Iris", "recognition": summary or body}
                    if not summary: expected_pin["extra"] = {"old": [False, 0]}
                    self.assertEqual([expected_pin], result["pinned"])
                    self.assertEqual(canonical({"我眼中的人（置顶）": [expected_pin]}),
                                     pinned_context_text({"people_memory": result}))
                    tail = json.loads(people_dynamic_text({"people_memory": result}))
                    self.assertEqual(match, "本轮匹配的人物（补充）" in tail)
                    self.assertNotIn("我眼中的人", tail)
                    if match:
                        self.assertEqual([{"person_id": ordinary["person_id"], "name": "Sage",
                            "understanding": {"view": "原判断"}, "extra": ["补充", None]}], tail["本轮匹配的人物（补充）"])
                    receipt = tail["人物分组回执"]
                    self.assertEqual(1, receipt["groups"]["pinned"]["count"])
                    self.assertEqual(int(match), receipt["groups"]["matched"]["count"])
                    self.assertEqual(1 + int(match), receipt["unique_people_count"])
                    self.assertEqual("pinned_summary" if summary else "pinned_full",
                                     receipt["groups"]["pinned"]["items"][0]["form"])
                    self.assertEqual(estimate_tokens(expected_pin), receipt["groups"]["pinned"]["estimated_tokens"])
                    self.assertEqual(sum(x["estimated_tokens"] for x in result["receipt"]["items"]),
                                     receipt["estimated_tokens"])

    def test_same_person_summary_and_full_match_have_separate_costs_but_one_identity(self):
        item = self.save({"name": "Iris", "pinned": True, "summary": "short", "understanding": "long " * 40})
        result = self.project("Iris")
        receipt = result["receipt"]
        self.assertEqual(1, receipt["unique_people_count"])
        self.assertEqual(["pinned_summary", "matched_full"], receipt["items"][0]["forms"])
        for kind, view in (("pinned", result["pinned"][0]), ("matched", result["details"][0])):
            group = receipt["groups"][kind]
            self.assertEqual(1, group["count"])
            self.assertEqual(item["person_id"], group["items"][0]["person_id"])
            self.assertEqual(estimate_tokens(view), group["estimated_tokens"])
        self.assertEqual(receipt["groups"]["pinned"]["estimated_tokens"] + receipt["groups"]["matched"]["estimated_tokens"],
                         receipt["estimated_tokens"])
        self.assertEqual(receipt["estimated_tokens"], receipt["items"][0]["estimated_tokens"])
        self.assertEqual(1, self.model_receipt(result)["unique_people_count"])

    def test_full_pin_dedup_does_not_exclude_a_different_matched_person(self):
        pin = self.save({"name": "Iris", "pinned": True, "understanding": "full pin"})
        ordinary = self.save({"name": "Sage", "understanding": "ordinary"})
        result = self.project("Iris and Sage")
        self.assertEqual([pin["person_id"]], [x["person_id"] for x in result["pinned"]])
        self.assertEqual([ordinary["person_id"]], [x["person_id"] for x in result["details"]])
        self.assertEqual(2, result["receipt"]["unique_people_count"])
        self.assertEqual(1, result["receipt"]["groups"]["matched"]["count"])

    def test_ambiguity_stays_separate_and_never_counts_candidates_as_projected_people(self):
        self.save({"name": "Robin", "understanding": "FIRST PRIVATE BODY"})
        self.save({"name": "Robin", "understanding": "SECOND PRIVATE BODY"})
        result = self.project("Robin")
        receipt = self.model_receipt(result)
        self.assertEqual(0, receipt["unique_people_count"])
        self.assertEqual({"reference_count": 1, "estimated_tokens": estimate_tokens(result["ambiguous"])},
                         receipt["groups"]["ambiguous"])
        self.assertEqual(receipt["groups"]["ambiguous"]["estimated_tokens"], receipt["estimated_tokens"])
        self.assertEqual(0, receipt["groups"]["pinned"]["count"])
        self.assertEqual(0, receipt["groups"]["matched"]["count"])
        self.assertIn("人物候选（须选明确ID，不猜指代）", people_dynamic_text({"people_memory": result}))
        self.assertNotIn("PRIVATE BODY", people_dynamic_text({"people_memory": result}))

    def test_model_receipt_is_small_explicit_metadata_not_host_receipt_or_body(self):
        self.save({"name": "Iris", "pinned": True, "summary": "SUMMARY", "understanding": "BODY"})
        result = self.project("Iris")
        host = result["receipt"]
        host.update({"updated_at": "DO_NOT_EXPOSE_TIME", "private_state": "DO_NOT_EXPOSE_STATE"})
        host["groups"]["pinned"]["items"][0].update({"version": 991, "extra": "DO_NOT_EXPOSE_EXTRA"})
        receipt = self.model_receipt(result)
        self.assertEqual({"groups", "unique_people_count", "estimated_tokens", "estimate_note", "group_note"}, set(receipt))
        self.assertEqual({"pinned", "matched", "ambiguous"}, set(receipt["groups"]))
        self.assertEqual({"person_id", "name", "form", "estimated_tokens"},
                         set(receipt["groups"]["pinned"]["items"][0]))
        encoded = canonical(receipt)
        for private in ("DO_NOT_EXPOSE", "prepared_projection_not_delivery", "SUMMARY", "BODY", "version"):
            self.assertNotIn(private, encoded)
        self.assertIn("非供应商用量", receipt["estimate_note"])
        self.assertIn("不含分组回执和外层提示", receipt["estimate_note"])
        self.assertEqual("本轮匹配为补充，置顶分组保持", receipt["group_note"])

    def test_unversioned_projection_keeps_exact_old_titles_and_no_new_model_metadata(self):
        self.save({"name": "Iris", "understanding": "body", "summary": "pin", "pinned": True})
        new = self.project("Iris")
        old = legacy_projection(new)
        expected = canonical({"我眼中的人": old["details"]})
        self.assertEqual(expected, people_dynamic_text({"people_memory": old}))
        self.assertEqual(pinned_context_text({"people_memory": old}), pinned_context_text({"people_memory": new}))
        self.assertNotIn("人物分组回执", people_dynamic_text({"people_memory": old}))
        self.assertNotIn("groups", old["receipt"])
        self.assertNotIn("unique_people_count", old["receipt"])
        for marker in (None, False, "2", 2.0, 3):
            value = deepcopy(old); value["presentation_version"] = marker
            self.assertEqual(expected, people_dynamic_text({"people_memory": value}))

    def test_projection_is_read_only_and_unmatched_cards_stay_quiet(self):
        self.save({"name": "Iris", "understanding": "not automatically shown"})
        with sqlite3.connect(self.store.database) as c: before = list(c.iterdump())
        self.assertEqual({}, self.project("unrelated"))
        result = self.project("Iris")
        self.assertEqual(1, result["receipt"]["unique_people_count"])
        with sqlite3.connect(self.store.database) as c: self.assertEqual(before, list(c.iterdump()))

    def test_pin_only_receipt_stays_in_dynamic_when_self_frame_is_empty(self):
        self.save({"name": "Iris", "understanding": "PIN ONLY", "pinned": True})
        people = self.project()
        dynamic = {"people_memory": people}
        message = ModuleOneOnboardingStore._context_message(stable={}, dynamic=dynamic, compact=2)
        bundle = ModuleOneOnboardingStore._context_bundle(stable={}, dynamic=dynamic, message=message,
            layout={"contract": "stbrain-context-layout/2", "insertion_rule": "after-client-messages"},
            wake={key: "synthetic" for key in ("owner_id", "model_id", "host_id", "thread_id", "wake_id")},
            source_digest="synthetic", host_contract_digest="synthetic", compact=2)
        self.assertEqual(pinned_context_text(dynamic), bundle["stable_message"]["content"])
        self.assertNotIn("人物分组回执", bundle["stable_message"]["content"])
        self.assertEqual(1, json.loads(bundle["dynamic_message"]["content"])["人物分组回执"]["groups"]["pinned"]["count"])


class PeopleGroupFrozenSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ModuleOneOnboardingTests(methodName="runTest")
        self.f.setUp(); self.addCleanup(self.f.tearDown); self.f.bootstrap_live()
        self.identity = dict(owner_id=self.f.owner, model_id=self.f.model)

    def save(self, values, **kwargs):
        with authenticated_ordinary_operation(**self.identity, scope="people_memory"):
            return self.f.store.people_store.save(**self.identity, patch=values, onboarding=self.f.store, **kwargs)["item"]

    def prepare(self, event, query, layout):
        wake = self.f.store.issue_wake(**self.identity, host_id="synthetic-host", thread_id="synthetic-thread",
            source_kind="human_message", source_event_id=event)
        args = dict(**self.identity, wake_id=wake["wake_id"], wake_capability=wake["wake_capability"],
            source_digest=event, host_contract_digest="synthetic-host-contract", source_frame={"query_text": query})
        if layout is not None: args["context_layout_offer"] = layout
        return wake, args

    def test_real_legacy_snapshots_reopen_without_rewriting_hash_or_persisted_json(self):
        self.save({"name": "Iris", "understanding": "FULL ORIGINAL", "summary": "PIN ORIGINAL", "pinned": True})
        self.save({"name": "Sage", "understanding": "MATCH ORIGINAL"})
        layouts = [None, {"contract": "stbrain-context-layout/2", "insertion_rule": "after-client-messages"},
                   {"contract": "stbrain-context-layout/3", "insertion_rule": "within-current-human-data"}]
        for index, layout in enumerate(layouts):
            with self.subTest(layout=layout):
                wake, args = self.prepare(f"legacy-{index}", "Iris Sage", layout)
                original_project = self.f.store.people_store.project
                def old_project(*a, **kw): return legacy_projection(original_project(*a, **kw))
                with patch.object(self.f.store.people_store, "project", old_project), \
                     patch("runtime.onboarding.people_dynamic_text", legacy_dynamic_text):
                    before = self.f.store.build_pre_generation_context(**args)
                self.assertEqual("context_prepared", before["decision"])
                self.assertNotIn("人物分组回执", before["message"]["content"])
                self.assertNotIn("groups", before["people_projection_receipt"])
                with self.f.store._connect() as c:
                    saved = tuple(c.execute("SELECT * FROM brain_context_snapshots WHERE wake_id=?", (wake["wake_id"],)).fetchone())
                # Reconstruct the actual store, not a fake bundle or mocked prepare.
                reopened = ModuleOneOnboardingStore(self.f.database,
                    capability_secret=b"module-one-test-secret-32-bytes-minimum!!", wake_ttl_seconds=300,
                    edit_challenge_ttl_seconds=300)
                reused = reopened.build_pre_generation_context(**args)
                self.assertEqual("context_reused", reused["decision"])
                for key in ("context_hash", "message", "people_projection_receipt"):
                    self.assertEqual(before[key], reused[key])
                self.assertEqual(before.get("context_bundle"), reused.get("context_bundle"))
                with reopened._connect() as c:
                    self.assertEqual(saved, tuple(c.execute("SELECT * FROM brain_context_snapshots WHERE wake_id=?", (wake["wake_id"],)).fetchone()))

    def test_new_snapshot_reuses_frozen_groups_and_next_wake_changes_only_dynamic_receipt(self):
        self.save({"name": "Iris", "understanding": "PIN BODY", "summary": "STABLE PIN", "pinned": True})
        ordinary = self.save({"name": "Sage", "understanding": "OLD MATCH"})
        layout = {"contract": "stbrain-context-layout/2", "insertion_rule": "after-client-messages"}
        _, args = self.prepare("new-matching", "Sage", layout)
        before = self.f.store.build_pre_generation_context(**args)
        self.save({"understanding": "NEW MATCH"}, person_id=ordinary["person_id"])
        reused = self.f.store.build_pre_generation_context(**args)
        self.assertEqual("context_reused", reused["decision"])
        self.assertEqual(before["context_hash"], reused["context_hash"])
        self.assertEqual(before["context_bundle"], reused["context_bundle"])
        self.assertEqual(before["people_projection_receipt"], reused["people_projection_receipt"])
        _, next_args = self.prepare("new-no-match", "unrelated", layout)
        after = self.f.store.build_pre_generation_context(**next_args)
        self.assertEqual(before["context_bundle"]["stable_message"], after["context_bundle"]["stable_message"])
        self.assertEqual(1, before["people_projection_receipt"]["groups"]["matched"]["count"])
        self.assertEqual(0, after["people_projection_receipt"]["groups"]["matched"]["count"])
        self.assertNotEqual(before["context_bundle"]["dynamic_message"], after["context_bundle"]["dynamic_message"])


if __name__ == "__main__":
    unittest.main()
