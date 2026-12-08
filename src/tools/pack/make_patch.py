#!/usr/bin/env python
# coding: utf-8
r"""make_patch.py —— 出「语言补丁」：只含译文，不含 exe / dll / 字体。

    python src/tools/pack/make_patch.py --lang ko
    python src/tools/pack/make_patch.py --all --out dist
    python src/tools/pack/make_patch.py --lang ko --from-stage build\runtime

为什么单独一条出包线：语言包本来就是 `PR2Localization\packs\<语言>.txt`
一门一个纯文本文件，运行时按行读；改几行译文却让玩家重下 13–23 MB 的全量包
（体积全在字体上），是件没必要的事。这份工具只做三件事：

1. 从已编译好的 `build\runtime\PR2Localization\packs`（或 `--from-stage`
   指定的发行暂存目录）取 `<语言>.txt`；
2. 读它的 `# pack-meta` 头，把 alias / version / min_runtime / entries /
   untranslated / scope / digest 抄进 `patch.json`；
3. 打成 `PR2-patch-<语言>-<版本>.zip`：`packs\<语言>.txt` + `patch.json`
   + `README.txt`，同时汇总一份 `patch-index.json` 给 CI 比对。

【硬规则】补丁只许换 `packs\<语言>.txt`。包头字段集、scope、font-map、
字体文件名任何一项变了都得走全量包 —— 那些由宿代理与启动器解析，不是
一个文本文件能带走的。`min_runtime` 大于本机/本发行运行时直接拒绝出包。
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)
sys.path.insert(0, HERE)
SRC = os.path.dirname(TOOLS)
ROOT = os.path.dirname(SRC)

import pack_versions  # noqa: E402
import release_version  # noqa: E402

DEFAULT_STAGE = os.path.join(ROOT, "build", "runtime")
DEFAULT_OUT = os.path.join(ROOT, "dist")
RUST_RUNTIME_SOURCE = os.path.join(
    SRC, "injector-rs", "pr2_common", "src", "lib.rs")
INDEX_NAME = "patch-index.json"
SCHEMA_VERSION = 1

#: 包头一行：``# pack-meta alias=한국어``。
_PACK_META = re.compile(r"^# pack-meta\s+([^=\s]+)=(.*)$")
_DIGEST_OK = re.compile(r"^[0-9a-f]{12}$")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def runtime_version():
    """读 Rust 侧的 `RUNTIME_VERSION: u32 = N`；找不到就报错，不猜。"""
    try:
        with open(RUST_RUNTIME_SOURCE, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise SystemExit("读不到运行时版本常量：%s（%s）"
                         % (RUST_RUNTIME_SOURCE, exc))
    match = re.search(r"RUNTIME_VERSION\s*:\s*u32\s*=\s*(\d+)", text)
    if not match:
        raise SystemExit("lib.rs 里找不到 RUNTIME_VERSION: u32 = N")
    return int(match.group(1))


def read_pack_meta(path):
    """读语言包开头的 `# pack-meta` 行，读到正文即停。"""
    info = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for _ in range(64):
                line = fh.readline()
                if not line:
                    break
                line = line.rstrip("\r\n")
                if not line.startswith("# pack-meta "):
                    if line.strip():
                        break
                    continue
                match = _PACK_META.match(line)
                if not match:
                    continue
                key, value = match.group(1), match.group(2).strip()
                if key in ("alias", "version", "scope"):
                    info[key] = value[:255]
                elif key in ("entries", "untranslated"):
                    try:
                        info[key] = int(value)
                    except ValueError:
                        continue
                elif key == "digest":
                    if _DIGEST_OK.match(value):
                        info[key] = value
                elif key == "min_runtime":
                    try:
                        info[key] = int(value)
                    except ValueError:
                        continue
    except OSError:
        return {}
    return info


def _readme(lang, meta, version):
    alias = meta.get("alias") or lang
    return (
        "PR2 本地化 —— 语言补丁（%s / %s）\n"
        "\n"
        "语言包版本：%s\n"
        "条目数：%s（占位未翻译 %s）\n"
        "键集：%s\n"
        "内容摘要：%s\n"
        "需要运行时：>= %s\n"
        "\n"
        "安装\n"
        "  把 packs\\%s.txt 覆盖到游戏目录下的\n"
        "  PR2Localization\\packs\\%s.txt，然后重开启动器。\n"
        "  不需要重新替换 DLL，也不会动 host-backup 里的原版备份。\n"
        "\n"
        "回滚\n"
        "  覆盖前先把旧的 packs\\%s.txt 另存一份；要退回旧译文，把那份拷回来即可。\n"
        "  启动器“还原原版”管的是宿主 DLL，不碰语言包。\n"
        "\n"
        "本补丁只含译文，不含 PR2.exe、DLL 或字体。\n"
        % (alias, lang, version,
           meta.get("entries", "?"), meta.get("untranslated", "?"),
           meta.get("scope", "?"), meta.get("digest", "?"),
           meta.get("min_runtime", 1),
           lang, lang, lang)
    )


def stamp_version(src, dst, version):
    """把 `# pack-meta version=` 写进包头的副本，返回副本路径。

    单独调 `compile_pack.py` 做的开发包不带 version 行，直接把这种包当补丁
    发出去，玩家装完启动器只会显示「한국어」而不是「한국어 · v1.0.1」。
    这里补一行再打包；摘要只算正文，补头不影响 digest。
    """
    with open(src, encoding="utf-8", newline="") as fh:
        lines = fh.readlines()
    line = "# pack-meta version=%s\n" % version
    for i, old in enumerate(lines):
        if old.startswith("# pack-meta version="):
            lines[i] = line
            break
    else:
        # 头里三行的固定顺序是 alias / min_runtime / version，插在 min_runtime 之后。
        at = next((i + 1 for i, old in enumerate(lines)
                   if old.startswith("# pack-meta min_runtime=")), 0)
        lines.insert(at, line)
    with open(dst, "w", encoding="utf-8", newline="") as fh:
        fh.writelines(lines)
    return dst


def build_patch(lang, stage, out_dir, global_version=""):
    """出单个语言的补丁包，返回补丁索引条目。"""
    pack_path = os.path.join(stage, "PR2Localization", "packs", lang + ".txt")
    if not os.path.isfile(pack_path):
        raise SystemExit("没有这个语言包：%s（先跑编译，或检查 --from-stage）"
                         % pack_path)
    meta = read_pack_meta(pack_path)
    if not meta:
        raise SystemExit("语言包没有可读的 # pack-meta 头：%s" % pack_path)
    if meta.get("min_runtime", 1) > runtime_version():
        raise SystemExit(
            "语言包 %s 要求运行时 >= %d，本次运行时是 %d：这是包格式变更，"
            "必须走全量包，不能发语言补丁。"
            % (lang, meta.get("min_runtime", 1), runtime_version()))
    version = pack_versions.get(lang, global_version)
    if not version:
        raise SystemExit(
            "语言 %s 没有 pack 版本：在 src/pack-versions.toml 里登记一行，"
            "或用 --version 给一个全局版本。" % lang)

    stamped = stamp_version(
        pack_path, os.path.join(out_dir, ".%s-%s.txt" % (lang, version)), version)
    try:
        files = [{
            "path": "packs/%s.txt" % lang,
            "size": os.path.getsize(stamped),
            "sha256": sha256_file(stamped),
        }]
        patch = {
            "schema": SCHEMA_VERSION,
            "lang": lang,
            "alias": meta.get("alias") or lang,
            "pack_version": version,
            "min_runtime": meta.get("min_runtime", 1),
            "runtime_version": runtime_version(),
            "entries": meta.get("entries"),
            "untranslated": meta.get("untranslated"),
            "scope": meta.get("scope"),
            "digest": meta.get("digest"),
            "target": "PR2Localization/packs/%s.txt" % lang,
            "files": files,
        }

        name = "PR2-patch-%s-%s.zip" % (lang, version)
        zip_path = os.path.join(out_dir, name)
        if os.path.isfile(zip_path):
            os.remove(zip_path)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(stamped, "packs/%s.txt" % lang)
            zf.writestr("patch.json",
                        json.dumps(patch, ensure_ascii=False, indent=2) + "\n")
            zf.writestr("README.txt", _readme(lang, meta, version))
    finally:
        if os.path.isfile(stamped):
            os.remove(stamped)
    return {
        "file": name,
        "lang": lang,
        "alias": patch["alias"],
        "pack_version": version,
        "digest": patch["digest"],
        "entries": patch["entries"],
        "untranslated": patch["untranslated"],
        "min_runtime": patch["min_runtime"],
        "sha256": sha256_file(zip_path),
        "size": os.path.getsize(zip_path),
    }


def load_index(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}


def write_index(out_dir, entries, previous=None):
    """写 patch-index.json：CI 拿它跟上一次的 digest 比，只出变了的语言。"""
    prev = {}
    if previous:
        for item in previous.get("patches") or []:
            if isinstance(item, dict) and item.get("lang"):
                prev[item["lang"]] = item.get("digest")
    data = {
        "schema": SCHEMA_VERSION,
        "runtime_version": runtime_version(),
        "generated_at": datetime.datetime.now(datetime.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "patches": entries,
        "digests": {item["lang"]: item.get("digest") for item in entries},
        "changed": [item["lang"] for item in entries
                    if prev.get(item["lang"]) != item.get("digest")],
    }
    path = os.path.join(out_dir, INDEX_NAME)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return path


def main():
    ap = argparse.ArgumentParser(
        description="出语言补丁包（只有 packs\\<语言>.txt，不含运行时）")
    ap.add_argument("--lang", action="append", default=[],
                    help="语言代码，可重复；与 --all 二选一")
    ap.add_argument("--all", action="store_true",
                    help="src/release-languages.txt 里的全部门语言")
    ap.add_argument("--from-stage", default=DEFAULT_STAGE,
                    help="已编译的运行时暂存目录（默认 build\\runtime）")
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出目录（默认 dist）")
    ap.add_argument("--version", default="",
                    help="没在 src/pack-versions.toml 登记时的回退版本号")
    ap.add_argument("--only-changed", action="store_true",
                    help="与上一次的 patch-index.json 比对，digest 没变的不出包")
    a = ap.parse_args()

    if a.all and a.lang:
        raise SystemExit("--lang 与 --all 只能给一个。")
    if a.all:
        langs = release_version.read_languages(SRC)
        if not langs:
            raise SystemExit("src/release-languages.txt 里没有发行语言。")
    else:
        langs = list(dict.fromkeys(
            x.strip() for item in a.lang for x in item.split(",") if x.strip()))
    if not langs:
        raise SystemExit("没有语言可出包：用 --lang 或 --all。")

    stage = os.path.abspath(a.from_stage)
    out_dir = a.out if os.path.isabs(a.out) else os.path.join(ROOT, a.out)
    os.makedirs(out_dir, exist_ok=True)

    previous = load_index(os.path.join(out_dir, INDEX_NAME))
    if a.only_changed:
        prev_digests = {}
        for item in previous.get("patches") or []:
            if isinstance(item, dict) and item.get("lang"):
                prev_digests[item["lang"]] = item.get("digest")
        if not prev_digests:
            print("[patch] 没有上一次的 %s，按全量出。" % INDEX_NAME)
    else:
        prev_digests = {}

    entries = []
    for lang in langs:
        pack_path = os.path.join(stage, "PR2Localization", "packs", lang + ".txt")
        meta = read_pack_meta(pack_path) if os.path.isfile(pack_path) else {}
        if prev_digests and meta.get("digest") == prev_digests.get(lang):
            print("[patch] %s 摘要未变（%s），跳过" % (lang, meta.get("digest")))
            continue
        entry = build_patch(lang, stage, out_dir, a.version)
        entries.append(entry)
        print("[patch] %s → %s（%.1f KB，条目 %s，摘要 %s）"
              % (lang, entry["file"], entry["size"] / 1024.0,
                 entry["entries"], entry["digest"]))

    if not entries:
        print("[patch] 没有需要出的补丁。")
        return 0

    index_path = write_index(out_dir, entries, previous)

    sums_path = os.path.join(out_dir, "SHA256SUMS.txt")
    with open(sums_path, "w", encoding="utf-8", newline="\n") as fh:
        for item in entries:
            fh.write("%s  %s\n" % (item["sha256"], item["file"]))

    print("\n[patch] 已生成：")
    for item in entries:
        print("  %s  (%.1f KB)" % (item["file"], item["size"] / 1024.0))
    print("  " + sums_path)
    print("  " + index_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
