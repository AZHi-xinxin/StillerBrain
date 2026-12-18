"""Synthetic-only star captions. Exercise the real store DDL and v1 authorizer."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from runtime.atlas_device_grants import valid_summary_line
from runtime.atlas_line import _extract, read_line
from runtime.atlas_metadata import AtlasMetadataReader, AtlasScope, MAX_STARS, _opaque
from runtime.injection_control import InjectionControlStore
from runtime.tool_guidance import ToolGuidanceStore
from tests.test_atlas_metadata import create_runtime_database, insert_synthetic, STAMP

OWNER, MODEL = "synthetic-owner", "synthetic-model"
LINE = "初雪过后，小城多了一份家的温度。"
BODY = "合成正文里的另一段叙述，记录着冬天的故事。"
POLICY = dict(sensitivity="private", context_policy="normal", recall_mode="normal",
              default_decision="background_reference", disclosure="bounded_excerpt",
              explicit_request_override="allow_after_confirmation")


def packed(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return raw, sha256(raw.encode()).hexdigest()


class AtlasLineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = Path(temp.name) / "synthetic.sqlite"
        self.scope = AtlasScope(db, OWNER, MODEL, b"k" * 32)
        create_runtime_database(db)
        ToolGuidanceStore(db)
        self.db = sqlite3.connect(db)
        self.addCleanup(self.db.close)

    def emotion(self, key="e", **changes):
        values = {**POLICY, "lifecycle": "active", "allow_contexts_json": "[]",
                  "deny_contexts_json": "[]", "summary": LINE, "original_text": BODY, **changes}
        insert_synthetic(self.db, "emotion_memories", memory_id=key, **values)

    def learning(self, key="l", **changes):
        raw, digest = packed(dict(POLICY, allow_contexts=[], deny_contexts=[], lifecycle="active",
            title="这是一段标题", summary=LINE, current_understanding=BODY, epistemic_status="observed",
            claim_review={"status": "ordinary"}) | changes)
        insert_synthetic(self.db, "learning_items", learning_id=key, lifecycle="active",
                         current_json=raw, current_hash=digest)

    def planning(self, key="p", **changes):
        insert_synthetic(self.db, "planning_items", plan_id=key, recall_lifecycle="active", current_version=2)
        for version, data in enumerate([{"summary": "旧版内容"}, changes], 1):
            raw, digest = packed({"original_text": BODY, "summary": LINE, "reminder": "这是另一条提醒", **data})
            self.db.execute("INSERT INTO planning_versions VALUES(?,?,NULL,?,?,?,?,?)",
                            (key, version, raw, digest, "reason", "wake", STAMP))
        self.event(key, "created")

    def event(self, key, kind):
        self.db.execute("INSERT INTO planning_events (event_id,owner_id,model_id,plan_id,event_type,"
                        "reason,evidence_json,wake_id,wake_seq,event_hash,created_at) VALUES (?,?,?,?,?,"
                        "'private','[]','wake',1,'hash',?)", (key + kind, OWNER, MODEL, key, kind, STAMP))

    def tool(self, key="t", **changes):
        insert_synthetic(self.db, "tool_cards", card_id=key, canonical_tool_name=key,
                         lifecycle="active", current_version=1)
        content = dict(lifecycle="active", reminder=LINE, purpose=BODY,
                       auto_recall_mode="normal", expires_at=None) | changes
        if content.get("reminder") is None:
            del content["reminder"]
        raw, digest = packed(content)
        fields = {row[1]: 1 if row[2] == "INTEGER" else "synthetic"
                  for row in self.db.execute("PRAGMA table_info(tool_card_versions)") if row[3] or row[5]}
        fields.update(version_id=key, card_id=key, version=1, capability_class="READ",
                      risk_level="low", confirmation_policy="never", completion_rule="result",
                      auto_recall_mode=content["auto_recall_mode"], source_type="ai",
                      linked_tool_refs_json="[]", related_refs_json="[]", content_json=raw, content_hash=digest)
        self.db.execute(f"INSERT INTO tool_card_versions({','.join(fields)}) VALUES("
                        f"{','.join('?' for _ in fields)})", tuple(fields.values()))

    def read(self, module="emotion", identity="e"):
        self.db.commit()
        return read_line(self.scope, _opaque(self.scope, module, identity))

    def test_all_current_types_and_v1_unchanged(self):
        self.emotion()
        self.learning()
        self.planning()
        self.tool()
        self.db.commit()
        before = list(self.db.iterdump())
        graph = json.loads(AtlasMetadataReader(self.scope).read())
        self.assertEqual(4, len(graph["stars"]))
        for star in graph["stars"]:
            self.assertEqual({"type", "id", "storedAt"}, set(star))
            self.assertEqual(LINE, read_line(self.scope, star["id"]))
        self.assertEqual(before, list(self.db.iterdump()))

    def test_scope_lifecycle_and_raw_ids(self):
        self.emotion()
        self.emotion("foreign", owner_id="other")
        self.emotion("model", model_id="other")
        self.emotion("archived", lifecycle="archived")
        self.emotion("isolated", lifecycle="quarantined")
        self.db.commit()
        for key in ("foreign", "model", "archived", "isolated", "missing"):
            self.assertIsNone(self.read("emotion", key))
        for key in ("e", 42, None, "0"*64, _opaque(replace(self.scope, id_key=b"x"*32), "emotion", "e")):
            self.assertIsNone(read_line(self.scope, key))

    def test_v1_membership_cap(self):
        self.emotion()
        for i in range(MAX_STARS):
            self.emotion(f"more{i}", created_at="2026-10-01T00:00:00Z")
        self.assertIsNone(self.read())
        self.assertEqual(LINE, self.read("emotion", "more0"))

    def test_visible_stars_are_independent_of_chat_recall_preferences(self):
        for i, patch in enumerate((
            {"sensitivity": "intimate"}, {"sensitivity": "restricted"},
            {"context_policy": "ask_first"}, {"context_policy": "neutral_hint"},
            {"context_policy": "never_auto"}, {"default_decision": "defer"},
            {"recall_mode": "never"}, {"explicit_request_override": "never"},
        )):
            with self.subTest(patch=patch):
                key = str(i)
                self.emotion(key, **patch)
                self.learning(key, **patch)
                self.assertEqual(LINE, self.read("emotion", key))
                self.assertEqual(LINE, self.read("learning", key))
        self.emotion(allow_contexts_json='["home"]')
        self.assertEqual(LINE, self.read())
        self.learning(deny_contexts=["phone"], claim_review={"status": "challenged"},
                      epistemic_status="reported", confidence=15)
        self.assertEqual(LINE, self.read("learning", "l"))

    def test_visible_paused_plans_and_expired_tools(self):
        self.planning()
        self.event("p", "pause")
        self.tool(auto_recall_mode="never_auto", expires_at="2000-01-01T00:00:00Z")
        self.assertEqual(LINE, self.read("planning", "p"))
        self.assertEqual(LINE, self.read("tool-card", "t"))

    def test_injection_controls_only_affect_model_injection(self):
        controls = InjectionControlStore(self.scope.database)
        controls.ensure_state(owner_id=OWNER, model_id=MODEL)
        self.emotion()
        self.db.execute("UPDATE injection_control_state SET mode='paused' WHERE scope='emotional_memory'")
        self.assertEqual(LINE, self.read())
        self.db.execute("UPDATE injection_control_state SET mode='enabled'")
        self.db.execute("UPDATE injection_control_state SET mode='hard_off' WHERE scope='global'")
        self.assertEqual(LINE, self.read())

    def test_each_type_uses_first_sentence_from_its_current_record(self):
        self.emotion(summary="", original_text="窗外下雪了。傍晚停了。")
        self.learning(summary=None, current_understanding="学会了用光！明天再练。")
        self.planning(summary="  ", original_text="周六去滑雪吗？记得买票。")
        self.tool(reminder=None, purpose="用来查询天气。需要提供城市。")
        self.db.commit()
        before = list(self.db.iterdump())
        for module, key, expected in (
            ("emotion", "e", "窗外下雪了。…"),
            ("learning", "l", "学会了用光！…"),
            ("planning", "p", "周六去滑雪吗？…"),
            ("tool-card", "t", "用来查询天气。…"),
        ):
            with self.subTest(module=module):
                self.assertEqual(expected, self.read(module, key))
        self.assertEqual(before, list(self.db.iterdump()))

    def test_current_version_integrity_still_applies_to_fallback(self):
        self.learning(summary=None)
        self.planning(summary="")
        self.tool(reminder=None)
        self.db.execute("UPDATE learning_items SET current_hash='mismatch'")
        self.db.execute("UPDATE planning_versions SET content_hash='mismatch' WHERE version=2")
        self.db.execute("UPDATE tool_card_versions SET content_hash='mismatch'")
        for module, key in (("learning", "l"), ("planning", "p"), ("tool-card", "t")):
            with self.subTest(module=module):
                self.assertIsNone(self.read(module, key))

    def test_first_sentence_keeps_closing_quotes_and_ellipsis(self):
        for body, expected in (
            ("她说：“下雪啦！”雪还在下。", "她说：“下雪啦！”…"),
            ("First snow. Second sentence.", "First snow.…"),
            ("今晚的雪很美", "今晚的雪很美…"),
            ("今晚的雪很美…", "今晚的雪很美…"),
            ("你好!好久不见。", "你好!…"),
            ("下雪了吗?雪停了。", "下雪了吗?…"),
            ("今天 3.14。又下雪了。", "今天 3.14。…"),
            ("出发\n下一站", "出发…"),
            ("桃" * 58, "桃" * 57 + "…"),
            ("桃" * 39 + "，" + "雪" * 30, "桃" * 39 + "，" + "雪" * 17 + "…"),
        ):
            with self.subTest(body=body):
                self.assertEqual(expected, _extract(None, body))

    def test_automatic_body_preview_uses_original_first_sentence(self):
        for body in ("星星亮了。天黑了。", "星星亮了。" + "月" * 220):
            self.assertEqual("星星亮了。…", _extract(body[:200], body))

    def test_authored_overlap_and_punctuation_are_preserved(self):
        for caption in ("合成正文里的另一段叙述，后来有了新的结尾。", "周六/周日去看海。",
                        "她叫那天「初雪日」。", "[提醒] 邮箱是 snow@example.test。",
                        "记录里的原话是“明天见”。", "https://example.test/atlas/12",
                        "这是第 1234567890 次模拟。", "关键词包括密码、地址、联系人。"):
            with self.subTest(caption=caption):
                self.assertEqual(caption, _extract(caption, BODY))

    def test_literal_prefix_and_unusual_punctuation_are_shareable(self):
        for value in ("代码里用到 orb_atlas_ 前缀。", "【记录】“第一回”/第二回。", "☆", "🌠"):
            self.assertEqual(value, _extract(value, BODY))
            self.assertTrue(valid_summary_line(value))

    def test_caption_is_one_complete_short_sentence(self):
        long = "路上的雪还没完全融化" * 9
        self.assertEqual(LINE, _extract(long + "。\n" + LINE + "后来又下雪了。", BODY))
        self.assertEqual("我们决定一起去看天边的日落。", _extract(long + "，我们决定一起去看天边的日落。", BODY))
        self.assertEqual(LINE, _extract(long + "\n" + LINE, BODY))
        self.assertEqual("星" * 58, _extract("星" * 58, BODY))
        self.assertEqual("Two friends watched the evening snow fall.",
                         _extract("Two friends watched the evening snow fall.", BODY))

    def test_overlong_unbroken_text_always_fits_one_line(self):
        for text in ("星" * 59, "🌙" * 200, "雪" * 64000):
            for caption in (_extract(text, BODY), _extract(None, text + "。明天见。")):
                self.assertEqual(text[:57] + "…", caption)
                self.assertTrue(valid_summary_line(caption))

    def test_single_line_transport_with_angle_brackets_and_line_breaks(self):
        self.assertEqual("版本 ＜3.0＞ 已上线。", _extract("版本 <3.0> 已上线。", BODY))
        for summary in ("星期六\r\n星期天", "星\t海", "夜\u2028晚", "白\u202e雪"):
            with self.subTest(summary=summary):
                line = _extract(summary, BODY)
                self.assertTrue(line)
                self.assertTrue(valid_summary_line(line))


if __name__ == "__main__":
    unittest.main()
