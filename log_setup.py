# -*- coding: utf-8 -*-
"""
log_setup.py — 爬蟲日誌的檔案 handler（輪替＋統一放在 logs/）。

原本每支爬蟲 logging.FileHandler("check_and_update_XXXXXA.log") 寫在專案根目錄、永不輪替，
單檔已長到 1MB（00981A、00988A 還共用同一個 check_and_update.log，內容交錯）。
現在每檔各自寫 logs/check_and_update_{代號}.log，超過 1MB 輪替、保留 2 份舊檔（約 3MB 上限）。
只用標準函式庫，爬蟲最前面就能 import。
"""
import logging
import logging.handlers
import os

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")


def crawler_log_handler(code, max_bytes=1_000_000, backups=2):
    os.makedirs(LOG_DIR, exist_ok=True)
    return logging.handlers.RotatingFileHandler(
        os.path.join(LOG_DIR, f"check_and_update_{code}.log"),
        maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
