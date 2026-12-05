# Opus 音量統一：續跑中心

**目前狀態：428/428 verified，426 檔正規化、2 檔大悲咒豁免，最終稽核無錯誤。** 詳見 [REPORT.md](REPORT.md) 與 [final-audit.json](final-audit.json)。

## 範圍與目標

- 正式音檔：`/Users/paul/tai/audio` 下 428 個 `.opus`（不包含本目錄中的備份、測試或暫存檔）。
- 全部 428 檔已完成全長 EBU R128 分析，共約 282.23 小時。
- 最大聲參考：`Tai師父大悲咒108遍.opus`，−7.5 LUFS。
- 依後續指示，檔名含「大悲咒」的 2 檔豁免且保持原檔不變。
- 其餘 426 檔目標：−10.5 LUFS，即相對最大聲參考降低 3 dB。本次明確記錄的換算假設為 Mac 音量鍵每鍵 1.5 dB，共兩鍵。

## 安全與續跑

`progress.json` 是唯一主進度索引；`analysis/`、`plans/`、`verification/` 是各檔完整量測與處理參數快取。每個正式檔必須符合來源 SHA-256，才能進入渲染。

輸出先寫入 `rendered/`，全長重新解碼、量測與檢查後，才以 `os.replace` 原子覆蓋正式檔。依後續明確指示，目前 `backup_policy` 為 `none`：調音量前的 Opus 備份、試算副本與測試音檔均已刪除，後續處理也不再建立原始音訊備份。已完成檔只有在目前 SHA-256 等於紀錄的輸出雜湊時才會跳過。

大型快取與暫存檔不納入 Git。若在新機器缺少快取，先重新執行分析；程式會保留已完成且雜湊正確的檔案。Git 舊歷史已依指示移除，改為只含目前版本的全新短歷史（文件根提交＋分批音檔提交），舊調音量前版本不再由分支保留。

## 指令

在 `/Users/paul/tai/audio` 執行：

```bash
# 查看進度
python3 .cursor/skills/opus-loudness-normalization/scripts/opus_loudness.py status

# 補齊或重新分析（四個平行 FFmpeg 解碼）
python3 .cursor/skills/opus-loudness-normalization/scripts/opus_loudness.py analyze --workers 4

# 隔離自我測試；不會碰正式音檔
python3 .cursor/skills/opus-loudness-normalization/scripts/self_test.py

# 續跑正式處理
python3 .cursor/skills/opus-loudness-normalization/scripts/opus_normalize.py --workers 3

# 僅當進度中有 error 時，以低通重試；已 verified 的檔不會重做
python3 .cursor/skills/opus-loudness-normalization/scripts/opus_normalize.py --workers 3 --retry-errors --lowpass 12000

# 最終逐檔雜湊、無備份政策、快取與驗收稽核
python3 opus-normalization/final_audit.py
```

需要 NumPy 的自我測試請使用 DSH workspace Python。背景工作必須保留 job ID，結束前收集輸出，不得重複啟動同一工作。

## 驗收條件

- 428 檔全數為 `verified`，沒有 `error`。
- 大悲咒 2 檔為 `exempt` 且輸入、輸出雜湊相同。
- 非豁免輸出符合目標 ±1.5 LU、時長與聲道不變；true peak 不超過原檔 +1 dB，且絕對上限 2.5 dBTP。
- 原檔 LRA ≥ 6 LU 時，活躍安靜語音帧的中位改善量至少 0.5 LU。
- 最後 6 個完整輸出採用文件中明確記錄的 fallback：目標 ±1.75 LU、絕對 true peak ≤2.5 dBTP；逐檔檢查與雜湊驗證後才覆蓋。
- `summary.json` 與 `progress.json` 數量一致，所有目前檔案雜湊通過最終檢查。
