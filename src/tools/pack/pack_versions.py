# -*- coding: utf-8 -*-
"""pack_versions.py —— 每门语言自己的语言包版本号。

语言补丁（`PR2-patch-<语言>-<版本>.zip`）的版本线**独立于**全局发行版本
`vX.Y.Z`：程序不变、只改几行译文时，只 bump 这里对应的一行，不必为了
几百 KB 的改动让玩家重下几十 MB 的全量包。

这份表是语言包版本的唯一来源：

- `make_patch.py` 用它给补丁命名，并写进补丁里 `packs/<语言>.txt` 的
  `# pack-meta version=`；
- `make_release.py` 打全量包时也读它，保证同一个语言在补丁与全量包里
  报的是同一个版本号（两处各写一套，玩家会看到「同一条译文两个版本」）。

值写 `MAJOR.MINOR.PATCH[-prerelease]`，带不带 `v` 都行，落盘一律去前缀；
缺失的语言回退到调用方给的全局版本（全量发行时就是 `vX.Y.Z`）。
"""

import os
import re
import tomllib

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(os.path.dirname(HERE))
CONFIG = os.path.join(SRC, "pack-versions.toml")

VERSION_RE = re.compile(r"^v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z][0-9A-Za-z.-]*)?)$")


def normalize(value):
    """归一成不带 `v` 的写法；不合规返回空串。"""
    if not value:
        return ""
    match = VERSION_RE.match(str(value).strip())
    return match.group(1) if match else ""


def load():
    """读 `src/pack-versions.toml`；文件缺失或写坏时返回空表。"""
    try:
        with open(CONFIG, "rb") as fh:
            doc = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    table = doc.get("versions") or {}
    out = {}
    for lang, value in table.items():
        version = normalize(value)
        if version:
            out[str(lang)] = version
    return out


def get(lang, default=""):
    """取某门语言的 pack 版本；没有登记时回退 `default`（也做一次归一）。"""
    version = load().get(lang)
    if version:
        return version
    return normalize(default)


def describe(lang, default=""):
    version = get(lang, default)
    return version or "未标注"
