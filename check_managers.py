# -*- coding: utf-8 -*-
"""
check_managers.py — 每月檢查經理人是否異動（GitHub Actions check_managers.yml，每月 1 日）。

做法：到 etfs.json 裡有 managerUrl 的官網頁面，看網站上目前顯示的經理人
（data_{code}.json 的 meta.manager，也就是爬蟲寫進去、網頁顯示的那個名字）還在不在頁面上；
找不到就發 Telegram 提醒手動更新爬蟲的 FundConfig。

不檢查的：
  - 經理人由 API 動態取得的（安聯、中信等，meta.manager 每天自動更新）→ 沒設 managerUrl
  - meta.manager 只是投信名稱（如「統一投信」）→ 沒有可比對的人名
原本這支自己抄一份 7 檔的清單，現在改讀 etfs.json；沒涵蓋的會列在輸出裡。
"""
import json
import os
import sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv(".env")

from etf_registry import load as etfs   # noqa: E402
from notify import send_telegram   # noqa: E402


def expected_manager(code):
    try:
        m = json.load(open(f"data_{code}.json", encoding="utf-8"))["meta"].get("manager", "")
    except Exception:
        return ""
    return "" if (not m or m.endswith("投信")) else m


def targets():
    """回傳 ([(code, name, manager, url)], [未涵蓋說明])。"""
    todo, skipped = [], []
    for e in etfs():
        mgr = expected_manager(e["code"])
        if not e.get("managerUrl"):
            skipped.append(f"{e['code']}（無 managerUrl）")
        elif not mgr:
            skipped.append(f"{e['code']}（meta.manager 不是人名）")
        else:
            todo.append((e["code"], e["name"], mgr, e["managerUrl"]))
    return todo, skipped


def main():
    from playwright.sync_api import sync_playwright
    todo, skipped = targets()
    print(f"檢查 {len(todo)} 檔；略過：{'、'.join(skipped) or '無'}")
    alerts = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            ignore_https_errors=True,   # 野村偶有 SSL 問題
        )
        for code, name, manager, url in todo:
            page = context.new_page()
            try:
                print(f"Checking {code} {name}（{manager}）...")
                page.goto(url, wait_until="domcontentloaded", timeout=45000)   # ezmoney 有長連線，等不到 networkidle
                page.wait_for_timeout(6000)
                if manager in page.content():
                    print(f"  [OK] Found {manager}")
                else:
                    alerts.append(f"⚠️ {code} {name} 的網頁中找不到原經理人「{manager}」，可能已更換！\n🔗 檢查網址：{url}")
            except Exception as e:
                print(f"  [Error] {code}: {e}")
                alerts.append(f"❌ {code} {name} 經理人檢查網頁讀取失敗：{str(e)[:150]}")
            finally:
                page.close()
        browser.close()

    if alerts:
        send_telegram("🔔 ETF 經理人異動警告 🔔\n\n" + "\n\n".join(alerts))
        print("Alerts sent.")
        return 0   # 已發 Telegram；不讓 workflow 標成失敗（避免重複的失敗通知信）
    print("All managers verified. No alerts needed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
