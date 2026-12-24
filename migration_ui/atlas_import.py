"""Human-initiated jobs. Only counters and per-source write receipts persist."""
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

from .atlas_writer import project
from .chat_preview import ChatPreviews
from .chat_source import chat_batches, session_batches
from .clients import STClient, Transport
from .core import Chunk, MigrationError, canonical, digest, has_configured_secret, no_secrets, receipt
from .external import ExternalTransport
from .library_source import read_library
from .organizer import Organizer
from .storage import PrivateLedger


_ERRORS = {
    "not_configured": "请检查 ST 本机 MCP、数据库及普通记忆配置。",
    "target_unavailable": "未能连接当前 ST 的普通记忆写入服务，请核对本机 MCP。",
    "source_size_limit": "来源或解压后的正文超过 4 MiB，请拆分后再试。",
    "source_has_no_text": "没有可整理的普通文字记录，请检查文件和记忆类型。",
    "json_record_limit_or_shape": "请检查记录列表格式，单批最多 1000 条旧记忆。",
    "incomplete_source_page": "这个地址只返回一页，请改用完整导出文件。",
    "invalid_text_field_mapping": "请填写正文所在的字段名。",
    "invalid_record_metadata": "请将 metadata 整理为包含记忆属性的 JSON 对象。",
    "invalid_bucket_header": "请核对 Markdown 资料头，按行填写顶层字段，保留原有的模块和可见性标记。",
    "record_text_missing": "找不到正文，请核对正文字段名。",
    "invalid_chat_branch": "找不到当前回复分支，请在原窗口选好回复后重新导出。",
    "invalid_chat_archive": "请使用单个前端导出的完整聊天 ZIP，保留原目录结构。",
    "invalid_chat_sqlite": "请选择 RikkaHub 或 Kelivo 的完整聊天数据库。",
    "invalid_kelivo_manifest": "Kelivo 备份清单与数据库不符，请重新导出。",
    "invalid_chat_wal": "RikkaHub 的增量记录不完整，请重新导出整份备份。",
    "preview_busy": "ST 正在读取另一份文件，请稍后再试。",
    "preview_expired": "预览已过期或被替换，请重新读取会话。",
    "invalid_selection": "请从这次读取的列表中选择会话。",
    "chat_size_limit": "请拆分聊天导出。ZIP 上限 1 GiB，数据库 384 MiB，文本 128 MiB，正文最多 15 万条。",
    "preview_space_limit": "请在 ST 所在设备上腾出临时空间，再读取会话。",
    "preview_io_error": "文件上传中断，请检查连接和 ST 临时目录后重试。",
    "chat_session_limit": "最多预览 1000 个会话，请分次导出。",
    "invalid_chat": "未能识别聊天格式，请检查 UTF-8、会话列表和发言角色。",
    "invalid_timezone": "无法识别时区，请核对设备时区和 ST 的时区数据。",
    "invalid_ombre_zip": "请选用 Ombre 后台导出的原始备份 ZIP。",
    "invalid_ombre_manifest": "Ombre 备份清单与文件不符，请重新导出。",
    "ombre_login_failed": "Ombre 登录失败，请核对后台根地址和登录密码。",
    "ombre_logout_failed": "未能确认退出 Ombre 临时会话，请在后台检查登录。",
    "invalid_credential": "请检查密钥或会话值的格式。",
    "credential_required": "请填写整理模型的 API Key。",
    "possible_credential_in_content": "资料里可能含有凭据，请移除后再试。",
    "unsupported_source_format": "请核对文件格式与所选资料类型。",
    "source_chunk_limit": "分段过多，请拆开文件分次导入。",
    "invalid_text_field": "有一项文字为空或超长，请检查模型填写的标题、摘要和正文。",
    "credential_in_url": "请把凭据单独填入密钥栏。",
    "https_required": "请使用 HTTPS 地址。",
    "endpoint_query_not_allowed": "请填写服务根地址或接口地址，去掉查询参数。",
    "configured_credential_in_content": "发现本次连接凭据混入资料，请移除后再试。",
    "public_https_required": "外部服务需要可公开访问的 HTTPS 地址。",
    "invalid_url": "请核对地址，并将凭据单独填写。",
    "invalid_json": "请核对来源的 JSON 格式。",
    "source_must_be_utf8": "请将文件保存为 UTF-8 编码。",
    "classifier_invalid_response": "模型没有返回约定的记忆格式，请检查模型或提示词。",
    "classifier_uncovered": "模型没有完整覆盖这批记录，请缩小批次后重试。",
    "classification_invalid_category": "模型未选中四个普通记忆模块之一。",
    "classification_invalid_keywords": "每条记忆需要至少五个不同的关键词。",
    "tool_name_not_in_source": "工具名与原文不符，请核对分类。",
    "module_one_required": "请让原窗口的 AI 先完成模块一激活。",
    "unknown": "写入结果待核对，请在 ST 检查，本条已暂停重写。",
    "interrupted": "ST 在处理时重启，请重新选择资料，已确认写入的部分会跳过。",
    "busy": "已有搬迁正在进行，请先查看进度。",
    "expired": "任务编号已使用，请刷新查看最近一次进度。",
    "invalid_request": "请检查所选来源、整理方式和授权。",
    "too_long": "单条原文过长，请先将它分成几篇再搬。",
    "storage": "请检查 ST 私有目录的写入权限和可用空间。",
    "external_quota": "外部服务额度不足或请求过于频繁，请稍后重试。",
    "external_auth": "外部服务未通过认证，请检查来源或整理模型的凭据。",
    "connection_result_unknown": "连接未完成，请检查服务地址与网络后再试。",
    "http_response_error": "外部服务返回错误，请检查地址、模型名和服务状态。",
    "response_size_limit": "外部服务返回的数据过大，请拆分后再试。",
    "response_deadline": "读取超时，请稍后重试。",
}
_STOP = {"module_one_required", "unknown", "external_auth", "external_quota", "http_response_error",
         "response_deadline", "connection_result_unknown", "response_size_limit", "public_https_required",
         "cancelled", "target_schema_mismatch", "write_tool_not_allowed"}


def describe(code):
    return _ERRORS.get(code, "请检查源数据、模型返回格式和目标 ST 的写入条件。")


def _empty(request_id="", phase="idle"):
    return dict(request_id=request_id, phase=phase, total=0, completed=0, stored=0, skipped=0,
                failed=0, unknown=0, error="", details=[])


class AtlasImport:
    """One writer per ST database. The ledger holds no uploaded text or connection settings."""

    def __init__(self, env, protected, *, authorities=None):
        self.lock = threading.RLock()
        self.previews = ChatPreviews()
        self.cancelled = threading.Event()
        self.worker = None
        self.protected = protected
        self.authorities = authorities
        self.ledger = None
        self.report = _empty()
        self.db = env.get("STBRAIN_DB_PATH", "")
        self.port = env.get("STBRAIN_MCP_PORT", "")
        self.token = env.get("STBRAIN_MCP_TOKEN", "")
        self.scope = digest(canonical([self.db, env.get("STBRAIN_OWNER_ID"), env.get("STBRAIN_MODEL_ID")]))
        self.profile = env.get("STBRAIN_ACCESS_PROFILE", "")

    def _open(self):
        if self.ledger:
            return
        if (not Path(self.db).is_absolute() or not self.port.isdecimal() or not 1 <= int(self.port) <= 65535
                or len(self.token) < 32 or self.profile != "simple-memory-v1"):
            raise MigrationError("not_configured")
        path = Path(self.db).parent / ("atlas-" + self.scope[:16]) / "migration-ui"
        ledger = PrivateLedger(path)
        try:
            with ledger.db:
                ledger.db.execute("CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, status TEXT NOT NULL)")
                last = ledger.db.execute("SELECT status FROM jobs ORDER BY rowid DESC LIMIT 1").fetchone()
                if last:
                    self.report = json.loads(last[0])
                    if self.report["phase"] in ("reading", "running"):
                        self.report.update(phase="failed", error=describe("interrupted"))
            self.ledger = ledger
        except Exception:
            ledger.close()
            raise

    def _save(self):
        with self.ledger.db:
            self.ledger.db.execute("INSERT INTO jobs VALUES(?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status",
                                   (self.report["request_id"], canonical(self.report)))

    def snapshot(self):
        with self.lock:
            self._open()
            return {**self.report, "details": list(self.report["details"])}

    def cancel(self, request_id):
        with self.lock:
            self._open()
            if not request_id or request_id != self.report["request_id"]:
                raise MigrationError("expired")
            self.cancelled.set()
            return self.snapshot()

    def start(self, data):
        with self.lock:
            self._open()
            rid = data.get("request_id")
            try:
                if str(uuid.UUID(str(rid), version=4)) != rid:
                    raise ValueError
            except ValueError:
                raise MigrationError("invalid_request") from None
            if rid == self.report["request_id"]:
                return self.snapshot()
            if self.worker and self.worker.is_alive():
                raise MigrationError("busy")
            if self.ledger.db.execute("SELECT 1 FROM jobs WHERE id=?", (rid,)).fetchone():
                raise MigrationError("expired")
            source, model = data.get("source"), data.get("model")
            if (not isinstance(source, dict) or not isinstance(model, dict)
                    or set(data) - {"request_id","mode","group_by","timezone","consent","source","model"}
                    or data.get("consent") is not True or source.get("read_consent") is not True
                    or data.get("mode") not in ("chat", "library") or data.get("group_by") not in ("day","event")
                    or (data["mode"] == "chat" and source.get("kind") not in ("file", "preview"))
                    or (source.get("kind") == "preview" and data["mode"] != "chat")
                    or set(source) - ({"kind", "read_consent", "upload_id", "selected"}
                                      if source.get("kind") == "preview" else
                                      {"kind","format","text_field","base64","url","key","read_consent"})
                    or set(model) - {"key","model","url","prompt"}):
                raise MigrationError("invalid_request")
            secrets = (*self.protected(), self.token)
            # Users may supply the same model key they use upstream, but never an ST authority.
            authorities = self.authorities if self.authorities is not None else secrets
            if has_configured_secret(model.get("key"), (*authorities, self.token)):
                raise MigrationError("configured_credential_in_content")
            no_secrets([source.get("url"), model.get("url")], (*secrets, source.get("key"), model.get("key")))
            if has_configured_secret(source.get("key"), (*secrets, model.get("key"))):
                raise MigrationError("configured_credential_in_content")
            self.cancelled.clear()
            transport = ExternalTransport(self.cancelled)
            organizer = Organizer(model, transport, (*secrets, source.get("key")))
            sessions = self.previews.take(source) if source.get("kind") == "preview" else None
            self.report = _empty(rid, "reading")
            self._save()
            self.worker = threading.Thread(target=self._run, args=(data, organizer, sessions), daemon=True)
            self.worker.start()
            return self.snapshot()

    def _next(self, key, rows):
        # Each confirmed receipt includes the next input offset. A resumed event
        # batch never needs the model to reproduce the previous partition.
        cursor = 0
        while cursor < len(rows):
            old = self.ledger.get(self.scope, digest(f"{key}:{cursor}"))
            if not old or old["state"] == "REJECTED":
                break
            if old["state"] != "STORED":
                raise MigrationError("unknown")
            end = json.loads(old["receipt"])["through"]
            if not cursor < end <= len(rows):
                raise MigrationError("unknown")
            with self.lock:
                self.report["skipped"] += 1
            cursor = end
        return cursor

    def _process(self, index, mode, rows, organizer, target):
        key = digest(canonical(["atlas-1", mode, rows]))
        offset = self._next(key, rows)
        if offset == len(rows) or self.cancelled.is_set():
            return
        plans = []
        cursor = offset
        if any(len(row["content"]) > 1_000_000 for row in rows):
            raise MigrationError("too_long")
        for end, entry in organizer.organize(rows[offset:], mode):
            item = Chunk(digest(f"{key}:{cursor}"), index, cursor, "")
            provenance = f"atlas-{mode} {key} rows {cursor+1}-{offset+end}"
            tool, args = project(entry, provenance)
            target.validate(tool, args)
            plans.append((item, offset + end, tool, args))
            cursor = offset + end
        for item, end, tool, args in plans:
            if self.cancelled.is_set():
                return
            self.ledger.mark(self.scope, item, key, "SENDING", payload_hash=digest(canonical(args)))
            try:
                state, result = receipt(tool, target.write(tool, args))
            except Exception:
                state, result = "UNKNOWN", {}
            self.ledger.mark(self.scope, item, key, state, result={**result,"through":end})
            if state != "STORED":
                raise MigrationError("unknown" if state == "UNKNOWN" else result.get("code", "target_rejected"))
            with self.lock:
                self.report["stored"] += 1

    def _run(self, data, organizer, sessions=None):
        try:
            mode = data["group_by"] if data["mode"] == "chat" else "library"
            source = data["source"]
            if mode == "library":
                records = read_library(source, organizer.transport)
                batches = [[record] for record in records]
                excluded = sum(records.skipped.values())
            else:
                zone = data.get("timezone", "UTC")
                batches = (session_batches(sessions, mode, zone, organizer.protected) if sessions is not None
                           else chat_batches(source, mode, zone, organizer.protected))
                excluded = 0
            if self.cancelled.is_set():
                raise MigrationError("cancelled")
            no_secrets(batches, organizer.protected)
            with self.lock:
                self.report.update(phase="running", total=len(batches), skipped=excluded)
                self._save()
            target = STClient({"url": f"http://127.0.0.1:{self.port}/mcp", "key": self.token,
                               "namespace": self.scope}, Transport())
            try:
                target.preflight()
            except Exception as exc:
                raise MigrationError("target_unavailable") from exc
            for index, batch in enumerate(batches, 1):
                if self.cancelled.is_set():
                    break
                try:
                    self._process(index, mode, batch, organizer, target)
                except MigrationError as exc:
                    code = str(exc)
                    if code == "cancelled":
                        break
                    with self.lock:
                        self.report["unknown" if code == "unknown" else "failed"] += 1
                        if len(self.report["details"]) < 30:
                            self.report["details"].append({"index":index, "code":describe(code)})
                    if code in _STOP:
                        raise
                with self.lock:
                    if not self.cancelled.is_set():
                        self.report["completed"] = index
                    self._save()
            with self.lock:
                self.report["phase"] = "cancelled" if self.cancelled.is_set() else "done"
                if self.report["failed"] and not self.report["stored"]:
                    self.report.update(phase="failed", error=self.report["details"][0]["code"])
        except MigrationError as exc:
            with self.lock:
                if str(exc) == "cancelled":
                    self.report["phase"] = "cancelled"
                else:
                    self.report.update(phase="failed", error=describe(str(exc)))
        except Exception:
            with self.lock:
                self.report.update(phase="failed", error=describe("processing"))
        finally:
            with self.lock:
                try:
                    self._save()
                except Exception:
                    self.report.update(phase="failed", error=describe("storage"))
