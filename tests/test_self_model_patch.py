"""Synthetic module-one JSON edits; no model, database or authored private text."""
from copy import deepcopy
import json
import unittest

from runtime.self_model_patch import SelfModelPatchError, apply_self_model_patch
from runtime.self_content import parts as self_parts, stable_view
from runtime.facet_recall import facet_body, select_facets


def pair(definition, thought="old thought", **extra):
    return {"$st_entry": "thought_definition/v1", "definition": definition,
            "thought": thought, **extra}


class SelfModelPatchTests(unittest.TestCase):
    def failure(self, content, operations, code, index=0):
        before, before_operations = deepcopy(content), deepcopy(operations)
        with self.assertRaises(SelfModelPatchError) as raised:
            apply_self_model_patch(content, operations)
        self.assertEqual(code, raised.exception.code)
        self.assertEqual(index, raised.exception.operation_index)
        self.assertEqual(code, str(raised.exception))
        self.assertEqual(before, content)
        self.assertEqual(before_operations, operations)

    def test_object_add_replace_remove_preserve_all_unmentioned_content(self):
        original = {"arbitrary中文": {"keep": [None, False, {"x": 4}], "edit": "old"}, "remove": 8}
        before = deepcopy(original)
        value, changes = apply_self_model_patch(original, [
            {"op": "add", "path": "/arbitrary中文/new", "value": {"any": [0, "😀"]}},
            {"op": "replace", "path": "/arbitrary中文/edit", "value": "new"},
            {"op": "remove", "path": "/remove"},
        ])
        self.assertEqual({"arbitrary中文": {"keep": before["arbitrary中文"]["keep"],
                                        "edit": "new", "new": {"any": [0, "😀"]}}}, value)
        self.assertEqual(before, original)
        self.assertEqual(["/arbitrary中文/new", "/arbitrary中文/edit", "/remove"], [c["path"] for c in changes])
        self.assertNotIn("keep", json.dumps(changes, ensure_ascii=False))

    def test_pointer_escaping_empty_keys_and_numeric_object_keys_are_exact(self):
        original = {"a/b": {"m~n": {"": {"01": "old", "1": "keep"}}}, "": "root-empty-key"}
        value, _ = apply_self_model_patch(original, [
            {"op": "replace", "path": "/a~1b/m~0n//01", "value": "new"},
            {"op": "replace", "path": "/", "value": "new-empty-key"},
        ])
        self.assertEqual({"01": "new", "1": "keep"}, value["a/b"]["m~n"][""])
        self.assertEqual("new-empty-key", value[""])
        for pointer in ["not/a/pointer", "/bad~", "/bad~2", 1]:
            self.failure(original, [{"op": "replace", "path": pointer, "value": 1}],
                         "invalid_patch_path" if not isinstance(pointer, str) or not pointer.startswith("/")
                         else "invalid_patch_path_escape")

    def test_array_batch_indices_follow_the_working_copy_and_keep_order(self):
        original = {"entries": ["A", "B", "C"]}
        value, changes = apply_self_model_patch(original, [
            {"op": "insert", "path": "/entries", "index": 1, "value": "X"},
            {"op": "replace", "path": "/entries/2", "value": "B2"},
            {"op": "remove", "path": "/entries/0"},
            {"op": "insert", "path": "/entries", "index": 3, "value": "END"},
        ])
        self.assertEqual(["X", "B2", "C", "END"], value["entries"])
        self.assertEqual(["A", "B", "C"], original["entries"])
        self.assertEqual(["/entries/1", "/entries/2", "/entries/0", "/entries/3"], [c["path"] for c in changes])
        self.assertEqual("B", changes[1]["before"])

    def test_top_level_list_and_json_root_replace_accept_arbitrary_json(self):
        value, _ = apply_self_model_patch([], [{"op": "insert", "path": "", "index": 0, "value": "first"}])
        self.assertEqual(["first"], value)
        for replacement in [None, False, 0, 2.5, "text", [], {"free": [1]}]:
            value, _ = apply_self_model_patch("old root", [{"op": "replace", "path": "", "value": replacement}])
            self.assertEqual(replacement, value)
        self.failure({}, [{"op": "remove", "path": ""}], "cannot_remove_json_root")

    def test_invalid_array_indices_and_add_do_not_coerce_or_extend(self):
        for token in ["01", "-1", "-", "1.0", "١", "true"]:
            self.failure(["A"], [{"op": "replace", "path": "/" + token, "value": "X"}], "invalid_array_index")
        for token in ["1", "300"]:
            self.failure(["A"], [{"op": "remove", "path": "/" + token}], "array_index_out_of_range")
        for index in [-1, 2, True, 1.0, "0"]:
            self.failure(["A"], [{"op": "insert", "path": "", "index": index, "value": "X"}], "insert_index_out_of_range")
        self.failure(["A"], [{"op": "add", "path": "/0", "value": "X"}], "add_requires_object_parent")

    def test_missing_paths_and_wrong_types_do_not_invent_fields_or_containers(self):
        self.failure({}, [{"op": "add", "path": "/absent/child", "value": 1}], "patch_path_not_found")
        self.failure({"x": "text"}, [{"op": "add", "path": "/x/child", "value": 1}], "add_requires_object_parent")
        self.failure({"x": "text"}, [{"op": "replace", "path": "/x/child", "value": 1}], "patch_parent_not_container")
        self.failure({"x": 1}, [{"op": "add", "path": "/x", "value": 2}], "patch_target_already_exists")
        self.failure({}, [{"op": "replace", "path": "/missing", "value": 1}], "patch_path_not_found")
        self.failure({}, [{"op": "insert", "path": "", "index": 0, "value": 1}], "insert_requires_array")

    def test_later_failure_is_atomic_even_after_nested_insert_and_thought_update(self):
        original = {"list": ["A", pair({"free": [False, None]}, extra="keep")], "unrelated": {"x": 3}}
        self.failure(original, [
            {"op": "insert", "path": "/list", "index": 0, "value": "new"},
            {"op": "set_thought", "path": "/list/2", "value": ["new thought"]},
            {"op": "remove", "path": "/not-here"},
        ], "patch_path_not_found", 2)

    def test_unicode_root_string_replacement_insertion_and_deletion_are_exact(self):
        original = "甲😀乙\n丙"
        value, changes = apply_self_model_patch(original, [
            {"op": "text_replace", "path": "", "old": "😀", "new": "😀新"},
            {"op": "text_replace", "path": "", "old": "\n", "new": ""},
            {"op": "text_replace", "path": "", "old": "乙", "new": "改"},
        ])
        self.assertEqual("甲😀新改丙", value)
        self.assertEqual("甲😀乙\n丙", original)
        self.assertEqual({"start": 1, "end": 2}, changes[0]["text_span"])
        self.assertEqual("😀", changes[0]["before"])
        self.assertEqual("😀新", changes[0]["after"])
        self.assertNotIn(original, json.dumps(changes, ensure_ascii=False))

    def test_text_replacement_requires_one_match_including_overlapping_matches(self):
        self.failure("two two", [{"op": "text_replace", "path": "", "old": "two", "new": "x"}], "text_replace_ambiguous")
        self.failure("aaa", [{"op": "text_replace", "path": "", "old": "aa", "new": "x"}], "text_replace_ambiguous")
        self.failure("text", [{"op": "text_replace", "path": "", "old": "missing", "new": "x"}], "text_replace_not_found")
        self.failure("text", [{"op": "text_replace", "path": "", "old": "", "new": "x"}], "invalid_text_replace_arguments")
        self.failure({"v": 123}, [{"op": "text_replace", "path": "/v", "old": "1", "new": "x"}], "text_replace_requires_string")

    def test_set_thought_wraps_plain_entry_without_rewriting_definition(self):
        for original in ["原条目\n😀", {"free": [1, False, {"thought": "ordinary field"}]}, [None, "old"], None]:
            before = deepcopy(original)
            value, changes = apply_self_model_patch(original, [{"op": "set_thought", "path": "", "value": {"any": [False, 0]}}])
            self.assertEqual(before, value["definition"])
            self.assertEqual(before, original)
            self.assertEqual("thought_definition/v1", value["$st_entry"])
            self.assertTrue(changes[0]["definition_unchanged"])
            self.assertTrue(changes[0]["wrapped_definition"])
            self.assertFalse(changes[0]["before_exists"])
            self.assertEqual({"any": [False, 0]}, changes[0]["after"])
            self.assertNotIn("definition", changes[0])

    def test_existing_pair_thought_update_and_removal_preserve_definition_and_extras(self):
        original = pair({"text": "unchanged", "n": False}, extra={"a": [1]}, facets="nested author key")
        updated, changes = apply_self_model_patch(original, [{"op": "set_thought", "path": "", "value": ""}])
        self.assertEqual({**original, "thought": ""}, updated)
        self.assertFalse(changes[0]["wrapped_definition"])
        removed, changes = apply_self_model_patch(updated, [{"op": "remove_thought", "path": ""}])
        self.assertEqual({k: v for k, v in original.items() if k != "thought"}, removed)
        self.assertEqual("", changes[0]["before"])
        self.assertFalse(changes[0]["after_exists"])
        unchanged, changes = apply_self_model_patch(removed, [{"op": "remove_thought", "path": ""}])
        self.assertEqual(removed, unchanged)
        self.assertEqual([], changes)

    def test_root_framework_wrapper_keeps_facet_routing_and_can_restore_original_values(self):
        original = {"schema_version": "custom", "anchor_references": [{"memory_ref": "synthetic-ref"}],
                    "facet_recall": {"semantic_enabled": False, "match_body": False},
                    "boot_anchor": {"name": "synthetic"}, "custom": [False, {"text": "author value"}],
                    "active_identity_capsule": {"free": "identity body"},
                    "facets": {"selected": {"text": "SELECTED FULL", "summary": "selected summary"},
                               "quiet": {"text": "UNSELECTED FULL", "summary": "quiet summary"}}}
        before = deepcopy(original)
        wrapped, changes = apply_self_model_patch(original, [{"op": "set_thought", "path": "", "value": "ROOT THOUGHT"}])
        framework = {key: wrapped[key] for key in ["schema_version", "anchor_references", "facet_recall", "facets"]}
        self.assertEqual(before, {**wrapped["definition"], **framework})
        self.assertEqual(before, original)
        self.assertEqual(sorted(framework), changes[0]["root_framework_preserved"])
        source = self_parts(wrapped)
        self.assertEqual(original["facets"], source["facets"])
        for enabled in [False, True]:
            with self.subTest(enabled=enabled):
                selected = {"selected": facet_body(source["facets"]["selected"], thought_enabled=enabled)}
                explicit = stable_view(wrapped, selected, thought_enabled=enabled)
                capsule = json.dumps(explicit["active_identity_capsule"], ensure_ascii=False)
                self.assertNotIn("SELECTED FULL", capsule)
                self.assertNotIn("UNSELECTED FULL", capsule)
                self.assertNotIn("synthetic-ref", capsule)
                self.assertEqual(enabled, "ROOT THOUGHT" in capsule)
                self.assertIn("identity body", capsule)
                self.assertIn("author value", capsule)
                self.assertEqual({"selected": "SELECTED FULL"}, explicit["facets"])
                stable = stable_view(wrapped, thought_enabled=enabled)
                recalled = select_facets(source["facets"], "selected", policy=source["facet_recall"],
                                         estimate=lambda _: 0, thought_enabled=enabled)
                self.assertEqual({}, stable["facets"])
                self.assertEqual({"selected": "SELECTED FULL"}, recalled["facets"])
                self.assertEqual({"quiet": "quiet summary"}, recalled["summaries"])
                self.assertNotIn("UNSELECTED FULL", json.dumps(stable))
        removed, _ = apply_self_model_patch(wrapped, [{"op": "remove_thought", "path": ""}])
        self.assertEqual(wrapped["definition"], removed["definition"])
        self.assertEqual(framework, {key: removed[key] for key in framework})

    def test_nested_framework_names_remain_authored_data_and_existing_root_pair_is_not_rewrapped(self):
        original = {"entries": [{"facets": {"ordinary": "nested"}, "schema_version": "author label"}]}
        nested, _ = apply_self_model_patch(original, [{"op": "set_thought", "path": "/entries/0", "value": "T"}])
        self.assertEqual(original["entries"][0], nested["entries"][0]["definition"])
        root = pair({"custom": "D"}, facets={"x": "F"}, anchor_references=["R"], extra={"z": 3})
        result, _ = apply_self_model_patch(root, [{"op": "set_thought", "path": "", "value": "new"}])
        self.assertEqual({**root, "thought": "new"}, result)

    def test_unknown_or_incomplete_markers_are_preserved_as_plain_definitions(self):
        for original in [{"$st_entry": "thought_definition/v2", "definition": "D", "thought": "T"},
                         {"$st_entry": "thought_definition/v1", "thought": "T"},
                         {"thought": "ordinary", "definition": "ordinary"}]:
            self.failure(original, [{"op": "remove_thought", "path": ""}], "thought_entry_required")
            wrapped, _ = apply_self_model_patch(original, [{"op": "set_thought", "path": "", "value": "new"}])
            self.assertEqual(original, wrapped["definition"])

    def test_only_selected_thought_changes_and_input_values_never_alias_output(self):
        original = {"entries": [pair("D1"), pair("D2")], "unrelated": ["keep"]}
        supplied = {"new": ["T"]}
        operations = [{"op": "set_thought", "path": "/entries/1", "value": supplied}]
        updated, changes = apply_self_model_patch(original, operations)
        self.assertEqual(original["entries"][0], updated["entries"][0])
        self.assertEqual("D2", updated["entries"][1]["definition"])
        supplied["new"].append("later mutation")
        self.assertEqual({"new": ["T"]}, updated["entries"][1]["thought"])
        changes[0]["after"]["new"].append("preview mutation")
        self.assertEqual({"new": ["T"]}, updated["entries"][1]["thought"])
        updated["unrelated"].append("output mutation")
        self.assertEqual(["keep"], original["unrelated"])

    def test_json_boolean_and_numeric_changes_are_not_python_equality_noops(self):
        value, changes = apply_self_model_patch({"v": True}, [{"op": "replace", "path": "/v", "value": 1}])
        self.assertIs(type(value["v"]), int)
        self.assertEqual(1, len(changes))
        self.assertIs(changes[0]["before"], True)
        self.assertIs(type(changes[0]["after"]), int)
        _, changes = apply_self_model_patch({"v": None}, [{"op": "replace", "path": "/v", "value": None}])
        self.assertEqual([], changes)

    def test_null_values_are_distinct_from_missing_members_in_preview(self):
        result, changes = apply_self_model_patch({}, [{"op": "add", "path": "/x", "value": None}])
        self.assertEqual({"x": None}, result)
        self.assertFalse(changes[0]["before_exists"])
        self.assertTrue(changes[0]["after_exists"])
        self.assertIn("after", changes[0])
        self.assertIsNone(changes[0]["after"])

    def test_unknown_operation_and_fields_reject_without_partial_changes(self):
        self.failure({"keep": 1}, [{"op": "execute", "path": "/keep", "value": "unused"}], "unknown_patch_operation")
        self.failure({"keep": 1}, [{"op": "replace", "path": "/keep", "value": 2, "other": True}], "invalid_patch_operation_fields")
        self.failure({"keep": 1}, [{"op": "replace", "path": "/keep"}], "invalid_patch_operation_fields")
        self.failure({"keep": 1}, ["not operation"], "invalid_patch_operation")
        for operations in [[], {}, "text", None]:
            with self.assertRaises(SelfModelPatchError) as raised:
                apply_self_model_patch({"keep": 1}, operations)
            self.assertEqual("patch_operations_required", raised.exception.code)

    def test_non_json_values_do_not_silently_change_types_or_enter_output(self):
        for value in [float("nan"), float("inf"), {1: "key"}, (1, 2), {1, 2}, "\ud800"]:
            with self.subTest(type=type(value).__name__):
                with self.assertRaises(SelfModelPatchError) as raised:
                    apply_self_model_patch({}, [{"op": "add", "path": "/value", "value": value}])
                self.assertEqual("patch_value_not_json", raised.exception.code)
        with self.assertRaises(SelfModelPatchError) as raised:
            apply_self_model_patch({1: "key"}, [{"op": "replace", "path": "", "value": None}])
        self.assertEqual("patch_content_not_json", raised.exception.code)

    def test_added_path_key_must_be_utf8_without_restricting_normal_unicode(self):
        self.failure({}, [{"op": "add", "path": "/\ud800", "value": 1}], "invalid_patch_path")
        value, changes = apply_self_model_patch({}, [{"op": "add", "path": "/中文😀", "value": "exact"}])
        self.assertEqual({"中文😀": "exact"}, value)
        self.assertEqual("/中文😀", changes[0]["path"])
        json.dumps(value, ensure_ascii=False).encode("utf-8")


if __name__ == "__main__":
    unittest.main()
