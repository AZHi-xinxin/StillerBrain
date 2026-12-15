"""Synthetic active-turn replay of grouped Orbis tool steps."""
import copy
import json
import unittest

from stillerbrain_gateway.responses_adapter import ResponsesAdapter, ResponsesTurnState


def step(ids, *, visible=False):
    output = [{"type": "reasoning", "encrypted_content": "opaque-" + ids}]
    if visible:
        output.append({"type": "message", "role": "assistant",
                       "content": [{"type": "output_text", "text": "visible"}]})
    for ref in ids:
        output.append({"type": "function_call", "call_id": ref,
                       "name": "lookup", "arguments": json.dumps({"n": 1, "key": ref})})
    return output


def group(ids, results=None):
    calls = [{"type": "function", "id": ref, "function": {
        "name": "lookup", "arguments": json.dumps({"key": ref, "n": 1}, separators=(",", ":"))}}
             for ref in ids]
    return [{"role": "assistant", "content": "", "tool_calls": calls},
            *({"role": "tool", "tool_call_id": ref, "content": "result-" + ref}
              for ref in (ids if results is None else results))]


def payload(history, model="gpt-6-astra"):
    return {"model": model, "parallel_tool_calls": True, "messages": [
        {"role": "system", "content": "fixed"},
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "ok"},
        {"role": "system", "name": "orbis_host_data_v1", "content": "changing"},
        {"role": "user", "content": "today"},
        *history,
        {"role": "system", "content": "tail data"}]}


class ResponsesParallelBatchesTests(unittest.TestCase):
    def setUp(self):
        self.state = ResponsesTurnState()
        for ids in ("ab", "cd"):
            self.state.remember(step(ids))

    def test_merged_same_name_steps_restore_exact_native_wire_even_if_results_reversed(self):
        for model in ("gpt-6-astra", "gpt-5.6-sol", "openai/gpt-6-astra"):
            with self.subTest(model=model):
                original = payload(group("ab") + group("cd"), model)
                merged = payload(group("abcd", "dbca"), model)
                before = copy.deepcopy((merged, self.state))
                sent = ResponsesAdapter(merged, self.state).request()
                self.assertEqual(ResponsesAdapter(original, self.state).request(), sent)
                self.assertEqual(before, (merged, self.state))
                self.assertEqual(["opaque-ab", "opaque-cd"],
                                 [i["encrypted_content"] for i in sent["input"] if i.get("type") == "reasoning"])
                self.assertEqual(["result-a", "result-b", "result-c", "result-d"],
                                 [i["output"] for i in sent["input"] if i.get("type") == "function_call_output"])
                self.assertTrue(sent["parallel_tool_calls"])
                self.assertNotIn("opaque-", str(ResponsesAdapter(merged).request()))

    def test_third_tool_step_does_not_merge_dependencies(self):
        assistant = ResponsesAdapter(payload([]), self.state).completion(
            {"status": "completed", "output": step("e")})["choices"][0]["message"]
        self.assertNotIn("opaque-", str(assistant))
        exact = payload(group("ab") + group("cd") + group("e"))
        for merged in (group("ab") + group("cde"), group("abcd") + group("e"), group("abcde")):
            self.assertEqual(ResponsesAdapter(exact, self.state).request(),
                             ResponsesAdapter(payload(merged), self.state).request())

    def assert_unmatched(self, history):
        body = payload(history)
        self.assertEqual(ResponsesAdapter(body).request(), ResponsesAdapter(body, self.state).request())

    def test_incomplete_ambiguous_or_misordered_groups_stay_in_chat_order(self):
        for ids, results in (("abcd", "abc"), ("abcd", "abbd"), ("abcd", "abcdx"),
                             ("abcd", "abce"), ("cdab", "cdab"), ("abdc", "abdc"),
                             ("abc", "abc"), ("abcdx", "abcdx")):
            with self.subTest(ids=ids, results=results):
                self.assert_unmatched(group(ids, results))
        self.state.remember(step("de"))
        self.assert_unmatched(group("abcdde"))

    def test_never_match_another_human_or_mixed_text(self):
        self.assert_unmatched(group("abcd") + [{"role": "user", "content": "new"}])
        for field in ("content", "reasoning_content"):
            mixed = group("abcd")
            mixed[0][field] = "extra"
            self.assert_unmatched(mixed)
        self.state = ResponsesTurnState()
        self.state.remember(step("ab", visible=True))
        self.state.remember(step("cd"))
        self.assert_unmatched(group("abcd"))

    def test_modified_arguments_in_last_step_do_not_borrow_first_steps_reasoning(self):
        for key, value in (("name", "other"), ("arguments", "not JSON"), ("arguments", '{"key":"d","n":2}'),
                           ("arguments", '{"key":"d","n":true}'), ("arguments", '{"key":"d","n":2,"n":1}')):
            history = group("abcd")
            history[0]["tool_calls"][-1]["function"][key] = value
            self.assert_unmatched(history)

    def test_unmerged_history_keeps_original_results_order(self):
        body = payload(group("ab", "ba") + group("cd", "dc"))
        sent = ResponsesAdapter(body, self.state).request()
        self.assertEqual(list("badc"), [item["call_id"] for item in sent["input"]
                                       if item.get("type") == "function_call_output"])
