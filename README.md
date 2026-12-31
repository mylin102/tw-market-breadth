<!-- 2026-12-21 Gemini CLI: Updated README with 5-color signal guide, dual schedule, and quality gate details -->
# 台股大盤市場廣度儀表板 (Taiwan Market Breadth)

互動式台股大盤市場廣度網頁，整合台灣加權指數（`^TWII`）與全體上市個股（970+ 檔）廣度指標：

- **線上預覽（GitHub Pages）**：https://mylin102.github.io/tw-market-breadth/

---

## 圖表與指標說明

### 1. 主圖五色疊加訊號（大盤 10/20MA ＋ 台股 Net Highs/Lows）

| 燈號 | 條件 | 盤面意義 |
| :--- | :--- | :--- |
| **深綠（共振多頭）** | 收盤 > 10MA & 20MA 且 `Net > 0` | 指數與個股同步強勢，最順風做多環境 |
| **淺綠（偏多警戒）** | 收盤 > 10MA & 20MA 但 `Net ≤ 0` | 底部翻轉常見權值領漲；高檔出現須防背離 |
| **黃燈（多空轉折）** | 收盤介於 10MA 與 20MA 之間 | 方向未明，觀察或輕倉試單 |
| **淺紅（空頭止跌）** | 收盤 < 10MA & 20MA 但 `Net ≥ 0` | 賣壓收斂、醞釀反彈，避免殺低追空 |
| **深紅（共振空頭）** | 收盤 < 10MA & 20MA 且 `Net < 0` | 指數與個股同步轉弱，保守觀望 |

### 2. 三項市場廣度副圖與右側週線
- **Net Highs / Lows**：全體上市股創高減創低家數（支援即時切換 20 / 60 / 120 / 200 日）。
- **站上均線家數比例（台股版 MMTH）**：支援 20 / 60 / 200 日線，附 50% 紅色多空分界線。
- **漲跌家數比（台股版 ADRN）**：上漲家數 ÷ 下跌家數，附 1.0 平衡線。
- **右側中長期週線趨勢**：13 週與 40 週變色均線（綠線向上＝多頭順風；紅線向下＝逆風控倉）。

---

## 自動更新排程與防呆機制

- **每日雙時段自動更新**（`.github/workflows/update-breadth.yml`）：
  - **週一至週五 台灣時間 15:30（UTC 07:30）**：盤後主排程自動更新。
  - **週一至週五 台灣時間 17:00（UTC 09:00）**：備援補跑（若 15:30 已成功且無新資料，不會重複 commit）。
  - **手動觸發**：可隨時於 GitHub 的 **Actions → Update Taiwan Market Breadth → Run workflow** 一鍵更新。
- **資料品質防呆**（`update_and_build.py`）：
  - 批次下載自動重試（最多 3 次，遞增等待）防止 Yahoo Finance 暫時限流。
  - 寫入 `docs/index.html` 前嚴格驗證：有效統計家數須 `>= 700 檔`、交易日數 `>= 120 天`、且 `^TWII` 日線與週線均完整，未達標則拒絕覆蓋，確保線上網頁不顯示殘缺資料。

---

## 本機手動更新

```bash
taskpolicy -c background python3 update_and_build.py
```

## 費城半導體 (SOX)

- 成分股清單：`us_sox_tickers.csv`，30 檔。
  依 Nasdaq SOX 成分表（資料日 2026-11-02，<https://www.nasdaq.com/docs/global-indexes/SOX>），
  年度調整自 2026-09-21 生效。2026-12-31 以 SOXQ 持股前 25 名（12-29）交叉比對一致。
  指數每年 9 月重組成分、每季調整權重，公司行動也可能造成臨時異動，清單需手動更新。
- `^SOX` 沒有成交量，出貨日與 FTD 以 SOXQ ETF 成交量代理；代理量能缺漏時顯示「無法取得」，不計算。
- 歷史廣度以目前成分股回算，含倖存者偏差。
