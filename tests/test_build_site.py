# -*- coding: utf-8 -*-
"""build_site.py 的白名單要涵蓋網頁讀的每一個檔案；也不能把程式碼、文件發布出去。

用法（專案根目錄）：python -m pytest tests/test_build_site.py
"""
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

import build_site   # noqa: E402


def published():
    files, missing_required, _ = build_site.files_to_publish()
    assert not missing_required, missing_required
    return set(files)


def page_references():
    """js/**/*.js 的 fetch(...) 與 index.html 的 src/href（本站檔案）。動態路徑取目錄或前綴。"""
    import glob
    js_files = sorted(glob.glob(os.path.join(ROOT, "js", "**", "*.js"), recursive=True))
    assert js_files, "找不到 js/**/*.js"
    js = "\n".join(open(p, encoding="utf-8").read() for p in js_files)
    html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    refs = set()
    for m in re.finditer(r"(?:fetch|fetchJson)\(\s*[`'\"]([^`'\"?$]*)", js):
        refs.add(m.group(1))
    digest = re.search(r"DIGEST_FILES\s*=\s*\{(.*?)\}", js, re.S).group(1)
    refs |= set(re.findall(r"'([\w.]+\.json)'", digest))
    for m in re.finditer(r'(?:src|href)="([^"]+)"', html):
        url = m.group(1)
        if re.match(r"^(?:[a-z]+:|//|#)", url):   # 外部網址、錨點
            continue
        refs.add(url.split("?")[0].split("#")[0])
    return {r for r in refs if r}


def test_every_page_reference_is_published():
    pub = published()
    for ref in page_references():
        if ref.endswith("/") or ref in ("data_", "snapshots/", "institutional/"):
            assert any(f.startswith(ref) for f in pub), f"網頁會讀 {ref}…，但 build_site 沒有發布"
        else:
            assert ref in pub, f"網頁會讀 {ref}，但 build_site 沒有發布"


def test_no_code_or_docs_published():
    for f in published():
        assert not re.search(r"\.(py|ps1|bat|vbs|md|txt|log|xml)$", f), f"不該發布：{f}"
        assert not f.startswith(("tests/", "holdings/", "logs/", ".github/", "institutional/_raw/")), f
    assert "google_sa.json" not in published() and ".env" not in published()
