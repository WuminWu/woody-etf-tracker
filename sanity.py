# -*- coding: utf-8 -*-
"""
sanity.py — 寫入前的資料合理性守門。

背景：爬蟲的解析器只要碰到來源版面位移，就可能只解析到少數幾檔卻「成功」寫入，
下游（網站 → 通知 → 試算表 → 快照 → 日報）會全部跟著錯，而且沒有任何警訊。
既有的規模合理性檢查（totalShares ±50%）攔不到這種「持股檔數驟降」。

2026-10-14 起檢查改在 etf_core.build_data_json 一開始執行（寫任何檔、發通知之前）。
原本只在寫試算表時檢查：網站資料與 Telegram 照樣送出錯的內容，只有試算表是乾淨的；
而且當天的持股檔已存在，之後每一輪都跳過，來源修正後也不會重抓。

規則（門檻依 2026-08 以來全部持股檔校準：權重合計 73–103%、沒有重複代號、沒有負股數）：
  - 持股檔數低於前一個交易日的 60%
  - 權重合計不在 30–130%（小數／百分比單位搞錯、欄位錯位時會差很多）
  - 代號重複、股數為負、解析出 0 檔
未通過：當天持股檔移到 logs/rejected/、同一天只通知一次、爬蟲以失敗結束；下一輪會重新下載再檢查。
確認資料其實正確（例如真的大量出清）時：
    python sanity.py --allow 00981A 2026-10-14
"""
import glob
import json
import os
import sys
from collections import Counter
from datetime import datetime

DROP_RATIO = 0.6      # 低於前一日的 60% 視為異常
MIN_PREV = 5          # 前一日太少（新基金剛上線）就不判斷
WEIGHT_SUM_RANGE = (30.0, 130.0)

ALLOW_FILE = os.path.join("logs", "sanity_allow.json")       # 手動放行的 (ETF, 日期)
ALERTED_FILE = os.path.join("logs", "sanity_alerted.json")   # 已通知過的 (ETF, 日期)
REJECT_DIR = os.path.join("logs", "rejected")


class HoldingsRejected(RuntimeError):
    """持股資料沒通過檢查：不寫網站資料、不寫試算表、不發持股通知。"""


def _prev_holdings_file(code, data_date, holdings_dir="holdings"):
    """回傳 data_date 之前最近一個持股檔 (路徑, 日期)；沒有則 (None, None)。"""
    files = []
    for f in glob.glob(os.path.join(holdings_dir, f"{code}_holdings_*.json")):
        d = os.path.basename(f)[-15:-5]
        if len(d) == 10 and d < data_date:
            files.append((d, f))
    if not files:
        return None, None
    d, f = max(files)
    return f, d


def holdings_count_check(code, new_count, data_date, holdings_dir="holdings"):
    """
    回傳 (ok, msg)。ok=False 代表持股檔數相對前一交易日驟降，應視為解析異常。
    """
    path, prev_date = _prev_holdings_file(code, data_date, holdings_dir)
    if not path:
        return True, "無前一日資料可比對"
    try:
        prev_n = len(json.load(open(path, encoding="utf-8")))
    except Exception:
        return True, "前一日資料讀取失敗，略過比對"
    if prev_n < MIN_PREV:
        return True, f"前一日僅 {prev_n} 檔，不判斷"
    if new_count < prev_n * DROP_RATIO:
        return False, f"持股檔數 {new_count} 檔，較前一交易日（{prev_date}）{prev_n} 檔驟降 {100*(1-new_count/prev_n):.0f}%"
    return True, f"{new_count} 檔（前一日 {prev_n} 檔）"


def _num(v):
    """權重／股數可能是字串（舊檔有 "8.67%"）。"""
    if isinstance(v, str):
        v = v.strip().rstrip("%").replace(",", "")
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def validate_holdings(code, holdings, data_date, holdings_dir="holdings"):
    """回傳問題清單；空清單＝通過。holdings 是爬蟲解析出的當日持股（code/name/shares/weight）。"""
    if not holdings:
        return ["解析出 0 檔持股"]
    problems = []
    ok, why = holdings_count_check(code, len(holdings), data_date, holdings_dir)
    if not ok:
        problems.append(why)
    dup = sorted(str(c) for c, n in Counter(h.get("code") for h in holdings).items() if n > 1)
    if dup:
        problems.append(f"代號重複：{'、'.join(dup[:5])}")
    neg = [str(h.get("code")) for h in holdings if _num(h.get("shares")) < 0]
    if neg:
        problems.append(f"股數為負：{'、'.join(neg[:5])}")
    total_w = sum(_num(h.get("weight")) for h in holdings)
    lo, hi = WEIGHT_SUM_RANGE
    if not lo <= total_w <= hi:
        problems.append(f"權重合計 {total_w:.1f}%（正常約 70–105%）")
    return problems


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def is_allowed(code, data_date):
    return f"{code}|{data_date}" in _load(ALLOW_FILE)


def allow(code, data_date):
    state = _load(ALLOW_FILE)
    state[f"{code}|{data_date}"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    _save(ALLOW_FILE, state)


def reject(code, data_date, problems, holdings_file):
    """當天持股檔移到 logs/rejected/（下一輪會重新下載）、同一天只通知一次，最後丟 HoldingsRejected。"""
    if holdings_file and os.path.exists(holdings_file):
        os.makedirs(REJECT_DIR, exist_ok=True)
        base = os.path.basename(holdings_file)[:-5]
        os.replace(holdings_file, os.path.join(REJECT_DIR, f"{base}.{datetime.now():%H%M%S}.json"))
    key = f"{code}|{data_date}"
    alerted = _load(ALERTED_FILE)
    if key not in alerted:
        msg = "\n".join([
            f"⚠️ {code} 持股資料疑似解析異常，已擋下",
            f"📅 資料日期：{data_date}",
            *[f"• {p}" for p in problems],
            "網站、持股通知、試算表都沒有更新；下一輪排程會重新下載再檢查。",
            "多半是來源網站改版。若確認資料其實正確（例如真的大量出清），執行",
            f"python sanity.py --allow {code} {data_date}",
            "下一輪就會放行。",
        ])
        try:
            from notify import send_telegram
            sent = send_telegram(msg)
        except Exception:
            sent = False
        if sent:
            alerted[key] = "；".join(problems)
            _save(ALERTED_FILE, alerted)
    raise HoldingsRejected(f"{code} {data_date} 持股檢查未通過：{'；'.join(problems)}")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--allow":
        os.chdir(os.path.dirname(os.path.abspath(__file__)))
        allow(sys.argv[2], sys.argv[3])
        print(f"已放行 {sys.argv[2]} {sys.argv[3]}：下一輪排程（或手動執行該爬蟲）就會寫入。")
    else:
        print(__doc__)
