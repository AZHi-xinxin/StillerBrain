"""One-character names require a mention; authored data and wakes stay intact."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from runtime import people_memory
from runtime.facet_selection import _occurs
from runtime.onboarding import ModuleOneOnboardingStore
from runtime.ordinary_access import authenticated_ordinary_operation
from tests import test_onboarding as fixtures


class ShortAliasProjectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = people_memory.PeopleMemoryStore(Path(directory.name) / "synthetic.db")
        self.identity = dict(owner_id="synthetic-owner", model_id="synthetic-model")

    def save(self, **values):
        with authenticated_ordinary_operation(**self.identity, scope="people_memory"):
            return self.store.save(**self.identity, patch=values)["item"]

    def project(self, query):
        with self.store._connect() as connection:
            return self.store.project(connection, **self.identity, query=query)

    def test_embedded_single_alias_does_not_expand_private_body(self):
        self.save(name="Synthetic Friend", aliases=["思"], understanding="UNMENTIONED BODY")
        queries = ["思考", "思路", "不可思议", "我在思考这个问题", "相思", "思思",
                   "思来了", "@思来了", "＠思来了", "@思考", "abc思", "思abc", "2思", "思42",
                   "Ａ思", "思４２", "é思", "思é", "思_", "_思", "思\u0301", "思\u200b", "\u200b思"]
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual({}, self.project(query))

    def test_separate_mentions_unicode_punctuation_and_spaces_expand_exact_body(self):
        body = " Authored body\nwith original spacing "
        item = self.save(name="Synthetic Friend", aliases=[" 思 "], understanding=body)
        queries = ["思", " 思 ", "\n思\n", "\t思\t", "思，你好", "提到「思」", "聊聊‘思’。",
                   "【思】", "（思）", "［思］", "“思”", "@思", "＠思 今天", "你好，@思！",
                   "\u3000思\u00a0", "\u2003思\u202f", "思考很久，终于提到“思”。"]
        for query in queries:
            with self.subTest(query=query):
                result = self.project(query)
                self.assertEqual([item["person_id"]], [x["person_id"] for x in result["details"]])
                self.assertEqual(body, result["details"][0]["understanding"])
                self.assertEqual(1, result["receipt"]["groups"]["matched"]["count"])

    def test_single_character_title_uses_same_rule_and_han_extensions_work(self):
        for name in ["思", "𠮷"]:
            with self.subTest(name=name):
                item = self.save(name=name, understanding="Exact named body")
                self.assertEqual({}, self.project(f"{name}来了"))
                result = self.project(f"「{name}」")
                self.assertEqual([item["person_id"]], [x["person_id"] for x in result["details"]])

    def test_long_names_and_latin_rules_are_not_shortened_or_reinterpreted(self):
        long_name = self.save(name="思远", aliases=["小思"], understanding="LONG BODY")
        latin = self.save(name="Synthetic Latin", aliases=["Bluebird"], understanding="LATIN BODY")
        self.assertEqual({}, self.project("思"))
        for query in ["今天和思远聊了聊", "小思来了"]:
            self.assertEqual([long_name["person_id"]], [x["person_id"] for x in self.project(query)["details"]])
        self.assertEqual({}, self.project("Bluebirdish"))
        self.assertEqual([latin["person_id"]], [x["person_id"] for x in self.project("ＢＬＵＥＢＩＲＤ")["details"]])

    def test_alias_collisions_and_generic_references_never_choose_a_person(self):
        self.save(name="Synthetic One", aliases=["思", "她"], understanding="ONE BODY")
        self.save(name="Synthetic Two", aliases=["思"], understanding="TWO BODY")
        self.assertEqual({}, self.project("思考"))
        result = self.project("思")
        self.assertEqual([], result["details"])
        self.assertEqual(2, len(result["ambiguous"][0]["candidates"]))
        generic = self.project("她来了")
        self.assertEqual([], generic["details"])
        self.assertEqual(1, len(generic["ambiguous"][0]["candidates"]))
        self.assertNotIn("ONE BODY", json.dumps(generic))

    def test_pinning_exact_lookup_and_persisted_rows_do_not_change(self):
        item = self.save(name="Synthetic Friend", aliases=["思"], understanding="FULL ORIGINAL",
                         summary="STABLE PIN", pinned=True)
        with self.store._connect() as connection:
            before = {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY person_id,version")]
                      for table in ("people_memory_cards", "people_memory_versions")}
        blocked, matched = self.project("思考"), self.project("思")
        self.assertEqual(blocked["pinned"], matched["pinned"])
        self.assertEqual([], blocked["details"])
        self.assertEqual("FULL ORIGINAL", matched["details"][0]["understanding"])
        self.assertEqual("FULL ORIGINAL", self.store.read(**self.identity, selector="思")["item"]["understanding_text"])
        self.assertEqual(item["person_id"], self.store.search(**self.identity, query="思")["items"][0]["person_id"])
        with self.store._connect() as connection:
            after = {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY person_id,version")]
                     for table in before}
        self.assertEqual(before, after)


class ShortAliasFrozenWakeTests(unittest.TestCase):
    def test_old_snapshot_reopens_unchanged_and_only_new_wakes_use_boundary_rule(self):
        f = fixtures.ModuleOneOnboardingTests(methodName="runTest")
        f.setUp(); self.addCleanup(f.tearDown); f.bootstrap_live()
        identity = dict(owner_id=f.owner, model_id=f.model)
        with authenticated_ordinary_operation(**identity, scope="people_memory"):
            f.store.people_store.save(**identity, onboarding=f.store,
                patch={"name": "Synthetic Friend", "aliases": ["思"], "understanding": "FULL ORIGINAL",
                       "summary": "STABLE PIN", "pinned": True})

        def arguments(event, query, layout):
            wake = f.store.issue_wake(**identity, host_id="synthetic-host", thread_id="synthetic-thread",
                                     source_kind="human_message", source_event_id=event)
            args = dict(**identity, wake_id=wake["wake_id"], wake_capability=wake["wake_capability"],
                        source_digest=event, host_contract_digest="synthetic-host-contract",
                        source_frame={"query_text": query})
            if layout is not None:
                args["context_layout_offer"] = layout
            return args

        layouts = [None, {"contract": "stbrain-context-layout/2", "insertion_rule": "after-client-messages"},
                   {"contract": "stbrain-context-layout/3", "insertion_rule": "within-current-human-data"}]
        for index, layout in enumerate(layouts):
            with self.subTest(layout=layout):
                args = arguments(f"old-{index}", "我在思考", layout)
                with patch.object(people_memory, "_person_reference_occurs", _occurs):
                    before = f.store.build_pre_generation_context(**args)
                self.assertEqual(1, before["people_projection_receipt"]["groups"]["matched"]["count"])
                with sqlite3.connect(f.database) as connection:
                    row = connection.execute("SELECT * FROM brain_context_snapshots WHERE wake_id=?", (args["wake_id"],)).fetchone()
                reopened = ModuleOneOnboardingStore(f.database,
                    capability_secret=b"module-one-test-secret-32-bytes-minimum!!", wake_ttl_seconds=300,
                    edit_challenge_ttl_seconds=300)
                reused = reopened.build_pre_generation_context(**args)
                self.assertEqual("context_reused", reused["decision"])
                for key in ("context_hash", "message", "context_bundle", "people_projection_receipt"):
                    self.assertEqual(before.get(key), reused.get(key))
                with sqlite3.connect(f.database) as connection:
                    self.assertEqual(row, connection.execute("SELECT * FROM brain_context_snapshots WHERE wake_id=?", (args["wake_id"],)).fetchone())
                blocked = reopened.build_pre_generation_context(**arguments(f"next-{index}", "我在思考", layout))
                explicit = reopened.build_pre_generation_context(**arguments(f"mention-{index}", "思，你好", layout))
                self.assertEqual(0, blocked["people_projection_receipt"]["groups"]["matched"]["count"])
                self.assertEqual(1, explicit["people_projection_receipt"]["groups"]["matched"]["count"])
                if layout is not None:
                    self.assertEqual(before["context_bundle"]["stable_message"], blocked["context_bundle"]["stable_message"])
                    self.assertEqual(before["context_bundle"]["stable_message"], explicit["context_bundle"]["stable_message"])


if __name__ == "__main__":
    unittest.main()
