# -*- coding: utf-8 -*-
"""notify.py 送出的參數（不連網：攔截 urlopen）。

用法（專案根目錄）：python tests/test_notify.py
"""
import io
import json
import os
import sys
import urllib.error
import urllib.parse

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
os.environ["TELEGRAM_BOT_TOKEN"] = "TEST"
os.environ["TELEGRAM_CHAT_ID"] = "1"

import notify   # noqa: E402

notify._MIN_SEND_GAP = 0
sent = []
fail_first_with = []


class _Resp(io.BytesIO):
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


def fake_urlopen(req, timeout=15):
    fields = dict(urllib.parse.parse_qsl(req.data.decode()))
    sent.append(fields)
    if fail_first_with:
        code = fail_first_with.pop(0)
        raise urllib.error.HTTPError(req.full_url, code, "err", {}, io.BytesIO(b'{"ok":false}'))
    return _Resp(json.dumps({"ok": True}).encode())


notify.urllib.request.urlopen = fake_urlopen


def test_silent_and_no_preview():
    sent.clear()
    assert notify.send_telegram("hello", silent=True)
    f = sent[-1]
    assert f["disable_notification"] == "true"
    assert json.loads(f["link_preview_options"]) == {"is_disabled": True}


def test_default_rings_but_no_preview():
    sent.clear()
    assert notify.send_telegram("digest")
    assert "disable_notification" not in sent[-1] and "link_preview_options" in sent[-1]


def test_400_falls_back_to_basic_fields():
    sent.clear()
    fail_first_with.append(400)
    assert notify.send_telegram("x", silent=True), "去掉額外參數後應該送得出去"
    assert len(sent) == 2 and set(sent[1]) == {"chat_id", "text"}


def test_queue_off_sends_silently():
    sent.clear()
    os.environ.pop(notify.QUEUE_ENV, None)
    notify.send_update_notification("00981A", "msg", 100)
    assert sent[-1].get("disable_notification") == "true"


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok ", name)
    print("OK")
