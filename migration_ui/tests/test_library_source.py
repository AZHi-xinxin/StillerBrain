"""Synthetic source fixtures. No network, real credentials or user data."""
import base64
from io import BytesIO
import json
import unittest
from unittest.mock import patch
import zipfile

from migration_ui.core import MAX_RECORDS, MAX_SOURCE, MigrationError, digest
from migration_ui.library_source import read_library


def file_source(raw, fmt="json", **opts):
    if not isinstance(raw, bytes):
        raw = (raw if isinstance(raw, str) else json.dumps(raw)).encode()
    return dict(kind="file", format=fmt, base64=base64.b64encode(raw).decode(), **opts)


def archive(entries, *, corrupt=False, file_flags=None, manifest_flags=None):
    buf = BytesIO()
    files = [{"path": path, "size": len(value), "sha256": digest(value)} for path, value in entries.items()]
    if corrupt:
        files[0]["sha256"] = "0" * 64
    if file_flags:
        files[0].update(file_flags)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("backup_manifest.json", json.dumps({
            "kind": "ombre-brain-backup", "schema_version": 1, "files": files,
            "file_count": len(files), "total_bytes": sum(e["size"] for e in files),
            **(manifest_flags or {}),
        }))
        for path, value in entries.items():
            z.writestr(path, value)
    return file_source(buf.getvalue(), "zip")


class Dashboard:
    base = "https://example.invalid/ob"
    session = "synthetic_session-0123"
    access = {"kind": "ombre_password", "url": base + "/dashboard/",
              "key": "模拟登录口令", "read_consent": True}
    index_path = "/api/buckets?sort=created_asc"

    def __init__(self):
        self.calls = []
        self.data = {
            "/auth/login": {"ok": True},
            self.index_path: [
                {"id": "a", "content_preview": "short"},
                {"id": "b", "type": "i"}, {"id": "c", "type": "self"},
                {"id": "d", "type": "dynamic", "tags": ["__i_candidate__"]},
                {"id": "e", "letter_locked": True},
                {"id": "f", "dont_surface": True},
                {"id": "g"}, {"id": "h"},
            ],
            "/api/bucket/a": {"id": "a", "content": " [[链接]]\r\n原 文\n",
                              "display_content": "clean", "metadata": {"created": "2026-10-25", "type": "feel"}},
            "/api/bucket/g": {"id": "g", "content": "source", "metadata": {"type": "plan"}},
            "/api/bucket/h": {"id": "h", "content": "candidate", "metadata": {"source_tool": "I"}},
            "/auth/logout": {"ok": True},
        }

    def request(self, url, *, method="POST", headers=None, payload=None, response_headers=None, **kwargs):
        self.calls.append((url, method, headers, payload))
        if response_headers is not None:
            response_headers["Set-Cookie"] = "ombre_session=" + self.session + "; HttpOnly; Path=/; Secure"
        return json.dumps(self.data[url.removeprefix(self.base)]).encode()


class LibraryTests(unittest.TestCase):
    def test_zip_checks_manifest_and_file_flags(self):
        records = {f"buckets/{k}.md": f"---\nid: {k}\ntype: feel\n---\n{k}".encode() for k in ("a", "b")}
        rows = read_library(archive(records, file_flags={"metadata": {"hidden": True}}), None)
        self.assertEqual([r["content"] for r in rows], ["b"])
        self.assertEqual(rows.skipped, {"hidden": 1})
        with self.assertRaisesRegex(MigrationError, "source_has_no_text"):
            read_library(archive(records, manifest_flags={"metadata": {"module_id": 1}}), None)

    def test_dashboard_end_to_end(self):
        source = Dashboard()
        rows = read_library(source.access, source)
        self.assertEqual(rows, [
            {"id": "a", "content": " [[链接]]\r\n原 文\n", "date": "2026-10-25"},
            {"id": "g", "content": "source", "date": ""},
        ])
        self.assertEqual(rows.skipped, {"self": 4, "locked": 1, "hidden": 1})
        self.assertEqual(source.calls[0], (source.base + "/auth/login", "POST", None,
                                           {"password": source.access["key"]}))
        self.assertEqual(source.calls[-1][:2], (source.base + "/auth/logout", "POST"))
        self.assertEqual([call[:2] for call in source.calls[1:-1]],
                         [(source.base + path, "GET") for path in (
                             source.index_path, "/api/bucket/a", "/api/bucket/g", "/api/bucket/h")])
        for url, _, headers, payload in source.calls[1:]:
            self.assertEqual(headers, {"Cookie": "ombre_session=" + source.session})
            self.assertNotIn(source.access["key"], repr((url, payload)))

    def test_manual_session_get_only(self):
        source = Dashboard()
        read_library(dict(source.access, kind="ombre", key=source.session), source)
        self.assertTrue(source.calls)
        self.assertTrue(all(method == "GET" for _, method, *_ in source.calls))

    def test_bad_login_logout_and_timeout(self):
        for op, code in [("login", "ombre_login_failed"), ("logout", "ombre_logout_failed")]:
            source = Dashboard()
            source.data["/auth/" + op] = {"ok": False}
            with self.assertRaisesRegex(MigrationError, code):
                read_library(source.access, source)
            self.assertEqual(source.calls[-1][0], source.base + "/auth/logout")
        source = Dashboard()
        with patch("migration_ui.library_source.time.monotonic", side_effect=[0, 305]):
            with self.assertRaisesRegex(MigrationError, "response_deadline"):
                read_library(source.access, source)
        self.assertEqual(source.calls[-1][0], source.base + "/auth/logout")

    def test_interrupted_login_after_cookie(self):
        class Interrupted(Dashboard):
            def request(self, url, **options):
                body = super().request(url, **options)
                if url.endswith("/auth/login"):
                    raise MigrationError("connection_result_unknown")
                return body

        source = Interrupted()
        with self.assertRaisesRegex(MigrationError, "connection_result_unknown"):
            read_library(source.access, source)
        self.assertEqual([c[0] for c in source.calls], [source.base + "/auth/login", source.base + "/auth/logout"])

    def test_unknown_bucket_types(self):
        source = Dashboard()
        for malformed in ("custom", [], None):
            source.data["/api/bucket/g"]["metadata"]["type"] = malformed
            rows = read_library(source.access, source)
            self.assertEqual(rows.skipped["unsupported"], 1)
            self.assertEqual([r["id"] for r in rows], ["a"])

    def test_dashboard_no_partial_import(self):
        for path, bad in (
            (Dashboard.index_path, {"more": True, "items": []}),
            (Dashboard.index_path, [{"id": "a"}] * (MAX_RECORDS + 1)),
            (Dashboard.index_path, [{"id": "../other"}]),
            ("/api/bucket/g", {"id": "another", "metadata": {}, "content": "c"}),
            ("/api/bucket/g", {"id": "g", "metadata": {}, "content": Dashboard.session}),
            ("/api/bucket/g", {"id": "g", "metadata": {}, "content": Dashboard.access["key"]}),
        ):
            source = Dashboard()
            source.data[path] = bad
            with self.subTest(path=path), self.assertRaises(MigrationError):
                read_library(source.access, source)
            self.assertEqual(source.calls[-1][0], source.base + "/auth/logout")

    def test_source_consent_origin_and_credential(self):
        source = Dashboard()
        for opt in [dict(kind="url", read_consent=False), dict(read_consent=False),
                    dict(url="http://remote.invalid"), dict(url="https://example.invalid?key=oops"),
                    dict(url="https://u:p@example.invalid"), dict(kind="ombre", key="x; other=secret")]:
            with self.subTest(option=list(opt)), self.assertRaises(MigrationError):
                read_library(dict(source.access, **opt), source)
        self.assertFalse(source.calls)

    def test_dashboard_checks_nested_index_flags_before_reading_details(self):
        source = Dashboard()
        source.data[source.index_path] = [{"id": "a"}, {"id": "secret", "metadata": {"hidden": True}}]
        rows = read_library(source.access, source)
        self.assertEqual([r["id"] for r in rows], ["a"])
        self.assertEqual(rows.skipped, {"hidden": 1})
        self.assertNotIn("/api/bucket/secret", [c[0].removeprefix(source.base) for c in source.calls])

    def test_wrapped_records_keep_ordinary_content_and_filter_nested_flags(self):
        for key in ("memories", "records", "buckets", "items", "results"):
            rows = read_library(file_source({"metadata": {"title": "list"}, key: [
                {"content": " ordinary\r\n", "metadata": {"hidden": False}},
                {"content": "private", "metadata": {"metadata": {"module_id": 1}}},
            ]}), None)
            self.assertEqual([r["content"] for r in rows], [" ordinary\r\n"])
            self.assertEqual(rows.skipped, {"self": 1})

    def test_other_exports(self):
        for wrapper in ("memories", "records", "buckets", "items", "results"):
            data = {wrapper: [{"id": 123, "正文": "  一\r\n", "config": "private", "timestamp": 2},
                              {"module": "self_model"}, {"正文": " "}, {"metadata": {"module_id": 1}},
                              {"type": "self-definition"}, {"metadata": {"deleted_at": "2026-10-24"}},
                              {"metadata": {"lock_type": "permanent"}}]}
            rows = read_library(file_source(data, text_field="正文"), None)
            self.assertEqual(rows, [{"id": "123", "content": "  一\r\n", "date": "2"}])
            self.assertEqual(rows.skipped, {"self": 3, "blank": 1, "hidden": 1, "locked": 1})

    def test_lines_and_plain_text(self):
        text = '\ufeff"一"\n\n{"id":"b","date":"2024","content":"二\\n"}'
        rows = read_library(file_source(text, "jsonl"), None)
        self.assertEqual([r["content"] for r in rows], ["一", "二\n"])
        for fmt in ("txt", "md", "markdown", "text"):
            original = "# 原文\r\n\n [[保留]]\r\n"
            self.assertEqual(read_library(file_source(original, fmt), None)[0]["content"], original)
        rule = "---\n# 回家\n\n天黑了。\n---\n"
        self.assertEqual(read_library(file_source(rule, "md"), None)[0]["content"], rule)
        with self.assertRaisesRegex(MigrationError, "source_has_no_text"):
            read_library(file_source("---\nmodule_id: 1\n---\nprivate", "md"), None)

    def test_record_validation(self):
        for field, bad in (("metadata", []), ("id", {"nested": True}), ("date", "a\nb")):
            with self.subTest(field=field), self.assertRaisesRegex(MigrationError, "invalid_record_metadata"):
                read_library(file_source([{"content": "x", field: bad}]), None)
        with self.assertRaisesRegex(MigrationError, "json_record_limit_or_shape"):
            read_library(file_source('"x"\n' * (MAX_RECORDS + 1) + "not JSON", "jsonl"), None)

    def test_url_read_only_and_complete(self):
        source = Dashboard()
        source.data["/export"] = {"memories": ["正文"]}
        config = dict(kind="url", url=source.base + "/export", key="synthetic-token",
                      read_consent=True, format="json")
        self.assertEqual(read_library(config, source)[0]["content"], "正文")
        self.assertEqual(source.calls, [(config["url"], "GET", {"Authorization": "Bearer synthetic-token"}, None)])
        for body in ({"memories": ["正文"], "next_cursor": "2"}, {"memories": ["正文"], "total": 2},
                     {"memories": ["正文"], "has_more": True}, {"memories": [config["key"]]}):
            source.data["/export"] = body
            with self.assertRaises(MigrationError):
                read_library(config, source)

    def test_bad_or_overlimit(self):
        for data in [file_source({"config": {"content": "private"}}), file_source(["a"] * (MAX_RECORDS + 1)),
                     file_source([{"id": "x", "content": "a"}, {"id": "x", "content": "b"}]),
                     file_source("x" * (MAX_SOURCE + 1), "txt"), file_source(b"\xff", "md"),
                     file_source('{"content":"a","content":"b"}'), file_source(["\0"]),
                     file_source([{"content": "bad", "type": "i"}]), file_source("\n", "txt")]:
            with self.assertRaises(MigrationError):
                read_library(data, None)

    def test_verified_ombre_zip(self):
        files = {
            "buckets/dynamic/散文/旧事.md": (
                "---\ncreated: '2026-12-12T00:00:00+08:00'\ndomain:\n- 日记\nid: '123'\n"
                "type: dynamic\n---\n\n正文 [[双链]]\r\n---\n第二段\n"
            ).encode(),
            "buckets/dynamic/i.md": b"---\ntype: i\nid: private\n---\nprivate",
            "buckets/dynamic/c.md": b"---\ntype: dynamic\nid: t\ntags:\n- __i_candidate__\n---\nprivate",
            "buckets/letter/l.md": b"---\ntype: letter\nid: l\nlock_type: timed\n---\nsealed",
            "buckets/archived/d.md": b"---\ntype: archived\nid: d\ndeleted_at: '2026-01-01'\n---\nignored",
            "you/you.sqlite3": b"not read",
            "sources/src_reference.source": b"not read",
        }
        rows = read_library(archive(files), None)
        self.assertEqual(rows, [{"id": "123", "content": "正文 [[双链]]\r\n---\n第二段\n",
                                 "date": "2026-12-12T00:00:00+08:00"}])
        self.assertEqual(rows.skipped, {"self": 2, "locked": 1, "hidden": 1})

    def test_bad_archive(self):
        for test in (archive({"buckets/test.md": b"wrong checksum"}, corrupt=True),
                     archive({"buckets/test.md": b"no header"}),
                     archive({"buckets/../other.md": b"invalid"}),
                     archive({"buckets/test.md": b"x" * (MAX_SOURCE + 1)}),
                     file_source(b"not a zip", "zip")):
            with self.assertRaises(MigrationError):
                read_library(test, None)
