# -*- coding: utf-8 -*-
"""语言补丁：只含 `packs\\<语言>.txt` 的发行包。

这一层最容易出错的地方是「包里的头」和「补丁清单里的字段」各说各话：
玩家装完看到的是包头的 version / entries / digest，CI 比对的是清单里的
digest。两边必须同一来源、同一次读取，否则「摘要是新的、包是旧的」这种
事不会报错，只会悄悄发出去。
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src", "tools"))
sys.path.insert(0, os.path.join(ROOT, "src", "tools", "pack"))

import make_patch  # noqa: E402
import pack_versions  # noqa: E402


def write_pack(path, version="", min_runtime=1, body=("0x1 = 甲", "0x2 = 乙")):
    lines = ["# pack-meta alias=한국어"]
    if min_runtime:
        lines.append("# pack-meta min_runtime=%d" % min_runtime)
    if version:
        lines.append("# pack-meta version=%s" % version)
    lines += ["# pack-meta entries=%d" % len(body),
              "# pack-meta untranslated=0",
              "# pack-meta scope=union",
              "# pack-meta digest=9cfa2931c1c2"]
    lines += list(body)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


class TestVersions(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(pack_versions.normalize("v1.0.1"), "1.0.1")
        self.assertEqual(pack_versions.normalize("1.0.1"), "1.0.1")
        for bad in ("", None, "1.0", "latest", "v1.0.0.0"):
            self.assertEqual(pack_versions.normalize(bad), "")

    def test_repo_table_has_korean_bump(self):
        table = pack_versions.load()
        self.assertIn("ko", table)
        self.assertEqual(table["ko"], "1.0.1")
        self.assertEqual(pack_versions.get("ko"), "1.0.1")

    def test_missing_language_falls_back(self):
        self.assertEqual(pack_versions.get("xx-YY", "v2.3.4"), "2.3.4")


class TestHeader(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pr2-patch-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_meta_read_back(self):
        path = os.path.join(self.dir, "ko.txt")
        write_pack(path, version="1.0.1")
        meta = make_patch.read_pack_meta(path)
        self.assertEqual(meta["alias"], "한국어")
        self.assertEqual(meta["version"], "1.0.1")
        self.assertEqual(meta["entries"], 2)
        self.assertEqual(meta["scope"], "union")

    def test_stamp_inserts_after_min_runtime(self):
        src = os.path.join(self.dir, "ko.txt")
        write_pack(src)
        dst = os.path.join(self.dir, "out.txt")
        make_patch.stamp_version(src, dst, "1.0.1")
        with open(dst, encoding="utf-8") as fh:
            head = [ln.rstrip("\n") for ln in fh if ln.startswith("#")]
        self.assertEqual(head[:3], ["# pack-meta alias=한국어",
                                    "# pack-meta min_runtime=1",
                                    "# pack-meta version=1.0.1"])

    def test_stamp_replaces_existing_version(self):
        src = os.path.join(self.dir, "ko.txt")
        write_pack(src, version="1.0.0")
        dst = os.path.join(self.dir, "out.txt")
        make_patch.stamp_version(src, dst, "1.0.1")
        with open(dst, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("# pack-meta version=1.0.1\n", text)
        self.assertNotIn("version=1.0.0", text)


class TestBuildPatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pr2-patch-stage-")
        self.packs = os.path.join(self.tmp, "PR2Localization", "packs")
        os.makedirs(self.packs)
        self.out = os.path.join(self.tmp, "dist")
        os.makedirs(self.out)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_zip_layout_and_manifest(self):
        write_pack(os.path.join(self.packs, "ko.txt"))
        entry = make_patch.build_patch("ko", self.tmp, self.out)
        self.assertEqual(entry["file"], "PR2-patch-ko-1.0.1.zip")
        self.assertEqual(entry["lang"], "ko")

        with zipfile.ZipFile(os.path.join(self.out, entry["file"])) as zf:
            names = sorted(zf.namelist())
            self.assertEqual(names, ["README.txt", "packs/ko.txt", "patch.json"])
            patch = json.loads(zf.read("patch.json").decode("utf-8"))
            packed = zf.read("packs/ko.txt").decode("utf-8")

        self.assertEqual(patch["lang"], "ko")
        self.assertEqual(patch["pack_version"], "1.0.1")
        self.assertEqual(patch["entries"], 2)
        self.assertEqual(patch["digest"], "9cfa2931c1c2")
        self.assertEqual(patch["target"], "PR2Localization/packs/ko.txt")
        # 清单里的文件摘要必须与包里那份逐字相同，且包内已补上版本行。
        self.assertIn("# pack-meta version=1.0.1", packed)
        import hashlib
        self.assertEqual(
            patch["files"][0]["sha256"],
            hashlib.sha256(packed.encode("utf-8")).hexdigest().upper())

    def test_refuses_pack_that_needs_newer_runtime(self):
        write_pack(os.path.join(self.packs, "ko.txt"),
                   min_runtime=make_patch.runtime_version() + 1)
        with self.assertRaises(SystemExit):
            make_patch.build_patch("ko", self.tmp, self.out)

    def test_missing_pack_is_an_error(self):
        with self.assertRaises(SystemExit):
            make_patch.build_patch("ko", self.tmp, self.out)


class TestIndex(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pr2-patch-index-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_changed_lists_only_new_digests(self):
        previous = {"patches": [
            {"lang": "ko", "digest": "aaaaaaaaaaaa"},
            {"lang": "ja", "digest": "bbbbbbbbbbbb"},
        ]}
        entries = [{"lang": "ko", "digest": "aaaaaaaaaaaa"},
                   {"lang": "ja", "digest": "cccccccccccc"}]
        path = make_patch.write_index(self.dir, entries, previous)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["changed"], ["ja"])
        self.assertEqual(data["digests"]["ja"], "cccccccccccc")


if __name__ == "__main__":
    unittest.main()
