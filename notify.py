# -*- coding: utf-8 -*-
"""
notify.py — Telegram 發送單一來源（節流 + 429 洪水重試 + 過長自動分段）。

原本 19 支爬蟲各自有一份 send_telegram，都沒有節流、也沒有 429 重試；
只有 daily_digest 那份是強化版。週五爆量（個股通知 + 日報 + 週報 + 單檔週報）
時，沒保護的訊息會被 Telegram 靜默丟棄 —— 使用者多次回報「已發送卻收不到」。
現在全部共用這一份。

注意：環境變數在「呼叫當下」讀取，因為各爬蟲是先 load_dotenv 才呼叫。
"""
import json
import logging
import os
import sys
import time as _time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

_last_send_ts = 0.0

# ETF_NO_TELEGRAM=1 → 一律不發、只印出（backup_dry_run.py 試跑用）。
# 光拿掉 TELEGRAM_* 環境變數不夠：爬蟲一開頭就 load_dotenv(.env)，本機試跑會把 token 讀回來、真的發出去。
NO_TELEGRAM_ENV = "ETF_NO_TELEGRAM"
_MIN_SEND_GAP = 4.0       # 舊常數（供測試覆寫；未覆寫時改依私聊／群組動態決定）
_PRIVATE_SEND_GAP = 1.2   # 私聊安全間隔（秒）；43 檔單檔通知由 ~180s 降至 ~55s，429 照舊退避重試
_GROUP_SEND_GAP = 3.5     # 群組／頻道安全間隔（秒）≈17 則/分，低於 20 則/分上限


def _send_gap(chat):
    """依聊天室類型選最小發送間隔；測試若明確改寫 _MIN_SEND_GAP 則優先沿用。"""
    if _MIN_SEND_GAP != 4.0:
        return _MIN_SEND_GAP
    return _GROUP_SEND_GAP if str(chat).strip().startswith("-") else _PRIVATE_SEND_GAP


def _split_message(message, limit=3900):
    """過長訊息以行為界切段（Telegram 單則上限 4096 字，留安全邊界）。"""
    if len(message) <= limit:
        return [message]
    parts, buf = [], ""
    for line in message.split("\n"):
        while len(line) > limit:            # 單行本身就超長：硬切
            if buf:
                parts.append(buf); buf = ""
            parts.append(line[:limit]); line = line[limit:]
        if len(buf) + len(line) + 1 > limit:
            parts.append(buf); buf = line
        else:
            buf = (buf + "\n" + line) if buf else line
    if buf:
        parts.append(buf)
    return parts


def safe_print(text):
    """print，但主控台印不出的字元（cp950 下的 emoji）換成 ?，不讓整支程式因 UnicodeEncodeError 當掉。
    排程的 stdout 是 cp950：看門狗與 run_summary 以前都是先 print 再發送，一印 emoji 就中斷、警報發不出去。"""
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def send_telegram(message, silent=False):
    """發送 Telegram 訊息。silent=True 不響鈴（每天 21 則單檔持股通知用；日報與警報照常響）。
    一律關閉連結預覽：每則尾端都有網站連結，Telegram 預設會替它產生一模一樣的預覽卡。"""
    parts = _split_message(message)
    if len(parts) > 1:
        n = len(parts)
        return all(_send_one(f"（{i}/{n}）\n{p}", silent) for i, p in enumerate(parts, 1))
    return _send_one(message, silent)


def _send_one(message, silent=False):
    global _last_send_ts
    if os.environ.get(NO_TELEGRAM_ENV) == "1":
        log.info(f"{NO_TELEGRAM_ENV}=1 — 不發 Telegram，只印出訊息。")
        safe_print(message)
        return False
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        log.warning("Telegram credentials not set - printing message instead.")
        safe_print(message)
        return False
    fields = {"chat_id": chat, "text": message,
              "link_preview_options": json.dumps({"is_disabled": True})}
    if silent:
        fields["disable_notification"] = "true"
    payload = urllib.parse.urlencode(fields).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for attempt in range(4):
        gap = _send_gap(chat) - (_time.time() - _last_send_ts)
        if gap > 0:
            _time.sleep(gap)
        try:
            req = urllib.request.Request(url, data=payload, method="POST")
            with urllib.request.urlopen(req, timeout=15) as r:
                _last_send_ts = _time.time()
                ok = json.loads(r.read()).get("ok", False)
                if ok:
                    log.info("Telegram notification sent.")
                return ok
        except urllib.error.HTTPError as e:
            _last_send_ts = _time.time()
            try:
                body = json.loads(e.read())
            except Exception:
                body = {}
            if e.code == 429:   # 洪水保護：依 retry_after 等待後重試
                wait = body.get("parameters", {}).get("retry_after", 5) + 1
                log.warning(f"Telegram 429 flood control, retry in {wait}s (attempt {attempt+1})")
                _time.sleep(wait)
                continue
            if e.code == 400 and len(fields) > 2:
                # 萬一 Telegram 不接受預覽／靜音參數，也不能讓訊息發不出去：去掉再送一次
                log.warning(f"Telegram HTTP 400（{body}），改用最基本的參數重送")
                fields = {"chat_id": chat, "text": message}
                payload = urllib.parse.urlencode(fields).encode()
                continue
            log.warning(f"Telegram HTTP {e.code}: {body}")
            return False
        except Exception as e:
            log.warning(f"Telegram failed: {e}")
            _time.sleep(3)
    log.warning("Telegram: all retries failed.")
    return False


# ============================================================================
# 單檔「📊 持股更新」通知：排程時先暫存，整輪跑完再依基金規模由大到小發送
# ============================================================================
# 原本每支爬蟲抓到資料就立刻發，順序＝run_update.ps1 裡爬蟲的執行順序，與規模無關。
# 排程（run_update.ps1 設 ETF_QUEUE_NOTIFY=1）時改為寫進佇列，由
# send_queued_notifications.py 在該輪所有爬蟲跑完後依規模排序發送（排在日報之前）。
# 手動執行、backfill_day 補抓等沒設這個環境變數的情況，照舊立即發送，
# 以免訊息卡在佇列裡沒人送。
QUEUE_ENV = "ETF_QUEUE_NOTIFY"
QUEUE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "notify_queue.json")


def _queue_lock(timeout=15.0):
    """跨進程檔案鎖，確保多支爬蟲並行寫入 notify_queue.json 時不會互相覆寫。"""
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        os.makedirs(os.path.dirname(QUEUE_FILE), exist_ok=True)
        lock = QUEUE_FILE + ".lock"
        deadline = _time.monotonic() + timeout
        fd = None
        while _time.monotonic() < deadline:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                break
            except FileExistsError:
                try:
                    if _time.time() - os.path.getmtime(lock) > 30:
                        os.remove(lock)
                        continue
                except OSError:
                    pass
                _time.sleep(0.05)
        try:
            yield
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                try:
                    os.remove(lock)
                except OSError:
                    pass
    return _cm()


def load_queue():
    try:
        with open(QUEUE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []
    except Exception as e:
        log.warning(f"讀取通知佇列失敗（{e}），視為空佇列")
        return []


def save_queue(entries):
    os.makedirs(os.path.dirname(QUEUE_FILE), exist_ok=True)
    tmp = f"{QUEUE_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=1)
    os.replace(tmp, QUEUE_FILE)


def send_update_notification(code, message, market_cap=0):
    """發送（或排程時暫存）單檔持股更新通知。market_cap＝基金規模（億），用於排序。"""
    if os.environ.get(QUEUE_ENV) != "1":
        return send_telegram(message, silent=True)
    with _queue_lock():
        q = load_queue()
        q.append({
            "code": code,
            "market_cap": float(market_cap or 0),
            "queued_at": _time.strftime("%Y-%m-%d %H:%M:%S"),
            "message": message,
        })
        save_queue(q)
    log.info(f"{code} 持股更新通知已暫存（規模 {market_cap} 億），整輪結束後依規模排序發送")
    return True
