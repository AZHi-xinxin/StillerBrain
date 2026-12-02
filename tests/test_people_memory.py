"""Synthetic people: persistent authorship, disambiguation and bound projection."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from runtime.people_memory import PeopleMemoryStore, PeopleMemoryError, PEOPLE_SCHEMA_OBJECTS, canonical
from runtime.ordinary_access import authenticated_ordinary_operation
from runtime.onboarding import ModuleOneOnboardingStore
from tests import test_onboarding as fixtures


class PeopleStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "synthetic.db"
        self.store = PeopleMemoryStore(self.db)
        self.identity = dict(owner_id="synthetic-owner", model_id="synthetic-model")

    def save(self, patch, **kwargs):
        with authenticated_ordinary_operation(**self.identity, scope="people_memory"):
            return self.store.save(**self.identity, patch=patch, **kwargs)

    def delete(self, **kwargs):
        with authenticated_ordinary_operation(**self.identity, scope="people_memory"):
            return self.store.delete(**self.identity, **kwargs)

    def project(self, query=""):
        with self.store._connect() as connection:
            return self.store.project(connection, **self.identity, query=query)

    def test_authentication_and_owner_isolation(self):
        with self.assertRaisesRegex(PeopleMemoryError, "authenticated_authoring"):
            self.store.save(**self.identity, patch={"name": "Iris", "understanding": "A synthetic friend"})
        with authenticated_ordinary_operation(owner_id="other", model_id="synthetic-model", scope="people_memory"):
            with self.assertRaisesRegex(PeopleMemoryError, "authenticated_authoring"):
                self.store.save(**self.identity, patch={"name": "Iris", "understanding": "A synthetic friend"})
        saved = self.save({"name": "Iris", "understanding": "A synthetic friend"})
        self.assertEqual("not_found", self.store.read(owner_id="other", model_id="synthetic-model", person_id=saved["item"]["person_id"])["decision"])

    def test_schema_only_adds_empty_people_objects_without_touching_old_rows(self):
        other = Path(self.temp.name) / "legacy.db"
        with sqlite3.connect(other) as c:
            c.execute("CREATE TABLE legacy(id INTEGER PRIMARY KEY, value TEXT)")
            c.execute("CREATE INDEX legacy_value ON legacy(value)")
            c.execute("INSERT INTO legacy VALUES(7,'synthetic unchanged')")
            before = c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name").fetchall()
        PeopleMemoryStore(other)
        with sqlite3.connect(other) as c:
            after = c.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name").fetchall()
            self.assertTrue(all(row in after for row in before))
            self.assertEqual([(7, "synthetic unchanged")], c.execute("SELECT * FROM legacy").fetchall())
            self.assertEqual(set(sum(PEOPLE_SCHEMA_OBJECTS.values(), [])), {row[1] for row in after if row not in before})
            for table in PEOPLE_SCHEMA_OBJECTS["tables"]:
                self.assertEqual(0, c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def test_partial_edit_rename_clear_aliases_and_versions_survive_restart(self):
        item = self.save({"name": "Iris", "understanding": {"my_view": "teacher", "uncertain": True},
                          "aliases": ["I"], "summary": "My teacher", "pinned": True})["item"]
        changed = self.save({"name": "Iris Renamed", "aliases": []}, person_id=item["person_id"])["item"]
        self.assertEqual(item["person_id"], changed["person_id"])
        self.assertEqual(2, changed["version"])
        self.assertEqual([], changed["aliases"])
        self.assertEqual("My teacher", changed["summary"])
        self.assertTrue(changed["pinned"])
        reread = PeopleMemoryStore(self.db).read(**self.identity, person_id=item["person_id"])
        self.assertEqual({"my_view": "teacher", "uncertain": True}, json.loads(reread["item"]["understanding_text"]))
        with sqlite3.connect(self.db) as c:
            self.assertEqual(2, c.execute("SELECT COUNT(*) FROM people_memory_versions").fetchone()[0])
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("DELETE FROM people_memory_versions")

    def test_same_name_not_merged_and_alias_collision_never_selects(self):
        a = self.save({"name": "Robin", "aliases": ["R"], "understanding": "first"})["item"]
        b = self.save({"name": "Robin", "aliases": ["R"], "understanding": "second"})["item"]
        self.assertNotEqual(a["person_id"], b["person_id"])
        result = self.store.read(**self.identity, selector="R")
        self.assertEqual("ambiguous", result["decision"])
        self.assertEqual(2, len(result["candidates"]))
        result = self.project("Robin and R")
        self.assertEqual([], result["details"])
        self.assertEqual(2, len(result["ambiguous"]))
        self.assertNotIn("first", json.dumps(result)); self.assertNotIn("second", json.dumps(result))
        self.assertEqual("ambiguous", self.delete(selector="Robin")["decision"])
        self.assertEqual(2, self.store.search(**self.identity)["page"]["total"])

    def test_pronouns_are_candidates_even_for_a_single_saved_alias(self):
        self.save({"name": "Synthetic Iris", "aliases": ["她"], "understanding": "not guessed"})
        result = self.project("她来了")
        self.assertEqual([], result["details"])
        self.assertEqual(1, len(result["ambiguous"][0]["candidates"]))
        self.assertEqual("ambiguous", self.store.read(**self.identity, selector="她")["decision"])

    def test_unmentioned_people_are_quiet_and_exact_alias_expands_full_text(self):
        body = "  Authored original\n" + "very long " * 2000
        self.save({"name": "Synthetic Iris", "aliases": ["Bluebird"], "understanding": body, "summary": "not always present"})
        self.assertEqual({}, self.project("unrelated scene"))
        result = self.project("Bluebird")
        self.assertEqual(body, result["details"][0]["understanding"])
        self.assertFalse(result["receipt"]["truncated_projection"])

    def test_pin_summary_every_round_and_full_body_fallback_has_receipt(self):
        self.save({"name": "Iris", "understanding": "complete understanding", "summary": "short authored view", "pinned": True})
        self.save({"name": "Sage", "understanding": "full fallback", "pinned": True})
        result = self.project()
        self.assertEqual({"short authored view", "full fallback"}, {x["recognition"] for x in result["pinned"]})
        self.assertEqual(2, len(result["receipt"]["items"]))
        self.assertEqual(1, result["receipt"]["summary_only_count"])
        self.assertEqual("prepared_projection_not_delivery", result["receipt"]["state"])
        self.assertGreater(result["receipt"]["estimated_tokens"], 0)

    def test_no_summary_body_pin_not_duplicated_on_match(self):
        self.save({"name": "Iris", "understanding": "full", "pinned": True})
        result = self.project("Iris")
        self.assertEqual(1, len(result["pinned"]))
        self.assertEqual([], result["details"])

    def test_paging_and_delete_retain_history_not_other_data(self):
        body = "合成😀\n" * 3000
        item = self.save({"name": "Iris", "understanding": body})["item"]
        pieces = []; offset = 0
        while True:
            page = self.store.read(**self.identity, person_id=item["person_id"], offset=offset, limit=37)
            pieces.append(page["item"]["understanding_text"])
            if not page["page"]["has_more"]: break
            offset = page["page"]["next_offset"]
        self.assertEqual(body, "".join(pieces))
        with sqlite3.connect(self.db) as c:
            c.execute("CREATE TABLE unrelated(value TEXT)"); c.execute("INSERT INTO unrelated VALUES ('keep')")
        self.assertEqual("deleted", self.delete(person_id=item["person_id"])["decision"])
        self.assertEqual("not_found", self.store.read(**self.identity, person_id=item["person_id"])["decision"])
        self.assertEqual({}, self.project("Iris"))
        with sqlite3.connect(self.db) as c:
            self.assertEqual("keep", c.execute("SELECT value FROM unrelated").fetchone()[0])
            self.assertEqual(2, c.execute("SELECT COUNT(*) FROM people_memory_versions").fetchone()[0])

    def test_version_and_current_are_one_transaction(self):
        with sqlite3.connect(self.db) as c:
            c.execute("CREATE TRIGGER fail_people BEFORE INSERT ON people_memory_cards BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.save({"name": "Iris", "understanding": "transaction"})
        with sqlite3.connect(self.db) as c:
            self.assertEqual(0, c.execute("SELECT COUNT(*) FROM people_memory_versions").fetchone()[0])

    def test_ordinary_password_text_is_authored_content(self):
        body = "密码：author-chosen-text; API key: sk-ordinary-authored-example"
        item = self.save({"name": "Iris", "understanding": body})["item"]
        self.assertEqual(body, self.store.read(**self.identity, person_id=item["person_id"])["item"]["understanding_text"])

    def test_text_and_extra_are_separate_original_values_on_read_and_projection(self):
        body = '  正文\r\n"quoted" \\ path\n😀  '
        for extra in [{"remark": "附注\n新行", "enabled": False, "missing": None}, False, 0, [], {}, "extra text"]:
            with self.subTest(extra=extra):
                item = self.save({"name": "Extra Person", "understanding": body, "extra": extra})["item"]
                read = self.store.read(**self.identity, person_id=item["person_id"])
                self.assertEqual(body, read["item"]["understanding_text"])
                self.assertEqual("text", read["item"]["understanding_format"])
                self.assertEqual(extra, json.loads(read["item"]["extra_text"]))
                self.assertEqual("json", read["item"]["extra_format"])
                self.assertTrue(read["page"]["complete"])
                self.save({"pinned": True}, person_id=item["person_id"])
                projected = next(x for x in self.project()["pinned"] if x["person_id"] == item["person_id"])
                self.assertEqual(body, projected["recognition"])
                self.assertEqual(extra, projected["extra"])

    def test_sequential_body_extra_paging_is_bounded_and_lossless(self):
        body = "合成😀\r\n  " * 19
        extra = {"nested": ["附注😀\n" * 173, False, None, {"key": "value"}]}
        item = self.save({"name": "Paged Extra", "understanding": body, "extra": extra})["item"]
        with sqlite3.connect(self.db) as c:
            before = list(c.iterdump())
        for limit in [1, 17, len(body) - 1, len(body), len(body) + 1, 100000]:
            with self.subTest(limit=limit):
                parts, extra_parts, offset = [], [], 0
                while True:
                    result = self.store.read(**self.identity, person_id=item["person_id"], offset=offset, limit=limit)
                    part, extra_part = result["item"]["understanding_text"], result["item"]["extra_text"]
                    parts.append(part); extra_parts.append(extra_part)
                    self.assertLessEqual(len(part) + len(extra_part), limit)
                    self.assertEqual(len(body) + len(canonical(extra)), result["page"]["total_characters"])
                    if not result["page"]["has_more"]: break
                    self.assertGreater(result["page"]["next_offset"], offset)
                    offset = result["page"]["next_offset"]
                self.assertEqual(body, "".join(parts))
                self.assertEqual(extra, json.loads("".join(extra_parts)))
        with sqlite3.connect(self.db) as c:
            self.assertEqual(before, list(c.iterdump()))

    def test_json_understanding_stays_json_and_extra_is_not_nested_string(self):
        body = {"my_view": "合成认识", "nested": [False, 0, None, {"a": "b"}]}
        extra = {"remark": "separate"}
        item = self.save({"name": "JSON Person", "understanding": body, "extra": extra})["item"]
        result = self.store.read(**self.identity, person_id=item["person_id"])
        self.assertEqual("json", result["item"]["understanding_format"])
        self.assertEqual(body, json.loads(result["item"]["understanding_text"]))
        self.assertEqual(extra, json.loads(result["item"]["extra_text"]))
        view = self.project("JSON Person")["details"][0]
        self.assertEqual(body, view["understanding"])
        self.assertEqual(extra, view["extra"])
        self.assertNotIsInstance(view["understanding"], str)

    def test_existing_extra_card_is_read_without_any_data_or_version_migration(self):
        content = {"name": "Legacy Extra", "understanding": " 原保存正文\n保留 ", "aliases": [],
                   "summary": None, "pinned": True, "extra": {"notes": ["old", False, None]}}
        encoded = json.dumps(content, ensure_ascii=False, separators=(", ", ": "))
        with sqlite3.connect(self.db) as c:
            c.execute("INSERT INTO people_memory_cards VALUES (?,?,?,?,?,0,?,?)",
                      (*self.identity.values(), "legacy-person", 7, encoded, "old-created", "old-updated"))
            c.execute("INSERT INTO people_memory_versions VALUES (?,?,?,?,?,?,?,?)",
                      (*self.identity.values(), "legacy-person", 7, encoded, "update", "old-wake", "old-updated"))
            before = list(c.iterdump())
        result = self.store.read(**self.identity, person_id="legacy-person")
        self.assertEqual(content["understanding"], result["item"]["understanding_text"])
        self.assertEqual(content["extra"], json.loads(result["item"]["extra_text"]))
        self.assertEqual(7, result["item"]["version"])
        view = self.project()["pinned"][0]
        self.assertEqual(content["understanding"], view["recognition"])
        self.assertEqual(content["extra"], view["extra"])
        with sqlite3.connect(self.db) as c:
            self.assertEqual(before, list(c.iterdump()))

    def test_summary_only_pin_does_not_inject_extra_until_explicit_name_hit(self):
        self.save({"name": "Pinned Extra", "understanding": "full body", "summary": "stable summary",
                   "pinned": True, "extra": {"detail": "extra body"}})
        ordinary = self.project("unrelated")
        matched = self.project("Pinned Extra")
        self.assertEqual(ordinary["pinned"], matched["pinned"])
        self.assertNotIn("extra", ordinary["pinned"][0])
        self.assertEqual([], ordinary["details"])
        self.assertEqual("full body", matched["details"][0]["understanding"])
        self.assertEqual({"detail": "extra body"}, matched["details"][0]["extra"])

    def test_null_extra_remains_absent_and_no_extra_read_shape_is_unchanged(self):
        item = self.save({"name": "Null Extra", "understanding": "body", "extra": None})["item"]
        result = self.store.read(**self.identity, person_id=item["person_id"], offset=1, limit=2)
        self.assertEqual({**item, "understanding_text": "od", "understanding_format": "text"}, result["item"])
        self.assertEqual({"offset": 1, "limit": 2, "total_characters": 4, "has_more": True,
                          "complete": False, "next_offset": 3}, result["page"])
        self.assertEqual({"person_id": item["person_id"], "name": "Null Extra", "understanding": "body"},
                         self.project("Null Extra")["details"][0])


class PeopleProjectionTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ModuleOneOnboardingTests(methodName="runTest")
        self.f.setUp(); self.addCleanup(self.f.tearDown)
        self.f.bootstrap_live()
        self.identity = dict(owner_id=self.f.owner, model_id=self.f.model)

    def save(self, values, **kwargs):
        with authenticated_ordinary_operation(**self.identity, scope="people_memory"):
            return self.f.store.people_store.save(**self.identity, patch=values, onboarding=self.f.store, **kwargs)

    def prepare(self, event, query="unrelated", layout=None):
        wake = self.f.store.issue_wake(**self.identity, host_id="synthetic-host", thread_id="synthetic-thread",
            source_kind="human_message", source_event_id=event)
        args = dict(**self.identity, wake_id=wake["wake_id"], wake_capability=wake["wake_capability"],
                    source_digest=event, host_contract_digest="synthetic-host-contract", source_frame={"query_text": query})
        if layout is not None: args["context_layout_offer"] = layout
        return wake, args, self.f.store.build_pre_generation_context(**args)

    def test_pinned_stable_tail_and_dynamic_details_have_only_group_receipt(self):
        self.save({"name": "Iris", "understanding": "IRIS FULL BODY", "summary": "IRIS PIN", "pinned": True})
        _, _, result = self.prepare("people-layout", "Iris", {"contract": "stbrain-context-layout/2", "insertion_rule": "after-client-messages"})
        bundle = result["context_bundle"]
        self.assertIn("IRIS PIN", bundle["stable_message"]["content"])
        self.assertNotIn("IRIS FULL BODY", bundle["stable_message"]["content"])
        self.assertIn("IRIS FULL BODY", bundle["dynamic_message"]["content"])
        for field in ("updated_at", "prepared_projection_not_delivery"):
            self.assertNotIn(field, result["message"]["content"])
        self.assertNotIn("estimated_tokens", bundle["stable_message"]["content"])
        self.assertIn("人物分组回执", bundle["dynamic_message"]["content"])
        self.assertIn("本轮匹配的人物（补充）", bundle["dynamic_message"]["content"])
        self.assertEqual(1, len(result["people_projection_receipt"]["items"]))

    def test_same_wake_reuses_snapshot_after_edit_next_wake_reads_new_version(self):
        item = self.save({"name": "Iris", "understanding": "before", "summary": "old pin", "pinned": True})["item"]
        wake, args, before = self.prepare("people-snapshot")
        self.save({"summary": "new pin"}, person_id=item["person_id"])
        again = self.f.store.build_pre_generation_context(**args)
        self.assertEqual("context_reused", again["decision"])
        self.assertEqual(before["message"], again["message"])
        self.assertEqual(before["context_hash"], again["context_hash"])
        _, _, after = self.prepare("people-next")
        self.assertIn("new pin", after["message"]["content"])
        self.assertNotIn("old pin", after["message"]["content"])

    def test_same_summary_stable_bytes_ignore_body_edit_version_timestamp_and_query(self):
        item = self.save({"name": "Iris", "understanding": "body one", "summary": "stable pin", "pinned": True})["item"]
        layout = {"contract": "stbrain-context-layout/3", "insertion_rule": "within-current-human-data"}
        _, _, before = self.prepare("people-cache-one", "Iris", layout)
        self.save({"understanding": "body two"}, person_id=item["person_id"])
        _, _, after = self.prepare("people-cache-two", "unrelated", layout)
        self.assertEqual(before["context_bundle"]["stable_message"], after["context_bundle"]["stable_message"])

    def test_empty_people_store_keeps_existing_projection_bytes(self):
        _, _, result = self.prepare("people-empty")
        dynamic = self.f.diagnostic_context(result)
        self.assertNotIn("people_memory", dynamic)
        self.assertNotIn("people_projection_receipt", result)
        stable = {"custom": "authored", "facets": {}}
        self.assertEqual({"role": "system", "content": '{"custom":"authored","facets":{}}'},
            ModuleOneOnboardingStore._context_message(stable=stable, dynamic={}, compact=2))

    def test_people_pause_preserves_storage_and_explicit_read(self):
        item = self.save({"name": "Iris", "understanding": "full", "summary": "PAUSABLE PIN", "pinned": True})["item"]
        self.prepare("people-before-pause")
        # Synthetic persisted mechanism state: no real person or production switch.
        with sqlite3.connect(self.f.database) as connection:
            connection.execute("UPDATE injection_control_state SET mode='paused' WHERE owner_id=? AND model_id=? AND scope='people_memory'",
                               (self.f.owner, self.f.model))
        _, _, result = self.prepare("people-after-pause", "Iris")
        self.assertNotIn("PAUSABLE PIN", result["message"]["content"])
        self.assertNotIn("people_projection_receipt", result)
        self.assertEqual("read", self.f.store.people_store.read(**self.identity, person_id=item["person_id"])["decision"])

    def test_all_self_fields_survive_matching_person_namespace(self):
        stable = {"people_memory": "AUTHOR ORIGINAL", "我眼中的人": "OTHER AUTHOR ORIGINAL"}
        raw = {"people_memory": {"pinned": [{"name": "Iris", "recognition": "pin"}], "details": [{"name": "Iris", "understanding": "full"}]}}
        message = ModuleOneOnboardingStore._context_message(stable=stable, dynamic=raw, compact=2)
        self.assertIn("AUTHOR ORIGINAL", message["content"])
        self.assertIn("OTHER AUTHOR ORIGINAL", message["content"])
        self.assertIn("full", message["content"])
