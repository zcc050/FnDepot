#!/usr/bin/env python3
"""api_publish.py 的离线回归测试：发布前的本地闸门必须能拦住错包。

运行：python3 -m unittest discover -s tests -v
全部用例不联网（GH_TOKEN 不需要）。
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import api_publish as ap  # noqa: E402


class Sha256Test(unittest.TestCase):
    def test_sha256_file_matches_hashlib(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"fndepot" * 1000)
            path = f.name
        try:
            self.assertEqual(ap.sha256_file(path), hashlib.sha256(b"fndepot" * 1000).hexdigest())
        finally:
            os.unlink(path)

    def test_sha256_file_streams_large_input(self):
        blob = os.urandom(3 * 1024 * 1024 + 7)  # 跨多个 1MiB 分块
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(blob)
            path = f.name
        try:
            self.assertEqual(ap.sha256_file(path), hashlib.sha256(blob).hexdigest())
        finally:
            os.unlink(path)


class VerifyAssetTest(unittest.TestCase):
    SIZE, SHA = 123456, "a" * 64

    def asset(self, **kw):
        base = {"name": "magpie-0.1.5475-3-x86.fpk", "state": "uploaded",
                "size": self.SIZE, "digest": "sha256:" + self.SHA}
        base.update(kw)
        return base

    def test_accepts_matching_asset(self):
        ap.verify_asset(self.asset(), "magpie-0.1.5475-3-x86.fpk", self.SIZE, self.SHA)

    def test_rejects_size_mismatch(self):
        with self.assertRaises(SystemExit):
            ap.verify_asset(self.asset(size=self.SIZE + 1), "magpie-0.1.5475-3-x86.fpk", self.SIZE, self.SHA)

    def test_rejects_digest_mismatch(self):
        with self.assertRaises(SystemExit):
            ap.verify_asset(self.asset(digest="sha256:" + "b" * 64),
                            "magpie-0.1.5475-3-x86.fpk", self.SIZE, self.SHA)

    def test_rejects_missing_digest(self):
        with self.assertRaises(SystemExit):
            ap.verify_asset(self.asset(digest=None), "magpie-0.1.5475-3-x86.fpk", self.SIZE, self.SHA)

    def test_rejects_unfinished_state(self):
        with self.assertRaises(SystemExit):
            ap.verify_asset(self.asset(state="starter"), "magpie-0.1.5475-3-x86.fpk", self.SIZE, self.SHA)

    def test_rejects_wrong_name(self):
        with self.assertRaises(SystemExit):
            ap.verify_asset(self.asset(name="other.fpk"), "magpie-0.1.5475-3-x86.fpk", self.SIZE, self.SHA)

    def test_rejects_empty_asset(self):
        with self.assertRaises(SystemExit):
            ap.verify_asset({}, "magpie-0.1.5475-3-x86.fpk", self.SIZE, self.SHA)


class CallHeaderTest(unittest.TestCase):
    """上传必须带显式 Content-Length，否则 uploads.github.com 返回 400 Bad Content-Length。"""

    def test_upload_sets_content_length(self):
        captured = {}

        class FakeResp:
            status = 200

            def read(self, *a):
                return b"{}"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            captured["len"] = req.get_header("Content-length")
            captured["data_type"] = type(req.data).__name__
            return FakeResp()

        old_open = ap.urllib.request.urlopen
        os.environ.setdefault("GH_TOKEN", "x")
        ap.urllib.request.urlopen = fake_urlopen
        try:
            with tempfile.NamedTemporaryFile(delete=False) as f:
                f.write(b"x" * 4096)
                path = f.name
            with open(path, "rb") as fh:
                ap.call("POST", "https://uploads.github.com/x", raw=fh,
                        ctype="application/octet-stream", size=4096)
            self.assertEqual(captured["len"], "4096")
            os.unlink(path)
        finally:
            ap.urllib.request.urlopen = old_open


if __name__ == "__main__":
    unittest.main()
