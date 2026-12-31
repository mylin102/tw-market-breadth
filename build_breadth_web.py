"""
Static HTML generator for the Taiwan (and multi-market) Market Breadth Web Dashboard.

2026-12-21 Gemini CLI: Created to generate a self-contained, GitHub-Pages-ready
interactive HTML preview (`docs/index.html`) using Plotly.js, reusing the exact
breadth calculations from `market_breadth.py`.
"""

import argparse
import json
import os
import sys
import numpy as np
import pandas as pd

from market_breadth import calculate_market_breadth, resolve_breadth_db_path, compute_ftd_dd


# 2026-12-21 Gemini CLI: Market metadata table (config-driven, no hardcoded fallbacks inside logic)
MARKET_META = {
    "TW": {
        "index_ticker": "^TWII",
        "title": "台股大盤市場廣度儀表板",
        "subtitle": "台灣加權指數 (TWSE) · 上市全市場統計",
    },
    "SP500": {
        "index_ticker": "^GSPC",
        "title": "S&P 500 市場廣度儀表板",
        "subtitle": "S&P 500 Index (^GSPC)",
    },
    "NASDAQ": {
        "index_ticker": "^NDX",
        "title": "NASDAQ 100 市場廣度儀表板",
        "subtitle": "NASDAQ 100 Index (^NDX)",
    },
    "SOX": {
        "index_ticker": "^SOX",
        # Yahoo 的 ^SOX 沒有成交量，出貨日/FTD 改用追蹤同一指數的 SOXQ 成交量
        "volume_ticker": "SOXQ",
        "title": "費城半導體市場廣度儀表板",
        "subtitle": "PHLX Semiconductor Index (^SOX) · FTD/DD 量能以 SOXQ ETF 成交量代理",
    },
}


def _clean_series(series):
    """Convert pandas Series to JSON-safe list (NaN -> None, rounded floats)."""
    out = []
    for v in series:
        if pd.isna(v) or np.isinf(v):
            out.append(None)
        else:
            out.append(round(float(v), 4))
    return out


def _parse_roc_date(roc_str):
    """Convert TWSE ROC date string (e.g. '115/12/21') to pandas.Timestamp."""
    parts = str(roc_str).strip().split("/")
    if len(parts) != 3:
        return None
    year = int(parts[0]) + 1911
    return pd.Timestamp(year=year, month=int(parts[1]), day=int(parts[2]))


def _supplement_twii_from_twse(index_df):
    """
    2026-12-22 Gemini CLI: Yahoo Finance ^TWII frequently lags TWSE by 1+ trading days.
    Supplement missing recent OHLCV rows from TWSE official MI_5MINS_HIST + FMTQIK APIs,
    scaling volume against the latest overlapping day so FTD/DD volume comparisons stay exact.
    """
    try:
        import requests

        ohlc_resp = requests.get(
            "https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?response=json", timeout=10
        ).json()
        vol_resp = requests.get(
            "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json", timeout=10
        ).json()

        vol_map = {}
        for row in vol_resp.get("data", []) or []:
            dt = _parse_roc_date(row[0])
            if dt is not None:
                vol_map[dt] = float(str(row[1]).replace(",", ""))

        # Compute volume scale factor on latest overlapping trading day between Yahoo and TWSE
        vol_scale = 1.0
        if index_df is not None and not index_df.empty and "Volume" in index_df.columns:
            overlap = sorted(set(index_df.index) & set(vol_map.keys()))
            for dt in reversed(overlap):
                yf_v = float(index_df.loc[dt, "Volume"])
                tw_v = vol_map[dt]
                if yf_v > 0 and tw_v > 0:
                    vol_scale = yf_v / tw_v
                    break

        # 2026-12-22 Gemini CLI: Patch existing Yahoo rows whose Volume is 0/NaN (common right after TWSE close)
        patched_vol = 0
        if index_df is not None and not index_df.empty and "Volume" in index_df.columns:
            index_df = index_df.copy()
            for dt, tw_v in vol_map.items():
                if dt in index_df.index and tw_v > 0:
                    cur_v = index_df.loc[dt, "Volume"]
                    if pd.isna(cur_v) or float(cur_v) <= 0:
                        index_df.loc[dt, "Volume"] = int(round(tw_v * vol_scale))
                        patched_vol += 1
            if patched_vol > 0:
                print(
                    f"Patched {patched_vol} zero-volume ^TWII bar(s) from TWSE FMTQIK API.",
                    flush=True,
                )

        extra_rows = []
        existing = set(index_df.index) if index_df is not None and not index_df.empty else set()
        for row in ohlc_resp.get("data", []) or []:
            dt = _parse_roc_date(row[0])
            if dt is None or dt in existing:
                continue
            extra_rows.append(
                {
                    "Date": dt,
                    "Open": float(str(row[1]).replace(",", "")),
                    "High": float(str(row[2]).replace(",", "")),
                    "Low": float(str(row[3]).replace(",", "")),
                    "Close": float(str(row[4]).replace(",", "")),
                    "Volume": int(round(vol_map.get(dt, 0.0) * vol_scale)),
                }
            )

        if extra_rows:
            add_df = pd.DataFrame(extra_rows).set_index("Date")
            if index_df is None or index_df.empty:
                return add_df.sort_index()
            combined = pd.concat([index_df, add_df], axis=0)
            combined = combined[~combined.index.duplicated(keep="first")].sort_index()
            print(
                f"Supplemented {len(extra_rows)} missing ^TWII bar(s) from TWSE official API "
                f"(latest={combined.index.max().strftime('%Y-%m-%d')})",
                flush=True,
            )
            return combined
        return index_df
    except Exception as e:
        print(f"Warning: TWSE official ^TWII supplement failed: {e}", flush=True)
    return index_df


def fetch_index_history(index_ticker, period="3y"):
    """
    2026-12-21 Gemini CLI: Fetch benchmark index history via yfinance.
    2026-12-22 Gemini CLI: Auto-supplement ^TWII from TWSE official API when Yahoo lags.
    Returns empty DataFrame gracefully if offline.
    """
    df = pd.DataFrame()
    try:
        import yfinance as yf

        fetched = yf.Ticker(index_ticker).history(period=period)
        if fetched is not None and not fetched.empty:
            fetched.index = pd.to_datetime(fetched.index).tz_localize(None)
            df = fetched
    except Exception as e:
        print(f"Warning: could not fetch index {index_ticker}: {e}", flush=True)

    if index_ticker == "^TWII":
        df = _supplement_twii_from_twse(df)
    return df


# 代理量能至少要涵蓋最近這麼多個指數交易日（頁面顯示 250 日，外加 FTD/DD 回看）
PROXY_VOLUME_LOOKBACK = 300


def apply_proxy_volume(index_df, volume_df):
    """把代理商品的成交量對齊到指數日期；量能不足時回傳 None，不可用 0 冒充。

    每一個最近的指數交易日（含最新一日）都必須有正的成交量。
    """
    if volume_df is None or volume_df.empty or "Volume" not in volume_df.columns:
        return None
    volume = volume_df["Volume"].reindex(index_df.index)
    recent = volume.tail(PROXY_VOLUME_LOOKBACK)
    if len(recent) < PROXY_VOLUME_LOOKBACK or recent.isna().any() or (recent <= 0).any():
        return None
    out = index_df.copy()
    # 回看範圍以外的缺值補 0，compute_ftd_dd 對沒有量的日子不判定放量
    out["Volume"] = volume.fillna(0)
    return out


def compute_weekly_trend(index_df):
    """
    2026-12-21 Gemini CLI: Compute 13-week and 40-week SMA (matching the right panel
    of the TradingView layout: green when rising, red when falling).
    """
    if index_df is None or index_df.empty or "Close" not in index_df.columns:
        return None

    weekly_close = index_df["Close"].resample("W-FRI").last().dropna()
    if len(weekly_close) < 42:
        return None

    ma13 = weekly_close.rolling(13).mean()
    ma40 = weekly_close.rolling(40).mean()

    # Keep latest ~104 weeks (~2 years) for clean trend view
    w_df = pd.DataFrame({"close": weekly_close, "ma13": ma13, "ma40": ma40}).dropna().tail(104)
    if w_df.empty:
        return None

    return {
        "dates": [d.strftime("%Y-%m-%d") for d in w_df.index],
        "close": _clean_series(w_df["close"]),
        "ma13": _clean_series(w_df["ma13"]),
        "ma40": _clean_series(w_df["ma40"]),
    }


def build_payload(db_path, market, display_days=250):
    """
    2026-12-21 Gemini CLI: Precompute breadth series across selectable windows
    so the static HTML page can switch windows instantaneously without a backend.
    """
    if market not in MARKET_META:
        raise ValueError(f"Unsupported market '{market}'. Valid options: {list(MARKET_META.keys())}")

    meta = MARKET_META[market]
    resolved_db = resolve_breadth_db_path(db_path, market)

    hl_windows = [20, 60, 120, 200]
    ma_windows = [20, 60, 200]

    # Base calculation to establish canonical date index & A/D ratio
    base_df = calculate_market_breadth(resolved_db, market=market, high_low_window=60, ma_window=200)
    if base_df.empty:
        raise RuntimeError(f"No breadth data available for market={market} in {resolved_db}")

    view_index = base_df.tail(display_days).index
    dates_str = [d.strftime("%Y-%m-%d") for d in view_index]

    hl_data = {}
    for w in hl_windows:
        bdf = calculate_market_breadth(resolved_db, market=market, high_low_window=w, ma_window=200)
        sub = bdf.reindex(view_index)
        hl_data[str(w)] = {
            "highs": _clean_series(sub["highs"]),
            "lows": _clean_series(sub["lows"]),
            "net": _clean_series(sub["net_highs_lows"]),
        }

    ma_data = {}
    for w in ma_windows:
        bdf = calculate_market_breadth(resolved_db, market=market, high_low_window=60, ma_window=w)
        sub = bdf.reindex(view_index)
        ma_data[str(w)] = _clean_series(sub["pct_above_ma"])

    sub_base = base_df.reindex(view_index)
    index_df = fetch_index_history(meta["index_ticker"], period="3y")
    volume_proxy = meta.get("volume_ticker")
    volume_ok = True
    if volume_proxy and not index_df.empty:
        proxy_df = fetch_index_history(volume_proxy, period="3y")
        with_volume = apply_proxy_volume(index_df, proxy_df)
        volume_ok = with_volume is not None
        if volume_ok:
            index_df = with_volume
        else:
            proxy_last = proxy_df.index.max().date() if not proxy_df.empty else None
            print(
                f"Warning: [{market}] {volume_proxy} volume unavailable; FTD/DD not computed "
                f"(index to {index_df.index.max().date()}, proxy to {proxy_last}).",
                flush=True,
            )

    idx_payload = None
    ftd_dd_payload = None
    if not index_df.empty and "Close" in index_df.columns:
        # 2026-12-22 Gemini CLI: Only forward-fill interior gaps up to index_df's true latest date; never fabricate future closes
        max_idx_date = index_df.index.max()
        idx_close = index_df["Close"].reindex(view_index).ffill().where(view_index <= max_idx_date)
        idx_ma10 = index_df["Close"].rolling(10).mean().reindex(view_index).ffill().where(view_index <= max_idx_date)
        idx_ma20 = index_df["Close"].rolling(20).mean().reindex(view_index).ffill().where(view_index <= max_idx_date)
        idx_payload = {
            "ticker": meta["index_ticker"],
            "close": _clean_series(idx_close),
            "ma10": _clean_series(idx_ma10),
            "ma20": _clean_series(idx_ma20),
        }

        # 2026-12-21 Gemini CLI: Compute IBD FTD & Distribution Days on full index history, then align to view
        ftd_dd_df = compute_ftd_dd(index_df) if volume_ok else pd.DataFrame()
        if not ftd_dd_df.empty:
            aligned_fd = ftd_dd_df.reindex(view_index)
            ftd_dates = [d.strftime("%Y-%m-%d") for d, flag in aligned_fd["is_ftd"].items() if flag is True]
            dd_dates = [d.strftime("%Y-%m-%d") for d, flag in aligned_fd["is_dd"].items() if flag is True]
            latest_valid_dd = aligned_fd["active_dd_count"].dropna()
            latest_valid_rd = aligned_fd["rally_day"].dropna()
            ftd_dd_payload = {
                "is_dd": [bool(x) if pd.notna(x) else False for x in aligned_fd["is_dd"]],
                "is_ftd": [bool(x) if pd.notna(x) else False for x in aligned_fd["is_ftd"]],
                "is_ftd_fail": [bool(x) if pd.notna(x) else False for x in aligned_fd["is_ftd_fail"]],
                "ftd_fail_ref": [str(x) if pd.notna(x) and x else "" for x in aligned_fd["ftd_fail_ref"]],
                "active_dd": _clean_series(aligned_fd["active_dd_count"].ffill()),
                "rally_day": _clean_series(aligned_fd["rally_day"].ffill()),
                "pct_chg": _clean_series(aligned_fd["pct_chg"] * 100.0),
                "latest_active_dd": int(latest_valid_dd.iloc[-1]) if not latest_valid_dd.empty else 0,
                "latest_rally_day": int(latest_valid_rd.iloc[-1]) if not latest_valid_rd.empty else 0,
                "last_ftd_date": ftd_dates[-1] if ftd_dates else None,
                "last_dd_date": dd_dates[-1] if dd_dates else None,
            }

    weekly_trend = compute_weekly_trend(index_df)

    return {
        "market": market,
        "title": meta["title"],
        "subtitle": meta["subtitle"],
        "index_ticker": meta["index_ticker"],
        "latest_date": dates_str[-1],
        "start_date": dates_str[0],
        "trading_days": len(dates_str),
        "latest_stock_count": int(sub_base["stock_count"].dropna().iloc[-1]),
        "dates": dates_str,
        "stock_count": _clean_series(sub_base["stock_count"]),
        "advances": _clean_series(sub_base["advances"]),
        "declines": _clean_series(sub_base["declines"]),
        "ad_ratio": _clean_series(sub_base["ad_ratio"]),
        "hl": hl_data,
        "ma": ma_data,
        "index": idx_payload,
        "ftd_dd": ftd_dd_payload,
        "volume_proxy": volume_proxy,
        "weekly_trend": weekly_trend,
    }


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>__PAGE_TITLE__</title>
  <script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f8fafc;
      --muted: #94a3b8;
      --green: #22c55e;
      --red: #ef4444;
      --amber: #f59e0b;
      --blue: #38bdf8;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 20px 24px 36px;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif;
      font-size: 16px;
      line-height: 1.5;
    }
    .container { max-width: 1520px; margin: 0 auto; }
    header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: flex-end;
      gap: 16px;
      margin-bottom: 18px;
      padding-bottom: 14px;
      border-bottom: 1px solid var(--border);
    }
    h1 { margin: 0; font-size: 28px; font-weight: 700; letter-spacing: 0.3px; }
    .subtitle { color: var(--muted); font-size: 15px; margin-top: 4px; }
    .controls {
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      align-items: center;
      background: var(--card);
      padding: 10px 16px;
      border-radius: 10px;
      border: 1px solid var(--border);
    }
    .ctrl-group { display: flex; align-items: center; gap: 8px; font-size: 15px; }
    /* 2026-12-22 Gemini CLI: Top market switcher nav tabs for TW / S&P 500 / NASDAQ 100 */
    .market-nav {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 14px;
    }
    .market-tab {
      display: inline-block;
      padding: 8px 16px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--muted);
      text-decoration: none;
      font-size: 15px;
      font-weight: 600;
      transition: all 0.15s ease;
    }
    .market-tab:hover { color: var(--text); border-color: var(--blue); }
    .market-tab.active {
      background: #0284c7;
      border-color: #38bdf8;
      color: #ffffff;
    }
    select, input[type="date"] {
      background: #0f172a;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 6px 10px;
      font-size: 15px;
      cursor: pointer;
    }
    .custom-range { display: none; align-items: center; gap: 6px; }
    .custom-range.visible { display: flex; }
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 14px;
      margin-bottom: 18px;
    }
    .kpi-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px 18px;
    }
    .kpi-label { color: var(--muted); font-size: 14px; margin-bottom: 6px; }
    .kpi-value { font-size: 28px; font-weight: 700; }
    .kpi-sub { color: var(--muted); font-size: 14px; margin-top: 4px; }
    .pos { color: var(--green); }
    .neg { color: var(--red); }
    .warn { color: var(--amber); }
    /* 2026-12-21 Gemini CLI: 5-level composite signal color pills */
    .sig-legend { display: flex; flex-wrap: wrap; gap: 10px; font-size: 13px; color: #cbd5e1; align-items: center; }
    .sig-dot { display: inline-block; width: 11px; height: 11px; border-radius: 3px; margin-right: 4px; vertical-align: middle; }
    .c-dg { background: #16a34a; }
    .c-lg { background: #86efac; }
    .c-yl { background: #facc15; }
    .c-lr { background: #fca5a5; }
    .c-dr { background: #dc2626; }
    .charts-layout {
      display: grid;
      grid-template-columns: minmax(0, 2.35fr) minmax(320px, 1fr);
      gap: 16px;
      align-items: stretch;
    }
    @media (max-width: 1120px) {
      .charts-layout { grid-template-columns: 1fr; }
    }
    .panel-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px;
    }
    .panel-title {
      font-size: 17px;
      font-weight: 700;
      margin: 2px 6px 8px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }
    .panel-hint { font-size: 13px; color: var(--muted); font-weight: 400; }
    #main-chart { width: 100%; height: 960px; }
    #weekly-chart { width: 100%; height: 960px; }
    /* 2026-12-21 Gemini CLI: Readable indicator & parameter guide cards */
    .guide-section {
      margin-top: 20px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px 20px;
    }
    .guide-section h2 {
      margin: 0 0 12px;
      font-size: 20px;
      font-weight: 700;
    }
    .guide-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
      gap: 14px;
    }
    .guide-item {
      background: #0f172a;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
      font-size: 15px;
    }
    .guide-item h3 {
      margin: 0 0 6px;
      font-size: 16px;
      color: var(--blue);
    }
    .guide-item p {
      margin: 0;
      color: #cbd5e1;
      line-height: 1.6;
    }
    footer {
      margin-top: 18px;
      color: var(--muted);
      font-size: 14px;
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }
  </style>
</head>
<body>
  <div class="container">
    <!-- 2026-12-22 Gemini CLI: Multi-market navigation bar -->
    <nav class="market-nav" aria-label="市場切換">
      <a class="market-tab" data-market="TW" href="index.html">台股 TWSE (^TWII)</a>
      <a class="market-tab" data-market="SP500" href="sp500.html">S&amp;P 500 (^GSPC)</a>
      <a class="market-tab" data-market="NASDAQ" href="nasdaq.html">NASDAQ 100 (^NDX)</a>
      <a class="market-tab" data-market="SOX" href="sox.html">費城半導體 (^SOX)</a>
    </nav>
    <header>
      <div>
        <h1 id="page-title"></h1>
        <div class="subtitle" id="page-subtitle"></div>
      </div>
      <div class="controls">
        <div class="ctrl-group">
          <label for="hl-select">創高/創低週期:</label>
          <select id="hl-select">
            <option value="20">20 日</option>
            <option value="60" selected>60 日</option>
            <option value="120">120 日</option>
            <option value="200">200 日</option>
          </select>
        </div>
        <div class="ctrl-group">
          <label for="ma-select">均線比例 (MMTH):</label>
          <select id="ma-select">
            <option value="20">20 日線</option>
            <option value="60">60 日線</option>
            <option value="200" selected>200 日線</option>
          </select>
        </div>
        <div class="ctrl-group">
          <label for="range-select">顯示區間:</label>
          <select id="range-select">
            <option value="25">近 1 個月 (25日)</option>
            <option value="60">近 3 個月</option>
            <option value="120" selected>近 6 個月</option>
            <option value="250">近 1 年</option>
            <option value="custom">自訂區間</option>
          </select>
          <!-- 2026-12-22 Gemini CLI: Custom date range pickers shown when range-select == custom -->
          <span class="custom-range" id="custom-range-box">
            <input type="date" id="start-date" aria-label="起始日期" />
            <span>～</span>
            <input type="date" id="end-date" aria-label="結束日期" />
          </span>
        </div>
      </div>
    </header>

    <section class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">今日五色疊加燈號</div>
        <div class="kpi-value" id="kpi-sig-val" style="font-size:24px;">-</div>
        <div class="kpi-sub" id="kpi-sig-sub">-</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label" id="kpi-idx-label">大盤收盤</div>
        <div class="kpi-value" id="kpi-idx-val">-</div>
        <div class="kpi-sub" id="kpi-idx-sub">-</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label" id="kpi-nhnl-label">Net Highs / Lows</div>
        <div class="kpi-value" id="kpi-nhnl-val">-</div>
        <div class="kpi-sub" id="kpi-nhnl-sub">-</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label" id="kpi-ma-label">站上 200 日線比例</div>
        <div class="kpi-value" id="kpi-ma-val">-</div>
        <div class="kpi-sub" id="kpi-ma-sub">50% 以上偏多 / 以下偏空</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">漲跌家數比 (ADRN)</div>
        <div class="kpi-value" id="kpi-ad-val">-</div>
        <div class="kpi-sub" id="kpi-ad-sub">-</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">25日活躍出貨日 (DD) / FTD</div>
        <div class="kpi-value" id="kpi-dd-val">-</div>
        <div class="kpi-sub" id="kpi-dd-sub">-</div>
      </div>
    </section>

    <section class="charts-layout">
      <div class="panel-card">
        <div class="panel-title">
          <span>日線大盤與三項市場廣度（可拖曳縮放、雙擊還原）</span>
          <div class="sig-legend">
            <span><i class="sig-dot c-dg"></i>深綠:共振多</span>
            <span><i class="sig-dot c-lg"></i>淺綠:多頭警戒</span>
            <span><i class="sig-dot c-yl"></i>黃:轉折</span>
            <span><i class="sig-dot c-lr"></i>淺紅:空頭止跌</span>
            <span><i class="sig-dot c-dr"></i>深紅:共振空</span>
          </div>
        </div>
        <div id="main-chart"></div>
      </div>
      <div class="panel-card">
        <div class="panel-title">
          <span>中長期週線趨勢（13週 &amp; 40週變色均線）</span>
          <span class="panel-hint">綠線 = 向上多頭 ｜ 紅線 = 向下轉弱</span>
        </div>
        <div id="weekly-chart"></div>
      </div>
    </section>

    <section class="guide-section">
      <h2>指標與參數說明（怎麼看懂這張圖？）</h2>
      <div class="guide-grid">
        <div class="guide-item">
          <h3>1. 五色疊加背景（大盤 10/20MA ＋ 台股廣度）</h3>
          <p>
            <b style="color:#22c55e;">深綠（共振多頭）</b>：收盤站上 10/20MA 且 Net &gt; 0，最順風。<br/>
            <b style="color:#86efac;">淺綠（偏多警戒）</b>：站上 10/20MA 但 Net &le; 0（權值撐盤背離），收緊停損。<br/>
            <b style="color:#facc15;">黃色（多空轉折）</b>：收盤介於 10MA 與 20MA 之間，觀察方向。<br/>
            <b style="color:#fca5a5;">淺紅（空頭止跌）</b>：在 10/20MA 下方但 Net &ge; 0，賣壓暫歇別追空。<br/>
            <b style="color:#ef4444;">深紅（共振空頭）</b>：跌破 10/20MA 且 Net &lt; 0，空手觀望。
          </p>
        </div>
        <div class="guide-item">
          <h3>2. Net Highs / Lows（創高減創低）</h3>
          <p>計算上市台股中，當日創下「近 N 日新高」減去「近 N 日新低」的家數差（上方可切 20 / 60 / 120 / 200 日，預設 60 日約一季）。正值擴大代表多頭擴散；大幅負值後快速收斂翻正，常是跌深反彈或築底轉折。</p>
        </div>
        <div class="guide-item">
          <h3>3. 站上均線比例（台股版 MMTH）</h3>
          <p>全體上市股中，收盤價站上 200 日線（年線，上方可改看 20 / 60 日線）的比例。<b>50% 紅虛線</b>為多空分水嶺：50% 以上偏多、低於 <b>20%</b> 常代表極度超賣、高於 <b>80%</b> 則留意短線過熱。</p>
        </div>
        <div class="guide-item">
          <h3>4. 漲跌家數比（台股版 ADRN）</h3>
          <p>當日「上漲家數 ÷ 下跌家數」。<b>1.0 灰虛線</b>為平衡線，大於 1 代表漲多於跌、小於 1 代表跌多於漲。為避免單日極端值壓縮圖形，視覺高度上限截斷在 10，滑鼠移上去可看真實數值與漲跌家數。</p>
        </div>
        <div class="guide-item">
          <h3>5. 右側：13 週 &amp; 40 週變色均線</h3>
          <p>對應中長期趨勢（約季線與年線等級），隱藏雜訊只看均線斜率：<span class="pos">綠線向上</span>＝中長期多頭；<span class="neg">紅線向下</span>＝轉弱修正。當 13 週線翻紅向下逼近 40 週線時，日線反彈宜先保守看待。</p>
        </div>
        <div class="guide-item">
          <h3>6. FTD（確認反彈）、FTD 失敗與 DD（出貨日）</h3>
          <p>
            費城半導體頁的「量增」以 SOXQ ETF 成交量代理，並非指數成分股總量，不等同標準的 SOX 量價訊號。<br/>
            <b style="color:#22c55e;">▲ FTD</b>：回檔後反彈第 4～15 天，漲幅 &ge; +1.25% 且量增。<br/>
            <b style="color:#f97316;">✕ FTD 失敗</b>：FTD 觸發後 25 交易日內（尚未續漲 +5% 前）收盤跌破該 FTD 當日低點。<br/>
            <b style="color:#ef4444;">▼ 普通 DD</b>（累積 1～4 天）與 <b style="color:#e879f9;">◆ 危險 DD（5DD+）</b>：跌幅 &le; -0.2% 且量增；最下方第 5 層副圖同步追蹤每日「25日活躍 DD 天數」（黃線 3 天警戒、紅線 5 天空頭危險區）。
          </p>
        </div>
        <div class="guide-item">
          <h3>7. 操作提示</h3>
          <p>預設顯示<b>近 6 個月（120 交易日）</b>以保持畫面清晰，右上角可隨時切回近 3 個月或近 1 年。在圖表上直接<b>左鍵拖曳</b>可放大局部區間，<b>連點兩下</b>還原視角。</p>
        </div>
      </div>
    </section>

    <footer>
      <span id="footer-info"></span>
      <span>GitHub Pages Static Preview · Generated by build_breadth_web.py</span>
    </footer>
  </div>

  <script>
    const DATA = __PAYLOAD_JSON__;

    document.getElementById("page-title").textContent = DATA.title;
    document.getElementById("page-subtitle").textContent =
      `${DATA.subtitle} ｜ 區間：${DATA.start_date} ～ ${DATA.latest_date}（最新統計 ${DATA.latest_stock_count} 檔）`;
    document.getElementById("footer-info").textContent =
      `最新交易日：${DATA.latest_date} ｜ 統計家數：${DATA.latest_stock_count} 檔`;

    // 2026-12-22 Gemini CLI: Highlight active market tab and initialize custom date bounds
    document.querySelectorAll(".market-tab").forEach(el => {
      if (el.dataset.market === DATA.market) el.classList.add("active");
    });
    const startDateInput = document.getElementById("start-date");
    const endDateInput = document.getElementById("end-date");
    const customRangeBox = document.getElementById("custom-range-box");
    startDateInput.min = DATA.start_date;
    startDateInput.max = DATA.latest_date;
    endDateInput.min = DATA.start_date;
    endDateInput.max = DATA.latest_date;
    const defaultStartIdx = Math.max(0, DATA.dates.length - 120);
    startDateInput.value = DATA.dates[defaultStartIdx];
    endDateInput.value = DATA.latest_date;

    function lastValid(arr) {
      for (let i = arr.length - 1; i >= 0; i--) {
        if (arr[i] !== null && arr[i] !== undefined) return { val: arr[i], idx: i };
      }
      return { val: null, idx: -1 };
    }

    function prevValid(arr, beforeIdx) {
      for (let i = beforeIdx - 1; i >= 0; i--) {
        if (arr[i] !== null && arr[i] !== undefined) return arr[i];
      }
      return null;
    }

    // 2026-12-22 Gemini CLI: Unified index-range slicer supporting both preset N-day windows and custom date range
    function resolveSliceBounds() {
      const mode = document.getElementById("range-select").value;
      const total = DATA.dates.length;
      if (mode === "custom") {
        customRangeBox.classList.add("visible");
        let s = startDateInput.value || DATA.start_date;
        let e = endDateInput.value || DATA.latest_date;
        if (s > e) { const tmp = s; s = e; e = tmp; }
        let startIdx = DATA.dates.findIndex(d => d >= s);
        if (startIdx < 0) startIdx = 0;
        let endIdx = total - 1;
        for (let i = total - 1; i >= 0; i--) {
          if (DATA.dates[i] <= e) { endIdx = i; break; }
        }
        if (endIdx < startIdx) endIdx = startIdx;
        return { start: startIdx, end: endIdx + 1 };
      }
      customRangeBox.classList.remove("visible");
      const n = parseInt(mode, 10) || 120;
      return { start: Math.max(0, total - n), end: total };
    }

    function sliceRange(arr, bounds) {
      if (!arr) return [];
      return arr.slice(bounds.start, bounds.end);
    }

    // 2026-12-21 Gemini CLI: Next calendar day string so the final bar's color band has visible width
    function nextDayStr(dateStr) {
      const d = new Date(dateStr + "T00:00:00Z");
      d.setUTCDate(d.getUTCDate() + 1);
      return d.toISOString().slice(0, 10);
    }

    // 2026-12-21 Gemini CLI: 5-level composite signal combining Price vs 10/20MA and Net Highs/Lows
    function classifyCompositeSignal(close, ma10, ma20, net) {
      if (close !== null && ma10 !== null && ma20 !== null) {
        if (close > ma10 && close > ma20) {
          if (net !== null && net > 0) {
            return { key: "dg", label: "深綠 · 共振多頭", color: "#22c55e", fill: "rgba(22, 163, 74, 0.34)", note: "站上 10/20MA 且廣度偏多，順風做多" };
          }
          return { key: "lg", label: "淺綠 · 偏多警戒", color: "#86efac", fill: "rgba(134, 239, 172, 0.16)", note: "站上 10/20MA 但廣度轉弱，慎防背離" };
        }
        if (close < ma10 && close < ma20) {
          if (net !== null && net < 0) {
            return { key: "dr", label: "深紅 · 共振空頭", color: "#ef4444", fill: "rgba(220, 38, 38, 0.34)", note: "跌破 10/20MA 且廣度偏空，保守觀望" };
          }
          return { key: "lr", label: "淺紅 · 空頭止跌", color: "#fca5a5", fill: "rgba(252, 165, 165, 0.17)", note: "仍在 10/20MA 下方但賣壓收斂，別追空" };
        }
        return { key: "yl", label: "黃燈 · 多空轉折", color: "#facc15", fill: "rgba(234, 179, 8, 0.26)", note: "收盤介於 10MA 與 20MA 之間，觀察確認" };
      }
      if (net !== null) {
        return net >= 0
          ? { key: "dg", label: "深綠 · 廣度偏多", color: "#22c55e", fill: "rgba(22, 163, 74, 0.25)", note: "離線模式：僅依 Net Highs/Lows" }
          : { key: "dr", label: "深紅 · 廣度偏空", color: "#ef4444", fill: "rgba(220, 38, 38, 0.25)", note: "離線模式：僅依 Net Highs/Lows" };
      }
      return null;
    }

    function buildColoredLineTraces(dates, values, namePrefix, lineWidth) {
      // Split into rising (green) and falling (red) segments like TradingView Colored MA
      const upX = [], upY = [], dnX = [], dnY = [];
      for (let i = 1; i < values.length; i++) {
        const y0 = values[i - 1], y1 = values[i];
        if (y0 === null || y1 === null) continue;
        if (y1 >= y0) {
          upX.push(dates[i - 1], dates[i], null);
          upY.push(y0, y1, null);
        } else {
          dnX.push(dates[i - 1], dates[i], null);
          dnY.push(y0, y1, null);
        }
      }
      return [
        {
          x: upX, y: upY, type: "scatter", mode: "lines",
          name: `${namePrefix} (向上)`,
          line: { color: "#22c55e", width: lineWidth },
          hovertemplate: `%{x}<br>${namePrefix}: %{y:,.2f}<extra></extra>`
        },
        {
          x: dnX, y: dnY, type: "scatter", mode: "lines",
          name: `${namePrefix} (向下)`,
          line: { color: "#ef4444", width: lineWidth },
          hovertemplate: `%{x}<br>${namePrefix}: %{y:,.2f}<extra></extra>`
        }
      ];
    }

    function renderWeeklyTrend() {
      const el = document.getElementById("weekly-chart");
      const wt = DATA.weekly_trend;
      if (!wt) {
        el.innerHTML = '<div style="padding:24px;color:#94a3b8;">目前離線或無週線指數資料，連網重跑腳本後將自動顯示 13週 / 40週變色均線。</div>';
        return;
      }
      const traces = [
        ...buildColoredLineTraces(wt.dates, wt.ma13, "13週均線", 3.2),
        ...buildColoredLineTraces(wt.dates, wt.ma40, "40週均線", 3.2),
      ];
      const last13 = lastValid(wt.ma13).val;
      const last40 = lastValid(wt.ma40).val;
      const layout = {
        paper_bgcolor: "rgba(0,0,0,0)",
        plot_bgcolor: "#0f172a",
        font: { color: "#e2e8f0", size: 13 },
        margin: { l: 64, r: 22, t: 48, b: 44 },
        title: {
          text: `13W: ${last13 ? last13.toLocaleString() : "-"} ｜ 40W: ${last40 ? last40.toLocaleString() : "-"}`,
          font: { size: 15, color: "#cbd5e1" },
          x: 0.02
        },
        xaxis: { gridcolor: "#1e293b", tickformat: "%Y-%m", hoverformat: "%Y-%m-%d" },
        yaxis: { gridcolor: "#1e293b", side: "right", tickformat: ",.0f" },
        legend: { orientation: "h", y: -0.08, x: 0, font: { size: 12 } },
        hovermode: "x unified",
        hoverlabel: { bgcolor: "#f8fafc", bordercolor: "#94a3b8", font: { color: "#334155", size: 14 } }  // 2026-12-21 Gemini CLI: Medium-dark gray hover text for readability
      };
      Plotly.newPlot(el, traces, layout, { responsive: true, displaylogo: false });
    }

    function renderMain() {
      const hlWin = document.getElementById("hl-select").value;
      const maWin = document.getElementById("ma-select").value;
      const bounds = resolveSliceBounds();

      const dates = sliceRange(DATA.dates, bounds);
      const visibleDays = dates.length;
      const hl = DATA.hl[hlWin];
      const highs = sliceRange(hl.highs, bounds);
      const lows = sliceRange(hl.lows, bounds);
      const net = sliceRange(hl.net, bounds);
      const pctMa = sliceRange(DATA.ma[maWin], bounds);
      const adRatio = sliceRange(DATA.ad_ratio, bounds);
      const adv = sliceRange(DATA.advances, bounds);
      const dec = sliceRange(DATA.declines, bounds);

      // Update KPI Cards
      if (DATA.index) {
        const idxCloseAll = DATA.index.close;
        const lv = lastValid(idxCloseAll);
        const pv = prevValid(idxCloseAll, lv.idx);
        document.getElementById("kpi-idx-label").textContent = `大盤收盤 (${DATA.index.ticker})`;
        document.getElementById("kpi-idx-val").textContent = lv.val !== null ? lv.val.toLocaleString(undefined, { maximumFractionDigits: 2 }) : "-";
        if (lv.val !== null && pv !== null) {
          const diff = lv.val - pv;
          const pct = (diff / pv) * 100;
          const cls = diff >= 0 ? "pos" : "neg";
          document.getElementById("kpi-idx-sub").innerHTML =
            `<span class="${cls}">${diff >= 0 ? "+" : ""}${diff.toFixed(2)} (${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)</span> · ${DATA.latest_date}`;
        }
      } else {
        document.getElementById("kpi-idx-val").textContent = `${DATA.latest_stock_count} 檔`;
        document.getElementById("kpi-idx-sub").textContent = "離線模式（未抓大盤指數）";
      }

      const lNet = lastValid(net);
      const lHigh = lNet.idx >= 0 ? highs[lNet.idx] : null;
      const lLow = lNet.idx >= 0 ? lows[lNet.idx] : null;
      document.getElementById("kpi-nhnl-label").textContent = `Net Highs/Lows (${hlWin}日)`;
      const nhnlEl = document.getElementById("kpi-nhnl-val");
      nhnlEl.textContent = lNet.val !== null ? `${lNet.val > 0 ? "+" : ""}${Math.round(lNet.val)}` : "-";
      nhnlEl.className = "kpi-value " + (lNet.val >= 0 ? "pos" : "neg");
      document.getElementById("kpi-nhnl-sub").textContent =
        lHigh !== null ? `創高 ${Math.round(lHigh)} 檔 ／ 創低 ${Math.round(lLow)} 檔` : "-";

      const lMa = lastValid(pctMa);
      document.getElementById("kpi-ma-label").textContent = `站上 ${maWin} 日線比例`;
      const maEl = document.getElementById("kpi-ma-val");
      maEl.textContent = lMa.val !== null ? `${lMa.val.toFixed(2)}%` : "-";
      maEl.className = "kpi-value " + (lMa.val >= 50 ? "pos" : "neg");

      const lAd = lastValid(adRatio);
      const adEl = document.getElementById("kpi-ad-val");
      adEl.textContent = lAd.val !== null ? lAd.val.toFixed(2) : "-";
      adEl.className = "kpi-value " + (lAd.val >= 1.0 ? "pos" : "neg");
      document.getElementById("kpi-ad-sub").textContent =
        lAd.idx >= 0 ? `上漲 ${Math.round(adv[lAd.idx])} 檔 ／ 下跌 ${Math.round(dec[lAd.idx])} 檔` : "-";

      const volTag = DATA.volume_proxy ? `（${DATA.volume_proxy} 代理量）` : "";

      // Update FTD & Active DD KPI Card
      const ddEl = document.getElementById("kpi-dd-val");
      const ddSubEl = document.getElementById("kpi-dd-sub");
      if (DATA.ftd_dd) {
        const ddCnt = DATA.ftd_dd.latest_active_dd;
        ddEl.textContent = `${ddCnt} 天`;
        ddEl.className = "kpi-value " + (ddCnt >= 5 ? "neg" : ddCnt >= 3 ? "warn" : "pos");
        const ftdTxt = DATA.ftd_dd.last_ftd_date ? `最近 FTD: ${DATA.ftd_dd.last_ftd_date}` : "近1年無 FTD";
        const rdTxt = DATA.ftd_dd.latest_rally_day > 0 ? ` · 反彈第${DATA.ftd_dd.latest_rally_day}天` : "";
        const proxyTxt = DATA.volume_proxy ? ` · 量能代理 ${DATA.volume_proxy}` : "";
        ddSubEl.textContent = `${ftdTxt}${rdTxt}${proxyTxt}`;
      } else {
        ddEl.textContent = "無法取得";
        ddEl.className = "kpi-value warn";
        ddSubEl.textContent = DATA.volume_proxy
          ? `${DATA.volume_proxy} 成交量缺漏，本次未計算 FTD / DD`
          : "無指數成交量資料";
      }

      // Build 5-color composite background for Panel 1, and pure breadth background for Panel 2
      const idxClose = DATA.index ? sliceRange(DATA.index.close, bounds) : [];
      const idxMa10 = DATA.index ? sliceRange(DATA.index.ma10, bounds) : [];
      const idxMa20 = DATA.index ? sliceRange(DATA.index.ma20, bounds) : [];

      const shapes = [];
      let latestSig = null;
      for (let i = 0; i < dates.length; i++) {
        const x0 = dates[i];
        const x1 = i + 1 < dates.length ? dates[i + 1] : nextDayStr(dates[i]);
        const sig = classifyCompositeSignal(
          DATA.index ? idxClose[i] : null,
          DATA.index ? idxMa10[i] : null,
          DATA.index ? idxMa20[i] : null,
          net[i]
        );
        if (sig) {
          latestSig = sig;
          shapes.push({ type: "rect", xref: "x", yref: "y domain", x0, x1, y0: 0, y1: 1, fillcolor: sig.fill, line: { width: 0 }, layer: "below" });
        }
        if (net[i] !== null) {
          const breadthFill = net[i] >= 0 ? "rgba(34, 197, 94, 0.12)" : "rgba(239, 68, 68, 0.12)";
          shapes.push({ type: "rect", xref: "x", yref: "y2 domain", x0, x1, y0: 0, y1: 1, fillcolor: breadthFill, line: { width: 0 }, layer: "below" });
        }
      }

      // Update Today's 5-Color Composite Signal KPI Card
      const sigValEl = document.getElementById("kpi-sig-val");
      const sigSubEl = document.getElementById("kpi-sig-sub");
      if (latestSig) {
        sigValEl.textContent = latestSig.label;
        sigValEl.style.color = latestSig.color;
        sigSubEl.textContent = latestSig.note;
      }

      // 50% line on MMTH (y3), 1.0 line on ADRN (y4), and 3/5-day lines on Active DD (y5)
      shapes.push({ type: "line", xref: "x domain", yref: "y3", x0: 0, x1: 1, y0: 50, y1: 50, line: { color: "#ef4444", width: 1.5, dash: "dash" } });
      shapes.push({ type: "line", xref: "x domain", yref: "y4", x0: 0, x1: 1, y0: 1, y1: 1, line: { color: "#94a3b8", width: 1.2, dash: "dash" } });
      shapes.push({ type: "line", xref: "x domain", yref: "y5", x0: 0, x1: 1, y0: 3, y1: 3, line: { color: "#f59e0b", width: 1.1, dash: "dot" } });
      shapes.push({ type: "line", xref: "x domain", yref: "y5", x0: 0, x1: 1, y0: 5, y1: 5, line: { color: "#ef4444", width: 1.5, dash: "dash" } });

      const traces = [];
      if (DATA.index) {
        traces.push(
          { x: dates, y: idxClose, name: `${DATA.index.ticker} 收盤`, type: "scatter", mode: "lines", line: { color: "#f8fafc", width: 2.2 }, hovertemplate: `${DATA.index.ticker} 收盤: %{y:,.2f}<extra></extra>`, xaxis: "x", yaxis: "y" },
          { x: dates, y: idxMa10, name: "10MA", type: "scatter", mode: "lines", line: { color: "#f59e0b", width: 1.5 }, hovertemplate: `10MA: %{y:,.2f}<extra></extra>`, xaxis: "x", yaxis: "y" },
          { x: dates, y: idxMa20, name: "20MA", type: "scatter", mode: "lines", line: { color: "#38bdf8", width: 1.5 }, hovertemplate: `20MA: %{y:,.2f}<extra></extra>`, xaxis: "x", yaxis: "y" }
        );

        // 2026-12-21 Gemini CLI: Overlay FTD (green ▲), FTD Fail (orange ✕), normal DD (red ▼), & danger DD >=5 (purple ◆)
        if (DATA.ftd_dd) {
          const isDD = sliceRange(DATA.ftd_dd.is_dd, bounds);
          const isFTD = sliceRange(DATA.ftd_dd.is_ftd, bounds);
          const isFTDFail = sliceRange(DATA.ftd_dd.is_ftd_fail || [], bounds);
          const ftdFailRef = sliceRange(DATA.ftd_dd.ftd_fail_ref || [], bounds);
          const activeDDSeries = sliceRange(DATA.ftd_dd.active_dd || [], bounds);
          const pctChg = sliceRange(DATA.ftd_dd.pct_chg, bounds);
          const rDays = sliceRange(DATA.ftd_dd.rally_day, bounds);

          const ddX = [], ddY = [], ddTxt = [];
          const ddDangerX = [], ddDangerY = [], ddDangerLabel = [], ddDangerHover = [];
          const ftdX = [], ftdY = [], ftdTxt = [];
          const failX = [], failY = [], failTxt = [];
          for (let i = 0; i < dates.length; i++) {
            if (idxClose[i] === null) continue;
            if (isDD[i]) {
              const cnt = activeDDSeries[i] !== null ? Math.round(activeDDSeries[i]) : 0;
              if (cnt >= 5) {
                ddDangerX.push(dates[i]);
                ddDangerY.push(idxClose[i] * 1.018);
                ddDangerLabel.push(`${cnt}DD`);
                ddDangerHover.push(`◆ 危險出貨日 (${cnt}DD | ${pctChg[i] !== null ? pctChg[i].toFixed(2) : ""}% 量增)`);
              } else {
                ddX.push(dates[i]);
                ddY.push(idxClose[i] * 1.012);
                ddTxt.push(`▼ DD 出貨日 (累積${cnt}天 | ${pctChg[i] !== null ? pctChg[i].toFixed(2) : ""}% 量增)`);
              }
            }
            if (isFTD[i]) {
              ftdX.push(dates[i]);
              ftdY.push(idxClose[i] * 0.985);
              ftdTxt.push(`▲ FTD 確認反彈日 (第${rDays[i]}天 +${pctChg[i] !== null ? pctChg[i].toFixed(2) : ""}% 量增)`);
            }
            if (isFTDFail[i]) {
              failX.push(dates[i]);
              failY.push(idxClose[i] * 0.985);
              failTxt.push(`✕ FTD 失敗 (收盤跌破 ${ftdFailRef[i]} FTD 低點)`);
            }
          }
          if (ftdX.length > 0) {
            traces.push({
              x: ftdX, y: ftdY, name: "FTD 確認反彈" + volTag, type: "scatter", mode: "markers",
              marker: { symbol: "triangle-up", size: 13, color: "#22c55e", line: { color: "#0f172a", width: 1.2 } },
              text: ftdTxt, hovertemplate: "%{text}<extra></extra>",
              xaxis: "x", yaxis: "y"
            });
          }
          if (failX.length > 0) {
            traces.push({
              x: failX, y: failY, name: "FTD 失敗" + volTag, type: "scatter", mode: "markers",
              marker: { symbol: "x", size: 12, color: "#f97316", line: { color: "#0f172a", width: 1 } },
              text: failTxt, hovertemplate: "%{text}<extra></extra>",
              xaxis: "x", yaxis: "y"
            });
          }
          if (ddX.length > 0) {
            traces.push({
              x: ddX, y: ddY, name: "DD 出貨日" + volTag, type: "scatter", mode: "markers",
              marker: { symbol: "triangle-down", size: 9, color: "#ef4444", line: { color: "#0f172a", width: 1 } },
              text: ddTxt, hovertemplate: "%{text}<extra></extra>",
              xaxis: "x", yaxis: "y"
            });
          }
          if (ddDangerX.length > 0) {
            traces.push({
              x: ddDangerX, y: ddDangerY, name: "危險 DD (5+)" + volTag, type: "scatter", mode: "markers+text",
              marker: { symbol: "diamond", size: 12, color: "#e879f9", line: { color: "#ffffff", width: 1.2 } },
              text: ddDangerLabel, textposition: "top center",
              textfont: { color: "#f0abfc", size: 11 },
              customdata: ddDangerHover,
              hovertemplate: "%{customdata}<extra></extra>",
              xaxis: "x", yaxis: "y"
            });
          }
        }
      } else {
        traces.push({ x: dates, y: sliceRange(DATA.stock_count, bounds), name: "統計家數", type: "scatter", mode: "lines", line: { color: "#f8fafc", width: 2 }, xaxis: "x", yaxis: "y" });
      }

      // Panel 2: Net Highs / Lows
      const barColors = net.map(v => (v !== null && v >= 0 ? "#22c55e" : "#ef4444"));
      const nhnlCustom = dates.map((_, i) => [highs[i], lows[i]]);
      traces.push({
        x: dates, y: net, name: `Net H/L (${hlWin}日)`,
        type: "bar", marker: { color: barColors },
        customdata: nhnlCustom,
        hovertemplate: `Net: %{y:+.0f} (高 %{customdata[0]:.0f} / 低 %{customdata[1]:.0f})<extra></extra>`,
        xaxis: "x", yaxis: "y2"
      });

      // Panel 3: % Above MA
      traces.push({
        x: dates, y: pctMa, name: `站上 ${maWin}MA (%)`,
        type: "scatter", mode: "lines", line: { color: "#e2e8f0", width: 2, shape: "hv" },
        hovertemplate: `站上 ${maWin}MA: %{y:.2f}%<extra></extra>`,
        xaxis: "x", yaxis: "y3"
      });

      // Panel 4: Advance / Decline Ratio (visual cap at 10 for readability, true value in hover)
      const adClipped = adRatio.map(v => (v !== null ? Math.min(v, 10.0) : null));
      const adCustom = dates.map((_, i) => [adRatio[i], adv[i], dec[i]]);
      traces.push({
        x: dates, y: adClipped, name: "漲跌比 (ADRN)",
        type: "scatter", mode: "lines", line: { color: "#f59e0b", width: 2 },
        customdata: adCustom,
        hovertemplate: `漲跌比: %{customdata[0]:.2f} (漲 %{customdata[1]:.0f} / 跌 %{customdata[2]:.0f})<extra></extra>`,
        xaxis: "x", yaxis: "y4"
      });

      // Panel 5: 25-Day Active Distribution Days (color-coded: 0-2 green, 3-4 amber, 5+ magenta-red)
      if (DATA.ftd_dd && DATA.ftd_dd.active_dd) {
        const ddSeries = sliceRange(DATA.ftd_dd.active_dd, bounds);
        const ddBarColors = ddSeries.map(v => {
          if (v === null) return "#334155";
          if (v >= 5) return "#e879f9";
          if (v >= 3) return "#f59e0b";
          return "#22c55e";
        });
        traces.push({
          x: dates, y: ddSeries, name: "25日活躍DD" + volTag,
          type: "bar", marker: { color: ddBarColors },
          hovertemplate: `25日活躍 DD: %{y:.0f} 天<extra></extra>`,
          xaxis: "x", yaxis: "y5"
        });
      }

      const layout = {
        paper_bgcolor: "rgba(0,0,0,0)",
        plot_bgcolor: "#0f172a",
        font: { color: "#e2e8f0", size: 13 },
        margin: { l: 58, r: 66, t: 24, b: 44 },
        hovermode: "x unified",
        hoverlabel: { bgcolor: "#f8fafc", bordercolor: "#94a3b8", font: { color: "#334155", size: 14 } },  // 2026-12-21 Gemini CLI: Medium-dark gray hover text for readability
        showlegend: true,
        legend: { orientation: "h", y: 1.03, x: 0, font: { size: 12 } },
        shapes,
        xaxis: {
          domain: [0, 1],
          anchor: "y5",
          gridcolor: "#1e293b",
          tickformat: visibleDays <= 30 ? "%m-%d" : "%Y-%m",  // 2026-12-22 Gemini CLI: Show month-day ticks when visible window <= 30 trading days
          hoverformat: "%Y-%m-%d",  // 2026-12-21 Gemini CLI: Show exact YYYY-MM-DD date on hover
          showspikes: true,
          spikemode: "across",
          spikesnap: "cursor",
          spikecolor: "#64748b",
          spikethickness: 1
        },
        yaxis:  { domain: [0.64, 0.98], side: "right", gridcolor: "#1e293b", title: { text: "大盤指數", font: { size: 13 } }, tickformat: ",.0f" },
        yaxis2: { domain: [0.48, 0.60], side: "right", gridcolor: "#1e293b", title: { text: "Net H/L", font: { size: 13 } } },
        yaxis3: { domain: [0.32, 0.44], side: "right", gridcolor: "#1e293b", range: [0, 100], title: { text: `>${maWin}MA %`, font: { size: 13 } } },
        yaxis4: { domain: [0.16, 0.28], side: "right", gridcolor: "#1e293b", title: { text: "漲跌比", font: { size: 13 } } },
        yaxis5: { domain: [0.00, 0.12], side: "right", gridcolor: "#1e293b", title: { text: "活躍DD", font: { size: 13 } }, rangemode: "tozero" },
      };

      Plotly.newPlot("main-chart", traces, layout, { responsive: true, displaylogo: false });
    }

    document.getElementById("hl-select").addEventListener("change", renderMain);
    document.getElementById("ma-select").addEventListener("change", renderMain);
    document.getElementById("range-select").addEventListener("change", renderMain);
    startDateInput.addEventListener("change", renderMain);
    endDateInput.addEventListener("change", renderMain);

    renderMain();
    renderWeeklyTrend();
  </script>
</body>
</html>
"""


def main():
    # 2026-12-21 Gemini CLI: macOS Silicon optimization — force process to E-Cores
    if sys.platform == "darwin":
        os.system(f"taskpolicy -b -p {os.getpid()}")

    parser = argparse.ArgumentParser(description="Build static HTML preview for Market Breadth Dashboard.")
    parser.add_argument("--market", default="TW", choices=list(MARKET_META.keys()), help="Target market key")
    parser.add_argument(
        "--db",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "stock_data.db"),
        help="Path to stock_data.db",
    )
    parser.add_argument(
        "--out",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "index.html"),
        help="Output HTML file path",
    )
    parser.add_argument("--days", type=int, default=250, help="Max trading days to embed (default 250 = ~1 year)")
    args = parser.parse_args()

    payload = build_payload(args.db, args.market, display_days=args.days)
    html = HTML_TEMPLATE.replace("__PAGE_TITLE__", payload["title"]).replace(
        "__PAYLOAD_JSON__", json.dumps(payload, ensure_ascii=False)
    )

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(html)

    print(
        f"Generated {args.out} ({os.path.getsize(args.out):,} bytes) | "
        f"Market={payload['market']} | Range={payload['start_date']}..{payload['latest_date']} | "
        f"Stocks={payload['latest_stock_count']} | Index={'OK' if payload['index'] else 'OFFLINE'} | "
        f"Weekly={'OK' if payload['weekly_trend'] else 'OFFLINE'}",
        flush=True,
    )


if __name__ == "__main__":
    main()
