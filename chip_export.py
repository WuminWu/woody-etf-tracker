# -*- coding: utf-8 -*-
"""
chip_export.py — 主力買賣超占自由流通股本的排名與摘要 → 網頁「主力買賣超占比」分頁的 chip.json。

    python chip_export.py        # 更新，有變才改寫

資料與算法都不在這個 repo。來源是本機另一個專案「主力買賣超流通股占比」：它每個交易日 20:00 抓
富邦主力進出明細存進自己的資料庫；這支只用子行程跑那邊的 web_export.py（印出 JSON、不連網），
驗一下格式後存檔。路徑可用環境變數 CHIP_DIR 指定。

- 找不到那個專案（例如雲端備援的機器）就保留現有的 chip.json，不當成錯誤。
- repo 與網站都是公開的：那邊的 web_export.py 只輸出排名與摘要，不含持股清單。
- 那邊只算到報表已經產出的最後一天，所以它掃描到一半時跑這支，拿到的仍是前一天的完整名單。
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "chip.json")
MARKET_OUT = os.path.join(ROOT, "price_cache", "chip_market.json")
SOURCE = os.environ.get("CHIP_DIR") or os.path.join(os.path.dirname(ROOT), "主力買賣超流通股占比")


def check(data):
    """格式不對就丟例外；回傳 data。壞掉的內容不能蓋掉網站上的好資料。"""
    cols = data["cols"]
    rows = [r for v in data["rank"].values() for r in v["rows"]] + data["digest"]["new"]
    assert data["date"] and data["rank"], "沒有日期或排名"
    assert any(v["rows"] for v in data["rank"].values()), "每個期間都是空的"
    assert all(len(r) == len(cols) for r in rows), "欄數不符"
    return data


def _write_if_changed(path, text):
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return True


def _export_market(script):
    """額外匯出全市場 ~1,900 檔主力吃貨%（不進 git，只存本機 price_cache 供個股頁讀取）。"""
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", script, "--market"],
                           capture_output=True, encoding="utf-8", timeout=90)
        if r.returncode:
            return
        data = json.loads(r.stdout)
        if not (data.get("date") and isinstance(data.get("stocks"), dict) and len(data["stocks"]) >= 500):
            return
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if _write_if_changed(MARKET_OUT, text):
            print(f"  主力買賣超全市場快取：已更新 {len(data['stocks'])} 檔（{data['date']}）")
    except Exception as e:
        print(f"  主力買賣超全市場快取：略過（{type(e).__name__}: {e}）")


def main():
    script = os.path.join(SOURCE, "web_export.py")
    if not os.path.exists(script):
        print("  主力買賣超占比：找不到來源專案，保留現有的 chip.json")
        return 0
    r = subprocess.run([sys.executable, "-X", "utf8", script],
                       capture_output=True, encoding="utf-8", timeout=90)
    if r.returncode:
        print(f"  主力買賣超占比：來源匯出失敗，保留現有的 chip.json\n{r.stderr[-1000:]}")
        return 1
    parsed = check(json.loads(r.stdout))
    text = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    changed = _write_if_changed(OUT, text)
    if changed:
        print(f"  主力買賣超占比：已更新到 {parsed['date']}")
    else:
        print("  主力買賣超占比：沒有變化")
    _export_market(script)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
