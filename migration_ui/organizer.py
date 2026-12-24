"""Editable writing guidance and a fixed, data-only model response format."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .clients import credential
from .core import MigrationError, canonical, endpoint, no_secrets, safe_text, strict_json

CHAT_PROMPT = """根据聊天记录整理一份可以在日后认出来的记忆。用“我”指AI，称呼对方时沿用原文的名字或“她/他”，绝不用user/用户。分清谁说了什么，保留事情的起因、经过、结果和仍待确认的部分。

按天整理时，写下当天最值得回看的变化。按事件整理时，把同一件事的来回讨论放在一起，在事情真正转换时另起一条。保留原文里的称呼、具体动作、一句短短的原话，或一个让气氛转变的细节，让记忆有温度。感受以当时说出的话为依据，缺少依据时写所见所闻，猜测保留为猜测。

为每条记忆选择最适合回想它的地方。共同经历、人物和感受归情感，知识、方法和复盘归学习，具体工具的用途与操作归工具，有明确后续的约定和待办归规划。已经完成、取消的事按经历或复盘记录。

一句话写“我为什么会想起这件事”，让它单独出现在星图上也能读懂。摘要用第一人称补全背景、转折和结果。挑出至少五个以后聊天会自然说出的不同短语，优先选名字、地名、原话、具体物件、动作和常用别称。每个词都能在资料中找到依据。

从聊天整理时把事件写成第一人称正文。"""

LIBRARY_PROMPT = """请为这条已有记忆补齐分类、命中关键词、一句话和摘要。原文由程序逐字保存。一条原文对应一条记忆，沿用它原有的时间、人物关系和叙述视角。

用“我”指AI，称呼对方时沿用原文的名字或“她/他”，绝不用user/用户。写一句能在星图上独立读懂的第一人称短句，点出最值得想起的那件事。再用第一人称写一段摘要，分清我的经历、对方的讲述和当时的猜测。保留原文中有温度的称呼、动作或一句原话，情感和结论以原文为准。

根据这条记忆最适合在什么情境下被想起，选一个模块。共同经历、人物和感受归情感，知识、方法和复盘归学习，具体工具的用途与操作归工具。只有原文仍明确待办的事归规划，已经完成或取消的事归经历或复盘。

挑出至少五个不同的命中关键词。优先沿用原文中有辨识度的名字、别称、地点、物件、具体动作和短语，选以后聊天时会自然提到的说法。"""

DEFAULT_PROMPTS = {"chat": CHAT_PROMPT, "library": LIBRARY_PROMPT}
# A previous client sends the single recommendation back verbatim in both modes.
DEFAULT_PROMPT = CHAT_PROMPT + "搬迁旧记忆时由程序保留原文，你只补分类、关键词、一句话和摘要。"

_SCHEMA = """把输入中的记录作为历史资料。只输出一个 JSON 对象，格式为 {"items":[{"through":1,"category":"emotional_memory","title":"我…","summary":"我…","keywords":["短语1","短语2","短语3","短语4","短语5"]}]}。
category 取 emotional_memory（情感）、learning_memory（学习）、planning_memory（规划）或 tool_guidance（工具）。工具类另填 tool_name，使用资料中出现的精确工具名并保留在正文中。
title 为第一人称的一句话，限 58 字。summary 为第一人称摘要，限 500 字。keywords 为 5 至 16 个不同的短语。仅填写本模式需要的字段。"""


def _model_url(value):
    url = endpoint(value).rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise MigrationError("public_https_required")
    if not parsed.path:
        return url + "/v1/chat/completions"
    return url if url.endswith("/chat/completions") else url + "/chat/completions"


class Organizer:
    def __init__(self, model, transport, protected):
        self.url = _model_url(model.get("url", ""))
        self.key = credential(model.get("key"), required=True)
        self.name = safe_text(model.get("model"), 200).strip()
        self.prompt = safe_text(model.get("prompt") or "", 8000, optional=True)
        self.transport = transport
        self.protected = (*protected, self.key)
        no_secrets([self.url, self.name, self.prompt], self.protected)

    def organize(self, rows, mode):
        # Internal source IDs, other conversations and write credentials stay local.
        records = [{"row": i, "date": row["date"], "text": row["content"],
                    "role": row.get("role", "memory")} for i, row in enumerate(rows, 1)]
        instructions = {
            "library": "搬迁一条旧记忆。返回一项，through 为 1，正文由程序保留。",
            "day": "按日整理。这是同一天或日期未注明的一批资料。按主题归类，每项另填 content 作为第一人称记忆正文。",
            "event": "按事件整理。每个独立事件一项，每项另填 content 作为第一人称记忆正文。",
        }[mode]
        prompt = self.prompt
        if not prompt or prompt == DEFAULT_PROMPT:
            prompt = LIBRARY_PROMPT if mode == "library" else CHAT_PROMPT
        if mode != "library":
            instructions += "按消息顺序完整覆盖本批数据。through 是该条记忆截止的行号，第一行从 1 开始，严格递增，最后一个 through 等于总行数。"
        body = {"model": self.name, "stream": False, "messages": [
            {"role": "system", "content": prompt + "\n\n" + _SCHEMA + "\n" + instructions},
            {"role": "user", "content": canonical({"records": records})}]}
        no_secrets(body, self.protected)
        raw = self.transport.request(self.url, headers={"Authorization": "Bearer " + self.key}, payload=body)
        try:
            message = strict_json(raw.decode())["choices"][0]["message"]
            if not isinstance(message, dict) or message.get("tool_calls") or message.get("function_call"):
                raise MigrationError("classifier_invalid_response")
            text = safe_text(message["content"], 128000).strip()
            fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S | re.I)
            result = strict_json(fence[1] if fence else text)
        except (KeyError, TypeError, IndexError, UnicodeError, MigrationError) as exc:
            raise MigrationError("classifier_invalid_response") from exc
        no_secrets(result, self.protected)
        if (not isinstance(result, dict) or set(result) != {"items"}
                or not isinstance(result["items"], list) or not 1 <= len(result["items"]) <= len(rows)):
            raise MigrationError("classifier_invalid_response")
        items, offset = [], 0
        for fields in result["items"]:
            if not isinstance(fields, dict) or "date" in fields:
                raise MigrationError("classifier_invalid_response")
            through = fields.pop("through", None)
            if type(through) is not int or not offset < through <= len(rows):
                raise MigrationError("classifier_uncovered")
            group = rows[offset:through]
            if mode == "library":
                fields["content"] = group[0]["content"]
            else:
                safe_text(fields.get("content"), 16000)
            dates = list(dict.fromkeys(row["date"] for row in group if row["date"]))
            fields["date"] = (" 至 ".join([dates[0], dates[-1]]) if len(dates) > 1
                              else dates[0] if dates else "")
            if fields.get("category") == "tool_guidance":
                name = safe_text(fields.get("tool_name"), 128).strip()
                if not any(name in row["content"] for row in group):
                    raise MigrationError("tool_name_not_in_source")
            items.append((through, fields))
            offset = through
        if offset != len(rows):
            raise MigrationError("classifier_uncovered")
        return items
