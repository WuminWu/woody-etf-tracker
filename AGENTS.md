# ETF Tracker — AI 接手說明（先讀這份）

> 給「接手這個專案的 AI／工程師」的入口文件，目標是 10 分鐘內知道：這是什麼、怎麼跑、怎麼改、哪裡會踩雷。
> 細節不在這裡重複，直接指向 `交接文件.md`（完整規格，約 1,200 行）與 `更新紀錄.md`（由新到舊的改動史）。
> `CLAUDE.md` 只是 `@AGENTS.md` 的轉接，兩者內容一致；改這份就好。
> 最後驗證：2026-12-31（`python -m pytest -q tests` → 362 passed；追蹤 43 檔，台股 27、海外／混合 16）。

---

## 1. 這個專案是什麼

追蹤台灣**主動式 ETF**（代號 `00xxxA`）每日持股變化的系統：
每個交易日傍晚爬各投信官網的持股 → 算加減碼、成本價、規模／申贖 → 寫 JSON → 推上 GitHub → Cloudflare Pages 自動部署靜態網頁，同時發 Telegram 日報／週報／警示。

- 網站：https://woody-etf-tracker.pages.dev （純靜態：`index.html` + 原生 ES Modules `js/` + `style.css`，無框架無建置）
- Repo：https://github.com/WuminWu/woody-etf-tracker （公開 repo；本機目錄 `D:\Self_Tools\ETF_Tracker`）
- 語言：Python 3.11+（爬蟲／分析）、PowerShell（排程）、原生 JS（前端，無框架無建置）
- 使用者習慣：**全程繁體中文**；完成任務就 commit + push，commit message 用中文寫詳細（做了什麼、為什麼、怎麼驗證）；不 force push。

### 資料怎麼流動

```
各投信官網 ──check_and_update_<代號>.py──▶ holdings/<代號>_holdings_<日>.json（原始快照）
                                      └─▶ data_<代號>.json（最新一天＋前日比較，網頁主資料）
data_*.json ──export_snapshots.py──▶ snapshots/<日>.json（全 ETF 當日持股，歷史查詢用；來源是 Google Sheets）
            ──export_history.py───▶ history.json（個股加減碼歷史 modal）
            ──update_cost_basis.py▶ cost_basis.json（平均成本法的經理人估計成本）
            ──daily/weekly_digest.py─▶ digests*.json ＋ Telegram
            ──etf_reports.py──────▶ etf_reports/<代號>.json（單檔日報週報，由 snapshots 重算）
            ──scale_history.py────▶ scale_history/<代號>.json（網頁點「基金規模」的近一年股價＋規模走勢）
            ──performance.py──────▶ performance.json（首頁績效排名：各期間含息報酬、大盤報酬指數、除息紀錄與預告）
證交所／櫃買 ──institutional.py───▶ institutional/<日>.json（三大法人、融資融券、期貨留倉）
券商估計持股 ─trust_holding_rank.py▶ trust_holding.json（全市場投信持股比例，網頁「投信持股」分頁）
公開資訊觀測站 ─buyback.py───────▶ buyback.json（正在實施的庫藏股）＋buyback_history.json（2000 年起全部案件）
本機 top10_shareholders 專案 ─bigholder_export.py▶ bigholder.json（大量持股申報，持股 >5%）
本機 主力買賣超流通股占比 專案 ─chip_export.py▶ chip.json（主力買賣超占自由流通股本的排名與摘要）
公開資訊觀測站月營收 ─revenue.py──▶ price_cache/revenue/；交易所處置公告 ─disposal.py─▶ price_cache/disposal.json（都只給選股用，不進 git）
以上全部 ─screener.py────────────▶ screener.json（每檔股票符合哪些選股條件）＋screener_history.json（每週樣本，網頁算歷史成績）
            ─stock_pages.py─────────▶ stock/<代號末兩碼>.json（個股頁：一檔股票的 ETF、法人、大戶、庫藏股、申報）
投信投顧公會 ─sitca_funds.py──▶ sitca_funds.json（一般基金每月前十大持股；個股頁推估一般基金持有用）
被動 ETF 官網 ─passive_holdings.py▶ passive_snapshots/<日>.json（規模>=500 億的 15 檔）
```

**Google Sheets 是中間資料庫**（`sheets_helper.py`）：爬蟲把每日持股寫進試算表，`export_*.py` 再從試算表匯出 `snapshots/`、`history.json`。沒有 `google_sa.json` 時這些匯出會被跳過（見 §7）。

---

## 2. 目錄速查

| 路徑 | 用途 |
|---|---|
| `etfs.json` | ★**ETF 清單唯一來源**（陣列順序＝爬蟲執行順序；網頁、排程、摘要全讀它）。欄位說明在 `etf_registry.py` 檔頭 |
| `etf_registry.py` | 讀 `etfs.json`；直接執行會印出要跑的爬蟲清單 |
| `check_and_update_<代號>.py` | 每檔 ETF 一支爬蟲，只含「因來源而異」的抓取／解析；共通邏輯在 `etf_core.py` |
| `etf_core.py` | ★共用核心：`FundConfig`、`build_data_json`、`get_price`、單檔通知文字、`load_prev_holdings` |
| `capitalfund.py` `tsit.py` `fsitc.py` `jpm.py` `ab.py` `allianz.py` `t0_common.py` | 同一投信多檔共用的來源模組 |
| `sanity.py` | 持股合理性檢查（解析異常會被擋下不寫檔，`--allow` 放行；退件放 `logs/rejected/`） |
| `redemption.py` | 「賣超是不是贖回造成的」（日報與單檔日報）＋週報的近 2 個月淨贖回排行 |
| `tw_calendar.py` / `holidays.json` / `tw_holidays_twse.json` | **交易日與休市日的唯一來源**；別在別處另存假日表 |
| `tw_prices.py` | 證交所／櫃買官方收盤價（快取 `price_cache/`，不進 git） |
| `market_utils.py` | 海外代號 → yfinance 後綴／幣別；沒對照的市場碼股價當 0 並發一次 Telegram（不會誤當美股查） |
| `notify.py` / `send_queued_notifications.py` | Telegram 發送（節流、429 重試）；單檔通知先排隊、整輪結束依規模排序發 |
| `digest_view.py` | ★每日日報的內容（台股、海外共用）：重點、買賣超明細、幾家投信一起買、近 5 日、產業。`daily_digest.py` 只管蒐集、存檔、發送；週報仍用 `daily_digest.render_digest` |
| `sectors.py` | 個股 → 產業對照（日報、週報）；新標的常出現時補這裡 |
| `daily_digest.py` `weekly_digest.py` `big_move_alert.py` `fund_flow_alert.py` | 日報／週報／快速建倉警示／折價與大量贖回警示 |
| `institutional.py` | 三大法人（T86、融資融券、期貨）→ `institutional/` |
| `trust_holding_rank.py` | 全市場投信持股比例排行＋回檔驗證 → `trust_holding.json`。每 7 天全市場重抓券商頁（`ZCL_HOSTS`，富邦 2026-12-30 停站後改永豐／元富），其他日子用 `institutional/` 的投信買賣超累加；**遇到人機驗證就停抓，不答題、不換站繞過、不調快**；快取在 `price_cache/trust_hold/` |
| `buyback.py` | 庫藏股：網頁「庫藏股」分頁與歷史資料庫（只增不刪）。`active_on(日期)` 回傳當天已公告、還在買回期間的案件，回測／選股用 |
| `screener.py` | 網頁「選股」分頁。條件定義只有一份（`CONDS` 的門檻清單＋`features()` 的數值），今天的清單和歷史成績共用；`--report` 印每個條件的成績。改 `CONDS` 會自動重算歷史樣本；只改 `features()` 的算法要自己跑 `--history` |
| `revenue.py` | 每月營收（公開資訊觀測站）→ 選股的營收條件。固定從次月 10 日期限後的下一個交易日才換月；快取 `price_cache/revenue/`。`python revenue.py 2383` 印某檔 |
| `disposal.py` | 處置股：誰在處置、還有幾個交易日出關 → 選股的處置條件；快取 `price_cache/disposal.json` |
| `screener_longtest.json` | 網頁「長期驗證過的組合」的固定數字，由本機研究程式（`price_cache/longtest/`）產生，不在排程裡。作法、結果與淘汰清單見 `選股回測紀錄.md`；**再找新條件前先看它，別重測已淘汰的** |
| `screener_live.py` | 上面那幾組「上線之後」（2026-12-25 起）的真實成績，由 `screener.py` 每天算進 `screener.json` 的 `live`，網頁和通知直接顯示它的 `text`。規則上線時就定死，**不要為了好看去改**；`python screener_live.py 2025-12-01` 可換起算日核對 |
| `stock_pages.py` | 網頁「個股頁」的資料（`stock/`，100 包＋`index.json`）；`python stock_pages.py 2383` 印某檔。特徵和 `screener.Data` 共用 |
| `trust_view.py` | 每檔股票的投信現況與期間拆解（`stock/*.json` 的 `fl`，`stock_pages.py` 呼叫）：主動／被動／一般基金的目前持有與加減碼狀況，股票搜尋分頁和個股頁顯示；`python trust_view.py 6223` 印某檔。停損週定義與比例也在這裡 |
| `sitca_funds.py` | 公會基金每月持股前十大（一般基金，不含 ETF）→ `sitca_funds.json`；排程每天跑、有新月份才抓 |
| `sitca_digest.py` | 公會有新月份時發一則 Telegram（一般基金加減碼最多的股票）；已發月份在 `last_sitca_digest.txt`，`--preview` 只印不發 |
| `stop_study.py` | 停損週之後還會賣多少的比例怎麼來的（`trust_view.STOP_BUCKETS`）；手動跑，不在排程 |
| `screener_alert.py` | 使用者存的選股條件有新股票符合就發 Telegram（晚間那輪呼叫）。條件在本機的 `screener_watch.json`，**私人設定，不可提交，也不要寫進文件或 commit** |
| `buyback_study.py` | 庫藏股當選股條件的檢驗，結果寫進 `buyback.json` 的 `study`；手動跑，不在排程（重抓股價要加 `--refresh`，約 4 分鐘） |
| `bigholder_export.py` | 網頁「大量持股申報」分頁。不自己抓：讀隔壁專案 `D:\Self_Tools\top10_shareholders\data\bigholder.json`（它每小時查公開資訊觀測站並發 Telegram）轉成 `bigholder.json`；它解析不出來的再用 `D:\Self_Tools\大股東申報交易\acquire.py` 補。`top10_shareholders` 的追蹤名單是私人的，**不可輸出**（本 repo 與網站都公開） |
| `chip_export.py` | 網頁「主力買賣超占比」分頁。不自己抓也不自己算：子行程跑隔壁私人專案 `D:\Self_Tools\主力買賣超流通股占比\web_export.py`（印 JSON、不連網）存成 `chip.json`。公式只在那邊，要改排名規則去那邊改；那邊的持股清單不會輸出 |
| `non_active_flow.py` `non_active_report.py` | 投信買賣超扣掉主動／被動 ETF 的「殘留」分析與日報（偏空名單含 ✂疑似停損標記） |
| `sync_corp_actions.py` → `stock_splits.json` / `stock_splits.py` | 官方配股／分割／面額變更／減資倍數（排程在爬蟲前同步）；凡是跨日比股數的地方都要經 `stock_splits.rebase()` |
| `trust_flow.py` | 某幾檔個股一段期間的投信拆解（主動／被動／殘留）＋賣方估成本與判讀 |
| `foreign_flow.py` | 個股外資賣壓與下跌歸因：β×大盤、三大法人分月、外資持股%／借券／融資、全市場名次（連網，快取 `price_cache/foreign/`） |
| `scale_history.py` | 每檔 ETF 近一年「收盤價＋單位數＋規模」→ `scale_history/`。投信數字以前的日子用集保每週單位數估（來源欄 1）；集保只能回查一年，`--backfill` 才連線 |
| `performance.py` | 首頁績效排名（今年以來／近 1 週～1 年／去年全年）→ `performance.json`。**含息**：官方收盤價＋除息參考價再投入，大盤用報酬指數；今年掛牌的從 `etfs.json` 的發行價算。單檔通知與標頭的 YTD 也用它的 `year_base()`，三處同一個數字。歷年全年成績存在 `performance_years.json`（只增不刪，下市的 ETF 靠它）；清算分配金額手填在 `liquidations.json`。`python performance.py 00981A` 印某檔 |
| `passive_holdings.py` `passive_rebalance.py` `passive_aum_watch.py` | 被動 ETF 持股存檔、換股紀錄、規模門檻監控 |
| `onboard_etf.py` | 新 ETF 上線：用基準日持股一次建好 `data_*.json` 與成本價 |
| `run_update.ps1` | ★本機每日主排程腳本（正式生效） |
| `run_institutional.ps1` / `run_watchdog.ps1` / `register_task.ps1` / `setup_new_machine.ps1` / `run_hidden.vbs` | 晚間補抓、新鮮度看門狗、註冊排程、換機重建、隱藏啟動器 |
| `run_scrapers.py` | 依投信來源分組並行跑全部爬蟲（先預熱 `tw_prices`、同投信串行防 WAF、跨投信 5 組並行） |
| `export_latest_bundle.py` | 將 43 檔 `data_00*A.json` 聚合為單檔 `latest_bundle.json`（消滅前端 43 支 fetch） |
| `health.py` | 全站與跨專案新鮮度總線 → `health.json`（看門狗 `check_data_freshness.py` 與前端異常點共用） |
| `run_step.py` / `run_summary.py` | 每步逾時保護／整輪結果通報 |
| `build_site.py` | 網站發布白名單 → `dist/`，並自動對 `style.css` 與 `js/main.js` 注入 content-hash 破快取（新增網頁會 fetch 的檔案要加進它的 `OPTIONAL`/`GLOBS`） |
| `index.html` `js/` `style.css` | 前端（原生 ES Modules：`js/main.js`、`js/core/*`、`js/modals/*`、`js/tabs/*`，非首頁分頁按需動態 `import()`） |
| `tests/` | pytest（362 項）＋ golden master（`golden_master.py`、`reference_snapshot.json`） |
| `.claude/skills/` | 兩個專案內 skill：`etf-holder-flow`、`non-active-flow`（見 §6） |
| `.github/workflows/` | 備援／監控 workflow（見 §4） |
| `logs/` `price_cache/` `dist/` `.env` `google_sa.json` | **不進 git**（日誌、快取、建置產物、機密） |

大量資料目錄：`holdings/`（~3,500 檔原始快照）、`snapshots/`、`institutional/`、`passive_snapshots/`、`etf_reports/`、`scale_history/`。**不要整個目錄讀進來**，用 Grep／指定日期讀。

---

## 3. 日常指令

```powershell
# 環境（一次）
pip install -r requirements.txt -r requirements-dev.txt
python -m playwright install chromium

# 跑單檔爬蟲（會寫 data_*.json／holdings／Sheets／發 Telegram；已抓到當日就直接結束）
python check_and_update_00981A.py

# 列出排程會跑哪些爬蟲
python etf_registry.py

# 測試（改到 .py／etfs.json 之前後都要跑；不連網）
python -m pytest -q tests
python tests/golden_master.py --mode wired --out $env:TEMP\now.json --sandbox $env:TEMP\sb
python tests/cmp_snapshots.py tests/reference_snapshot.json $env:TEMP\now.json

# 本機看網頁（launch.json 已設好 etf-tracker，port 8760；避開 insider 8765／chips 8766／bias 8780）
python -m http.server 8760 --directory D:\Self_Tools\ETF_Tracker
# 模擬 Cloudflare 的發布內容
python build_site.py; python -m http.server 8767 --directory dist

# 手動觸發整輪排程 / 看狀態
Start-ScheduledTask -TaskName "ETF_Tracker_Daily_Update"
Get-ScheduledTask -TaskName "ETF_Tracker_Daily_Update" | Get-ScheduledTaskInfo
```

常用分析（也可直接問 skill，見 §6）：

```powershell
python non_active_flow.py [--date 2026-12-17] [--min 2 --top 30]    # 投信買賣超殘留
python passive_rebalance.py --list                                   # 被動 ETF 換股公告
python trust_flow.py 2308 6531 [--since 2m] [--no-daily]            # 個股投信拆解：誰在買賣、是不是停損
python foreign_flow.py 2308 6223 [--since 2m]                       # 外資賣壓＋下跌歸因（大盤／外資／投信）
python trust_holding_rank.py [--top 100 --min-cap 100] [--rescan]   # 投信持股比例排行＋回檔驗證（全市場重抓約 10 分鐘）
python buyback.py 2474                                               # 某檔歷次庫藏股；--asof 2026-06-30 看那天正在實施的清單
python screener_alert.py --add "<選股頁網址>"                           # 存一組選股條件，每天有新符合的就通知；--list、--remove N、--dry-run
python .claude/skills/etf-holder-flow/scripts/holder_flow.py 6531 --since 30d   # 某檔個股被哪些主動 ETF 買賣
python period_flow_report.py / active_flow_analysis.py              # 研究用，不在排程
```

**注意**：直接跑爬蟲＝真的寫檔＋發 Telegram＋寫試算表。只想試跑請設環境變數 `ETF_NO_TELEGRAM=1`、`ETF_NO_SHEETS=1`（`backup_dry_run.py` 就是這樣做的），或在暫存複本裡跑。

---

## 4. 排程與自動化（誰在什麼時候跑）

**正式生效的是本機 Windows 工作排程器**（2026-06-16 起；GitHub Actions cron 常延遲數小時甚至跨午夜寫錯日期，所以停用）：

| 工作排程名稱 | 時間 | 內容 |
|---|---|---|
| `ETF_Tracker_Daily_Update` | 週一～五 18:00–21:00，每 30 分鐘 | `run_update.ps1`：全部爬蟲 → 成本價 → 匯出 → 單檔日報 → **先推一次網站** → 單檔通知 → 日週報 → 三大法人 → 庫藏股 → 公會基金持股 → 選股 → 個股頁 → 公會月報摘要 → 大量持股申報 → 主力買賣超占比 → 被動 ETF → 殘留日報 → sanitize → commit → push |
| `ETF_Tracker_Institutional_Late` | 週一～五 22:15／22:45／23:15 | `run_institutional.ps1`：補抓融資融券（證交所約 22:00 才公布）與傍晚後才公告的庫藏股、大量持股申報、主力買賣超占比＋更新投信持股排行（`trust_holding_rank.py --daily`）與選股條件、發選股通知（`screener_alert.py`） |
| `ETF_Tracker_Freshness_Watchdog` | 每天 22:30 | `run_watchdog.ps1`：資料落後就發 Telegram |

`run_update.ps1` 的設計重點（改它之前先看懂）：
- **idempotent**：一天被呼叫 7 次沒問題；已抓到當日的爬蟲直接結束、digest 有 marker 防重發。
- 守門：本機時間 < 14:00 跳過、週末跳過、休市日（讀 `holidays.json`）跳過。
- 每步經 `run_step.py` 有逾時（預設 240 秒）；爬蟲階段超過 18 分鐘，剩下的留給下一輪；上一輪卡住 >40 分鐘會被強制結束並通知。
- 流程最後 `git add`（明確列檔）→ 有 staged 變動才 commit（`Auto-update ETF holdings <日> (local)`）→ 有未推送 commit 就 push。**新增會被排程寫出的檔案／目錄，必須同步加進 `run_update.ps1` 的 `git add` 清單，且若 `run_institutional.ps1` 也會寫它，兩邊都要加**，否則工作目錄變髒會讓下一輪 `git pull --rebase` 失敗。
- `.ps1` **必須存成 UTF-8 with BOM**，否則 Windows PowerShell 5.1 把中文當 ANSI 而 parser 報錯。
- Python 在 cp950 主控台印 emoji 會爆；排程已設 `PYTHONIOENCODING=:replace`，自己手動跑記得 `$env:PYTHONIOENCODING="utf-8"`。

**GitHub Actions**（`.github/workflows/`）：
- 自動：`tests.yml`（改到程式碼就跑 pytest＋golden master）、`heartbeat.yml`（交易日 23:00 若本機沒推 commit 就警報，抓「整台電腦停擺」）、`backup_dry_run.yml`（每月第一個交易日試跑雲端備援）、`check_managers.yml`（每月 1 日查經理人異動）。
- 手動備援（cron 已註解）：`daily_update.yml`、`daily_update_00988A.yml`、`price_update.yml`（⚠️ yfinance 在 runner 上會被限流寫入 NaN，慎用）、`force_sync.yml`。電腦長期掛掉時，取消 `schedule:` 註解即可讓雲端頂著；新機器就位後要註解回去，避免兩邊重複 push。

---

## 5. 常見任務 SOP

### 5.1 新增一檔 ETF
詳見 `交接文件.md`「新增 ETF 步驟」。濃縮版：
1. 找最像的 `check_and_update_*.py`（來源類型 A–Q 對照表在交接文件開頭）複製成 `check_and_update_<新代號>.py`，改常數與 `CFG = FundConfig(...)`。**一定要驗證官網的資料日期**：拿不到或不是預期持股日就不寫入、發「⏳ 尚未更新」，**絕不拿今天或前一交易日頂替**。
2. `etfs.json` 加一筆（`code/name/fullName/shortName/group/t1/ipo/dist/risk/riskVerified`，海外型 `group="overseas"`，持股日晚一天的 `t1=true`）。
3. 前端資源由 Cloudflare Pages 執行 `python3 build_site.py` 自動注入 content-hash，不需手動改 `?v=`。
4. 掛牌當天要看到持股：先存好 `holdings/<代號>_holdings_<基準日>.json`，再 `python onboard_etf.py <代號> <基準日> --aum <淨資產元> --units <單位數> --dry-run`，確認後去掉 `--dry-run`。接的是早就掛牌的 ETF，另跑 `python scale_history.py --backfill <代號>` 補走勢圖的歷史。
5. 跑 `python -m pytest -q tests`（`test_registry.py` 會檢查 etfs.json 與爬蟲檔一致），commit + push。
- `dist.freq` 決定網頁推估的下次除息日（`performance.guess_next`：上一次除息日＋頻率；沒配過才看 `months`／`day`），別留「待確認」。資產配置要在 `alloc_sources.REGISTRY` 登記，沒登記就不顯示。
- `ipo` 的發行價要查證，不是每檔都 10 元（00998A 是 15 元），YTD 從它算起。
- 現況：上市、上櫃的**股票型**主動式 ETF 已全部接完（2026-12-25 盤點）；債券型（D 系列 8 檔）不追蹤。

### 5.1b ETF 清算下市
1. **最後交易日當晚的排程跑完**再動（`performance.py` 才會記到最後一天的成績）。
2. `etfs.json` 拿掉那一筆、刪 `check_and_update_<代號>.py`（同投信共用模組留著），跑測試，commit + push。
3. 歷年成績不用處理：`performance_years.json` 會讓它留在排名上。**這個檔只增不刪，別清**；只有誤加的代號才手動刪。
4. 清算分配金額公告後，填進 `liquidations.json`：`{"00405A": 7.8}`（**每單位**實拿，分次分配填合計），commit + push。下市那年的最後一筆價格會改用它，網頁標「含清算」，下次排程生效。`scale_history/<代號>.json` 要留著（最後收盤價從那裡讀）。

### 5.2 改前端
- 原生 ES Modules（`js/main.js`、`js/core/*`、`js/modals/*`、`js/tabs/*`），零建置步驟；Cloudflare Pages 已切為 `python3 build_site.py` → `dist`（已設 `SKIP_DEPENDENCY_INSTALL=true` 跳過 `pip install`，每次部署 ~16 秒），建置時會自動對 `style.css` 與 `js/main.js` 注入 content-hash 破快取。
- 清單裡的股票代號一律用 `stockBtn(code)` 輸出，點了就會開個股頁（不必自己綁事件）。
- 網頁 fetch 新檔案 → 同步加進 `build_site.py`（`tests/test_build_site.py` 會檢查）。
- 驗證：起 `python -m http.server 8760`，桌面與 375px 手機都看過，檢查 console 無錯誤。
- 網址 hash 狀態例：`#tab=digest&dtype=etf_daily&detf=00981A&ddate=2026-12-18`。分頁 id（`data-tab`）：`holdings`（持股）、`cross`（交叉比對）、`search`（股票搜尋，`q=2383` 直接查，下方是投信買賣狀況）、`screen`（選股，`sc=bb,etf:3` 帶條件與門檻）、任何分頁加 `stock=2383` 會開個股頁、`common`（共同加減碼）、`digest`（每日分析）、`inst`（三大法人）、`trust`（投信持股）、`buyback`（庫藏股）、`insider`（大股東申報）、`bigholder`（大量持股申報）、`mainforce`（主力買賣超占比）、`chips`（籌碼）、`bias`（乖離）；YTD 排名在首頁。

### 5.3 改共用邏輯（`etf_core.py`、`sanity.py` 等）
- 這些影響全部爬蟲。先跑 golden master（§3）：輸出變了而且「應該」變，才重新產生 `tests/reference_snapshot.json`，並在 commit 說明原因。
- 雲端 Tests workflow 只在 `.py`、`etfs.json`、`tests/`、requirements 變動時觸發。

### 5.4 補資料／修壞資料
- 某天漏抓：開機後 `Start-ScheduledTask -TaskName ETF_Tracker_Daily_Update`；需要補過去的日子見 `backfill_day.py`、`backfill_gap.py`、`backfill_digests.py`、`backfill_cost_basis.py`、`force_sync_to_sheets.py --dedup`。
- `data_*.json` 出現 NaN／Inf（非法 JSON 會讓網頁整頁掛掉）：`python sanitize_data.py`。
- 試算表與本機對不上：`sheets_reconcile.py`（排程會自動補寫失敗的日子）。
- 休市日更新：`sync_tw_holidays.py` 在證交所公布次年假日時自動匯入；颱風假等臨時休市要手動在 `tw_calendar.py` 的 `TW_HOLIDAY_REASONS` 加一行。

### 5.5 換機／災難復原
`交接文件.md`「換機 / 災難復原」：clone → 放回 `.env`、`google_sa.json`、`screener_watch.json`（選股通知的條件，沒有就跳過） → 設 git 認證 → `powershell -ExecutionPolicy Bypass -File setup_new_machine.ps1`；舊機器要 `Unregister-ScheduledTask`。機密檔另有雲端備份（位置寫在交接文件）。

---

## 6. 專案內 Skill（問到這類問題就用）

| Skill | 何時用 | 入口 |
|---|---|---|
| `etf-holder-flow` | 「6531 被哪些主動 ETF 持有」「X 月 X 日以來誰在加減碼」「賣壓是誰造成、還會賣多少」「某股投信在賣什麼、是不是停損」「某股為什麼跌、是不是外資在賣」 | `.claude/skills/etf-holder-flow/SKILL.md` ＋ `scripts/holder_flow.py`、專案根的 `trust_flow.py`、`foreign_flow.py` |
| `non-active-flow` | 「今天投信買賣超不是主動 ETF 買的有哪些」「大跌是誰賣的」「殘留買賣超」 | `.claude/skills/non-active-flow/SKILL.md` ＋ 專案根的 `non_active_flow.py` |

不是 Claude Code 的 AI：直接讀 SKILL.md 當操作手冊即可，裡面有完整的調查流程與判讀規則。單位一律用**張**（1 張 = 1000 股）與**億**，結論先講、再給表。

---

## 7. 機密、環境與安全

- 兩個機密檔**不在 git**：`.env`（`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`）與 `google_sa.json`（Google 服務帳戶金鑰；`run_update.ps1` 會把內容塞進環境變數 `GOOGLE_SHEETS_CREDENTIALS`）。**不要把它們的內容貼進對話、commit 或 log。**
- repo 是**公開**的：不要 commit 任何憑證、`.env`、`logs/`。`.gitignore` 已擋，但 `git add` 請列明確路徑，不要 `git add -A`（工作目錄常有 `chart_*.png` 等暫存圖）。
- 沒有 `google_sa.json`／Telegram 憑證時：爬蟲仍能抓、寫本機 JSON；Sheets 寫入與匯出會被跳過、Telegram 會失敗並記 log。
- 外部請求只打公開資料來源（投信官網、證交所、櫃買、yfinance），不需要任何 API key。

---

## 8. 已知地雷（踩過的，別再踩）

1. **日期驗證是最高原則**：資料來源給的日期若不是預期的交易日，寧可不寫、發未更新通知。曾因頂替日期寫入帶 NaN 股價的資料而讓網頁整頁掛掉（2026-08-28）。
2. **交易日／休市日只信 `tw_calendar.py`**。假日表曾在 17 支爬蟲各存一份，漏更新造成真實缺資料（2026-09-13）。
3. 各投信日期語意不同：群益輸入 D 回傳 `prev_trading_day(D)`，要抓當日持股得填下一個交易日；Nomura `NavDate` 是斜線格式，必須 `.replace("/", "-")` 否則被當子目錄；安聯 `PCFDate` 是下週籃子日期，不是 NAV 日期；海外型（`t1`）持股日是前一交易日。
4. **Telegram**：不要用 `parse_mode=HTML`（股名有特殊字元會 400）；週五訊息量大會觸發洪水保護，`send_telegram` 已內建節流與 429 重試，別繞過它。
5. 不要在爬蟲裡呼叫 `git push`；統一由 `run_update.ps1` 最後 commit／push。
6. `update_prices.py` 只能寫價格相關欄位（`etfPrice/ytd/priceChange/prevPrice/priceDate`），**不能動 `totalShares`、`lastUpdate`**（只由各爬蟲寫）。
7. AUM／發行單位數一律用官網（XLSX 表頭或 API），**不要用 yfinance**（台灣 ETF 常回 0）。
8. 安聯 API 需在 Playwright session 內攔截 XHR（CSRF）；中信（CTBC）headless 會被 WAF 擋，用純 HTTP + AuthToken；`tsit.py` 解析要掃全部 `<tr>`。
9. 被動 ETF 的「換股／配息變現／實物申購」也會出現在投信買賣超，**不等於看壞**；判讀細節在 `non-active-flow` skill。一般基金沒有每日持股，「疑似停損」只能標示為推測。
10. 前端 fetch 資料檔用 `{ cache: 'no-cache' }`，不要再加 `?t=` 或 `no-store`：每次都會跟伺服器確認有沒有新版，沒變就 304 不重下載（Cloudflare 的 ETag 是內容雜湊）；任一單檔 fetch 失敗不能拖垮 `Promise.all`（要有 `.catch(() => null)`）。
11. **三大法人傍晚是初版，21:00 後才抓**：投信買賣金額之後只增不減（30 天全部被補，推測是綜合帳戶 18:00 才分配完）。`institutional.py` 當天 `FETCH_HOUR`（21）前整天不抓，庫藏股／選股／個股頁的收盤價與法人在那之前沿用前一天。22:15 再核對一次，還有更新會覆蓋並記在當天檔案的 `revised`（出現就代表 21:00 不夠晚）。之後對最近 3 個交易日回頭核對覆蓋；更舊的用 `--since <日> --recheck`。共同基金持股另可查投信投顧公會（IN2629 月前十大／IN2630 季持股）。

12. **跨日比股數一定要換算配股／分割**（`stock_splits.rebase()`）。股票股利很常見（信驊、京元電、元大金…），緯穎 9/2 是 ×2.9828；沒換算會被記成大加碼、估成本失真。倍數由 `sync_corp_actions.py` 自動同步；官方漏的直接加進 `stock_splits.json`（同步不會刪）。新寫任何「今天股數 − 前天股數」的程式都要套。

13. **算 ETF 增減要用 `buyback.etf_changes()`**：`snapshots/` 只列還持有的股票，直接加總 `diffShares` 會漏掉整檔賣光的。

14. **期貨口數要各月份合計再比**（`asset_allocation.merge_futures`）：結算前後同一契約有兩個月份，逐筆比會把轉倉當成加減碼（00406A 12/16 實際 −750 口，曾記成 +4,220）。

15. **「幾家一起買」要算投信、不是算 ETF**（`etf_registry.houses()`）：同投信的多檔常買同一批。新投信要加進 `HOUSES`。

---

## 9. 待辦／現況備忘（會過期，以 `更新紀錄.md` 為準）

- 尚未追蹤：債券型主動式 ETF（上市 00982D／00983D／00984D，上櫃 00980D／00981D／00985D／00986D／00987D）。
- 被動 ETF 持股存檔目前 15 檔（規模 >= 500 億）；`passive_aum_watch.py` 會在新的 ETF 突破門檻時通知。
- 修改完成的標準收尾：跑測試 → 前端有改就實際開網頁驗證 → 在 `更新紀錄.md` 最上方加一則（日期、做了什麼、為什麼、怎麼驗證）→ 重大規格變動同步更新 `交接文件.md` → 中文 commit message → push。

---

## 10. 文件地圖

| 文件 | 讀它來… |
|---|---|
| **本檔 `AGENTS.md`** | 快速上手、SOP、地雷 |
| `交接文件.md` | 完整規格：各 ETF 資料來源細節、Sheets 欄位、`data_*.json` 格式、Telegram 格式、重構與 golden master 說明、FAQ 大表（用 Grep 找關鍵字，別整份讀） |
| `更新紀錄.md` | 每次改動的來龍去脈（為什麼這樣設計、驗證結果）；由新到舊 |
| `選股回測紀錄.md` | 2011–2026 選股條件與台股事件的長期回測：方法、過關與淘汰的條件 |
| `.claude/skills/*/SKILL.md` | 兩個分析 skill 的操作手冊 |
| 各 `.py` 檔頭 docstring | 該模組的設計理由與用法（這個專案的 docstring 寫得很完整，改之前先讀） |
