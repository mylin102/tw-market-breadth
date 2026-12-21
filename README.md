# 台股大盤市場廣度儀表板 (Taiwan Market Breadth)

互動式台股大盤市場廣度網頁，整合台灣加權指數（`^TWII`）與全體上市個股廣度指標：

- **五色疊加訊號**：大盤 10MA/20MA 與台股創高/創低家數共振判定（深綠／淺綠／黃／淺紅／深紅）
- **Net Highs / Lows**：上市台股創高減創低家數（支援 20 / 60 / 120 / 200 日切換）
- **站上均線比例（台股版 MMTH）**：支援 20 / 60 / 200 日線，附 50% 多空分界線
- **漲跌家數比（台股版 ADRN）**：附 1.0 漲跌平衡線
- **中長期週線趨勢**：13 週與 40 週變色均線

## 線上預覽
- GitHub Pages: https://mylin102.github.io/tw-market-breadth/

## 自動更新排程
- **週一至週五 台灣時間 15:30（UTC 07:30）** 由 GitHub Actions 自動抓取收盤資料並重新產出 `docs/index.html`。
- 也可在 GitHub 的 **Actions → Update Taiwan Market Breadth → Run workflow** 手動立即更新。
