# Opus 音量統一：續跑中心

**目前狀態：428/428 verified，426 檔正規化、2 檔大悲咒豁免，最終稽核無錯誤。** 舊版輸出的開頭底噪複查已完成：386 檔修正、40 檔無需修正、0 error。詳見 [REPORT.md](REPORT.md)、[opening-noise-repair.json](opening-noise-repair.json) 與 [final-audit.json](final-audit.json)。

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

# 舊版輸出：掃描開頭是否有多餘局部增益（不修改音檔）
python3 opus-normalization/repair_opening_noise.py --dry-run

# 先在副本上完整渲染與驗證單一音檔，不覆蓋正式檔
python3 opus-normalization/repair_opening_noise.py --render-only --only '2024年11月11日Tai師父答疑.opus'

# 修正並逐檔驗證所有受影響開頭；已完成且雜湊相符者會跳過
python3 opus-normalization/repair_opening_noise.py --workers 3

# 僅重試未通過驗收的檔案（自動微調整首增益與限幅，不放宽容差）
python3 opus-normalization/repair_opening_noise.py --retry-errors --workers 3

# 增益斜坡邊界的合成音訊回歸測試（使用 DSH workspace Python）
/Users/paul/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3 opus-normalization/opening_repair_self_test.py

# 最終逐檔雜湊、無備份政策、快取與驗收稽核
python3 opus-normalization/final_audit.py
```

需要 NumPy 的自我測試請使用 DSH workspace Python。背景工作必須保留 job ID，結束前收集輸出，不得重複啟動同一工作。

## 開頭底噪防護與舊輸出修復

新版正規化在 `speechnorm` 後使用原始、未放大的訊號作為 `sidechaingate` 活動依據；低活動底噪不會因為 speechnorm 的初始 50 倍增益狀態而變大。自我測試包含非零開頭底噪、安靜語音與完全靜音，避免只測數位靜音而漏掉問題。

舊版輸出沒有原始波形備份，因此 `repair_opening_noise.py` 使用仍保留的原始／處理後 EBU R128 frame 快取，只針對開頭原本低於 −45 LUFS、且局部放大超過全首基準增益至少 6 dB 的 0.5 秒區間收回多餘增益。這不是裁切或整段靜音；有字幕時以第一句字幕時間作為額外邊界，無字幕時在第一個明確活躍的原始 frame 停止。衰減不會在校正 frame 結束前提早釋放；相鄰不同衰減量只在下一 frame 平滑轉換。若二次編碼影響整首響度或峰值，程式會閉迴路微調限幅後增益，必要時加強限幅，但不放宽容差。重新檢查整首響度、true peak、時長、聲道、後續語音及雜湊後才原子替換。詳細逐檔結果見 `opening-noise-repair.json`。

## 驗收條件

- 428 檔全數為 `verified`，沒有 `error`。
- 大悲咒 2 檔為 `exempt` 且輸入、輸出雜湊相同。
- 非豁免輸出符合目標 ±1.5 LU、時長與聲道不變；true peak 不超過原檔 +1 dB，且絕對上限 2.5 dBTP。
- 原檔 LRA ≥ 6 LU 時，活躍安靜語音帧的中位改善量至少 0.5 LU。
- 最後 6 個完整輸出採用文件中明確記錄的 fallback：目標 ±1.75 LU、絕對 true peak ≤2.5 dBTP；逐檔檢查與雜湊驗證後才覆蓋。
- `summary.json` 與 `progress.json` 數量一致，所有目前檔案雜湊通過最終檢查。
