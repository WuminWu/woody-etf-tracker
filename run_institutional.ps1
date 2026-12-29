# run_institutional.ps1
# ------------------------------------------------------------
# 晚間補抓「三大法人買賣超」分頁的資料（主要是融資融券：證交所約 22:00 才公布，
# 主排程 run_update.ps1 最後一輪是 21:00，抓不到）。
# 跑 institutional.py（最近 5 個交易日缺的部分補齊）、非主動 ETF 日報補發、庫藏股（buyback.py，公司多在傍晚後才公告）、大量持股申報（bigholder_export.py）、投信持股排行（trust_holding_rank.py），有變動才 commit 並 push。
# 由工作排程器 ETF_Tracker_Institutional_Late 在週一～五 22:15、22:45、23:15 呼叫（register_task.ps1 註冊）。
# 日誌：logs\institutional_<日期>.log
# ------------------------------------------------------------

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
if (-not $env:PYTHONIOENCODING) { $env:PYTHONIOENCODING = ":replace" }
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$env:PYTHONUTF8 = "1"
$env:ETF_IF_CHANGED = "1"

$logDir = Join-Path $root "logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$log = Join-Path $logDir ("institutional_{0}.log" -f (Get-Date -Format "yyyyMMdd"))
function Write-Log($msg) {
    $line = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    Add-Content -Path $log -Value $line -Encoding utf8
    Write-Host $line
}
function Write-Out($lines) {
    foreach ($l in @($lines)) {
        $t = if ($l -is [System.Management.Automation.ErrorRecord]) { $l.Exception.Message } else { "$l" }
        if ($t -and $t.Trim() -and $t -ne "System.Management.Automation.RemoteException") { Write-Log "  $t" }
    }
}

Write-Log "===== run_institutional start ====="

# 主排程還在跑（例如卡住被拖到很晚）就不要同時動 git
$marker = Join-Path $logDir "run_in_progress.json"
if (Test-Path $marker) {
    try {
        $m = Get-Content $marker -Raw -Encoding UTF8 | ConvertFrom-Json
        $p = Get-Process -Id ([int]$m.pid) -ErrorAction Stop
        if ($p.ProcessName -match '^(powershell|pwsh)$') {
            Write-Log "run_update.ps1（PID $($m.pid)）還在執行，本輪跳過。"
            exit 0
        }
    } catch {}
}

# git：不跳出任何互動視窗（S4U 沒有桌面）；傳輸停住 60 秒就放棄
$env:GIT_TERMINAL_PROMPT = "0"
$env:GCM_INTERACTIVE = "never"
$gitNet = @("-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=60")
$step = Join-Path $root "run_step.py"

# 同步遠端；連不上就隔 20 秒再試，最多 $tries 次。有未提交的變更、衝突這類再試也一樣的，試一次就停。
function Sync-Git($tries) {
    for ($i = 1; $i -le $tries; $i++) {
        $o = & python $step --timeout 60 -- git @gitNet pull --rebase 2>&1
        $ok = $LASTEXITCODE -eq 0
        Write-Out $o
        if ($ok) { return $true }
        $gitDir = (git rev-parse --git-dir 2>$null)
        if ($gitDir -and ((Test-Path (Join-Path $gitDir "rebase-merge")) -or (Test-Path (Join-Path $gitDir "rebase-apply")))) {
            Write-Out (git rebase --abort 2>&1)
        }
        if ("$o" -match 'unstaged changes|uncommitted changes|CONFLICT|could not apply') { return $false }
        if ($i -lt $tries) { Start-Sleep -Seconds 20 }
    }
    return $false
}

# 有還沒推上去的 commit 就推，包含之前推失敗留下的（只在本輪有新變動時才推的話，要等到下一個交易日）。
# 推失敗多半是開頭沒同步到、遠端已經比較新：同步一次再推。
function Push-Ahead {
    $n = 0
    try { $n = [int](git rev-list --count '@{u}..HEAD' 2>$null) } catch {}
    if ($n -eq 0) { return }
    Write-Out (& python $step --timeout 180 -- git @gitNet push 2>&1)
    if ($LASTEXITCODE -eq 0) { return }
    if (Sync-Git 1) {
        Write-Out (& python $step --timeout 180 -- git @gitNet push 2>&1)
        if ($LASTEXITCODE -eq 0) { return }
    }
    Write-Log "  !! git push 失敗（還有 $n 個 commit 沒上網站，下一輪會再推）"
}

# 同步不了也照跑：下面的資料來源和 GitHub 無關，選股通知更只需要本機資料（2026-12-24 斷線半小時，兩輪都白等）
if (-not (Sync-Git 3)) { Write-Log "  !! git pull 失敗，先用本機的版本繼續，推送前會再同步一次" }

Write-Out (& python $step --timeout 300 institutional.py 2>&1)

# 非主動 ETF 買賣超的 Telegram 日報：三大法人個股晚間才齊時由這一輪補發（已發過的日子自動略過；狀態在 logs\non_active_sent.json，不進 git）
Write-Out (& python $step --timeout 240 non_active_report.py 2>&1)

# 庫藏股：董事會多在收盤後開，21:00 那輪之後才上傳的公告在這裡補
Write-Out (& python $step --timeout 120 buyback.py 2>&1)

# 大量持股申報：top10_shareholders 每晚 22:00 還會再查一次，這裡接它的結果（只讀本機檔案）
Write-Out (& python $step --timeout 60 bigholder_export.py 2>&1)

# 主力買賣超占比：富邦晚更新的日子，來源專案要到 23:30 才有資料，這裡接它（只讀本機檔案）
Write-Out (& python $step --timeout 120 chip_export.py 2>&1)

# digests_nonactive.json：晚間才補發的非主動 ETF 日報會改到它，不一起提交的話工作目錄變髒，下一輪 git pull --rebase 會失敗
$paths = @("institutional/") + @("digests_nonactive.json", "buyback.json", "buyback_history.json", "bigholder.json", "bigholder_recent.json", "bigholder_archive.json", "chip.json" | Where-Object { Test-Path $_ })
git add $paths 2>&1 | Out-Null
git diff --staged --quiet -- $paths
if ($LASTEXITCODE -ne 0) {
    $msg = "Auto-update institutional data {0} (local, late)" -f (Get-Date -Format "yyyy-MM-dd")
    # 只提交這幾個路徑，不會把暫存區裡其他東西一起帶進去
    Write-Out (git commit -m $msg -- $paths 2>&1)
} else {
    Write-Log "無變動，略過提交"
}
Push-Ahead

# 網頁「投信持股」分頁：平常用當天投信買賣超往上累加（約 2 分鐘），隔 7 天全市場重抓一次（約 10 分鐘；
# 超過 --budget 秒就停，下一輪接著抓）。放在最後：這個工作排程上限 15 分鐘，就算被中止也不影響上面的推送。
Write-Out (& python $step --timeout 660 trust_holding_rank.py --daily --budget 420 2>&1)

# 網頁「選股」分頁：用剛更新的股價快取與投信持股重算條件（約 15 秒），所以排在投信持股之後
Write-Out (& python $step --timeout 180 screener.py 2>&1)
# 網頁「個股頁」：同一批資料，每檔股票一份（依代號末兩碼分成 100 包）
Write-Out (& python $step --timeout 180 stock_pages.py 2>&1)
# 更新全站與跨專案新鮮度總線
Write-Out (& python $step --timeout 60 health.py 2>&1)

$paths = @("trust_holding.json", "screener.json", "screener_history.json", "health.json", "stock/" | Where-Object { Test-Path $_ })
if ($paths.Count -gt 0) {
    git add $paths 2>&1 | Out-Null
    git diff --staged --quiet -- $paths
    if ($LASTEXITCODE -ne 0) {
        $msg = "Auto-update trust holding ranking and screener {0} (local, late)" -f (Get-Date -Format "yyyy-MM-dd")
        Write-Out (git commit -m $msg -- $paths 2>&1)
    }
}
Push-Ahead

# 你存的選股條件有新股票符合就發 Telegram（一天最多一則，發送失敗下一輪再試）。放在推送之後：連結點進去要看得到同一份資料。
# 條件清單 screener_watch.json 只在本機，不進 git，所以不必加進 git add。
Write-Out (& python $step --timeout 120 screener_alert.py 2>&1)
Write-Log "===== run_institutional done ====="
