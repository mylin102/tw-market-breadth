"""
Market breadth calculation and TradingView-style 4-panel chart builder.

2026-12-20 Gemini CLI: Created to compute Taiwan/US market breadth indicators
(Net Highs/Lows, % of stocks above N-day MA, Advance/Decline Ratio) from the
local SQLite `stock_history` cache and render a high-readability Matplotlib chart.
"""

import os
import sqlite3
import numpy as np
import pandas as pd
import matplotlib
from matplotlib.figure import Figure
import matplotlib.dates as mdates


# 2026-12-20 Gemini CLI: Market suffix mapping derived from market key (no hardcoded instrument defaults)
MARKET_SUFFIX_MAP = {
    "TW": "%.TW",
}


# 成分股少的指數需要較低的門檻，否則整段資料會被當成稀疏日期濾掉
MARKET_MIN_ACTIVE = {"SOX": 28}  # 與 SOX 的發布門檻一致


def resolve_breadth_db_path(primary_db_path, market):
    """
    2026-12-20 Gemini CLI: Locate the SQLite database that actually contains
    historical rows for the selected market. Checks `primary_db_path` first,
    then falls back to the parent directory's `stock_data.db` (e.g., workspace root).
    """
    candidates = [primary_db_path]
    parent_candidate = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(primary_db_path))),
        os.path.basename(primary_db_path),
    )
    if parent_candidate not in candidates:
        candidates.append(parent_candidate)

    suffix_pattern = MARKET_SUFFIX_MAP.get(market)

    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            with sqlite3.connect(path) as conn:
                cursor = conn.cursor()
                if suffix_pattern:
                    cursor.execute(
                        "SELECT COUNT(1) FROM stock_history WHERE ticker LIKE ? LIMIT 1",
                        (suffix_pattern,),
                    )
                else:
                    cursor.execute(
                        "SELECT COUNT(1) FROM stock_history WHERE ticker NOT LIKE '%.TW' LIMIT 1"
                    )
                row = cursor.fetchone()
                if row and row[0] > 0:
                    return path
        except Exception:
            continue

    return primary_db_path


def calculate_market_breadth(
    db_path,
    market,
    high_low_window=60,
    ma_window=200,
    min_active_stocks=None,
):
    """
    2026-12-20 Gemini CLI: Compute daily market breadth metrics from `stock_history`.

    Returns:
        DataFrame indexed by DatetimeIndex with columns:
        - highs: count of stocks hitting a rolling `high_low_window`-day high
        - lows: count of stocks hitting a rolling `high_low_window`-day low
        - net_highs_lows: highs - lows
        - pct_above_ma: percentage (0..100) of stocks closing above `ma_window`-day SMA
        - advances: count of stocks closing higher than previous day
        - declines: count of stocks closing lower than previous day
        - ad_ratio: advances / declines
        - stock_count: number of active stocks with valid Close on that date
    """
    if not market:
        raise ValueError("market parameter is required for breadth calculation.")
    if min_active_stocks is None:
        min_active_stocks = MARKET_MIN_ACTIVE.get(market, 30)

    resolved_db = resolve_breadth_db_path(db_path, market)
    if not os.path.exists(resolved_db):
        raise FileNotFoundError(f"找不到歷史資料庫: {resolved_db}")

    suffix_pattern = MARKET_SUFFIX_MAP.get(market)
    with sqlite3.connect(resolved_db) as conn:
        if suffix_pattern:
            query = """
                SELECT ticker, date, High, Low, Close
                FROM stock_history
                WHERE ticker LIKE ?
            """
            raw_df = pd.read_sql_query(query, conn, params=(suffix_pattern,))
        else:
            query = """
                SELECT ticker, date, High, Low, Close
                FROM stock_history
                WHERE ticker NOT LIKE '%.TW'
                  AND ticker NOT LIKE '^%'
            """
            raw_df = pd.read_sql_query(query, conn)

    if raw_df.empty:
        return pd.DataFrame()

    raw_df["date"] = pd.to_datetime(raw_df["date"], errors="coerce")
    raw_df = raw_df.dropna(subset=["date", "Close"])

    # Pivot into (date x ticker) matrices for fast vectorized calculation
    close_df = raw_df.pivot_table(index="date", columns="ticker", values="Close", aggfunc="last").sort_index()
    high_df = raw_df.pivot_table(index="date", columns="ticker", values="High", aggfunc="last").reindex(close_df.index)
    low_df = raw_df.pivot_table(index="date", columns="ticker", values="Low", aggfunc="last").reindex(close_df.index)

    # 2026-12-20 Gemini CLI: Filter out sparse/partially-synced dates (< 50% of median universe)
    stock_count = close_df.notna().sum(axis=1)
    dynamic_min_stocks = max(min_active_stocks, int(stock_count.median() * 0.5))
    valid_dates = stock_count >= dynamic_min_stocks
    close_df = close_df.loc[valid_dates]
    high_df = high_df.loc[valid_dates]
    low_df = low_df.loc[valid_dates]
    stock_count = stock_count.loc[valid_dates]

    if close_df.empty:
        return pd.DataFrame()

    # 1. Rolling New Highs / New Lows (equivalent to MMTS Net Highs/Lows)
    effective_hl_win = min(high_low_window, len(close_df))
    roll_high = high_df.rolling(window=effective_hl_win, min_periods=effective_hl_win).max()
    roll_low = low_df.rolling(window=effective_hl_win, min_periods=effective_hl_win).min()

    # Require positive prices and valid rolling window
    is_new_high = (high_df >= roll_high) & roll_high.notna() & (high_df > 0)
    is_new_low = (low_df <= roll_low) & roll_low.notna() & (low_df > 0)

    highs = is_new_high.sum(axis=1).astype(int)
    lows = is_new_low.sum(axis=1).astype(int)
    # Mask initial warmup period before rolling window is ready
    warmup_hl = roll_high.notna().sum(axis=1) < min_active_stocks
    highs = highs.mask(warmup_hl)
    lows = lows.mask(warmup_hl)
    net_highs_lows = highs - lows

    # 2. Percent of Stocks Above N-Day Moving Average (equivalent to MMTH)
    effective_ma_win = min(ma_window, len(close_df))
    sma_df = close_df.rolling(window=effective_ma_win, min_periods=effective_ma_win).mean()
    valid_ma_count = sma_df.notna().sum(axis=1)
    above_ma_count = (close_df > sma_df).sum(axis=1)
    pct_above_ma = (above_ma_count / valid_ma_count.replace(0, np.nan)) * 100.0
    pct_above_ma = pct_above_ma.mask(valid_ma_count < min_active_stocks)

    # 3. Daily Advance / Decline Ratio (equivalent to ADRN)
    daily_diff = close_df.diff()
    advances = (daily_diff > 0).sum(axis=1).astype(float)
    declines = (daily_diff < 0).sum(axis=1).astype(float)
    ad_ratio = advances / declines.replace(0, np.nan)
    ad_ratio.iloc[0] = np.nan  # First row has no prior day diff

    breadth_df = pd.DataFrame(
        {
            "highs": highs,
            "lows": lows,
            "net_highs_lows": net_highs_lows,
            "pct_above_ma": pct_above_ma,
            "advances": advances,
            "declines": declines,
            "ad_ratio": ad_ratio,
            "stock_count": stock_count,
        },
        index=close_df.index,
    )
    return breadth_df


def _configure_chinese_font():
    """
    2026-12-20 Gemini CLI: Configure macOS/cross-platform CJK font and
    larger readable font sizes for Matplotlib.
    """
    matplotlib.rcParams["font.sans-serif"] = [
        "PingFang TC",
        "Heiti TC",
        "Arial Unicode MS",
        "Microsoft JhengHei",
        "DejaVu Sans",
    ]
    matplotlib.rcParams["axes.unicode_minus"] = False


def build_breadth_figure(
    breadth_df,
    index_df=None,
    market_label="TW",
    high_low_window=60,
    ma_window=200,
    display_days=120,
):
    """
    2026-12-20 Gemini CLI: Build a TradingView-style 4-panel Matplotlib Figure:
      Panel 1: Market Index (or Equal-Weight Proxy) + 10MA/20MA + Red/Green Breadth Background
      Panel 2: Net Highs / Lows (Highs - Lows)
      Panel 3: % of Stocks Above N-Day MA (with 50% red threshold)
      Panel 4: Advance / Decline Ratio (with 1.0 reference line)
    """
    _configure_chinese_font()

    plot_df = breadth_df.tail(display_days).copy()
    dates = plot_df.index

    fig = Figure(figsize=(11, 6.4), dpi=100)
    gs = fig.add_gridspec(4, 1, height_ratios=[2.0, 1.0, 1.0, 1.0], hspace=0.38)

    ax_price = fig.add_subplot(gs[0])
    ax_nhnl = fig.add_subplot(gs[1], sharex=ax_price)
    ax_ma = fig.add_subplot(gs[2], sharex=ax_price)
    ax_ad = fig.add_subplot(gs[3], sharex=ax_price)

    # --- Helper: shade red/green breadth background like TradingView MMTS ---
    net_series = plot_df["net_highs_lows"]
    for i in range(len(dates)):
        val = net_series.iloc[i]
        if pd.isna(val):
            continue
        start_dt = dates[i]
        end_dt = dates[i + 1] if i + 1 < len(dates) else dates[i] + pd.Timedelta(days=1)
        bg_color = "#d4f4dd" if val >= 0 else "#fadbd8"
        ax_price.axvspan(start_dt, end_dt, color=bg_color, alpha=0.45, linewidth=0)
        ax_nhnl.axvspan(start_dt, end_dt, color=bg_color, alpha=0.35, linewidth=0)

    # --- Panel 1: Market Index + 10MA / 20MA ---
    if index_df is not None and not index_df.empty and "Close" in index_df.columns:
        idx_aligned = index_df.copy()
        idx_aligned.index = pd.to_datetime(idx_aligned.index).tz_localize(None)
        idx_close = idx_aligned["Close"].reindex(dates).ffill()
        ma10 = idx_aligned["Close"].rolling(10).mean().reindex(dates)
        ma20 = idx_aligned["Close"].rolling(20).mean().reindex(dates)

        ax_price.plot(dates, idx_close, color="#111111", linewidth=1.8, label=f"{market_label} 大盤收盤")
        ax_price.plot(dates, ma10, color="#f39c12", linewidth=1.4, label="10MA")
        ax_price.plot(dates, ma20, color="#2980b9", linewidth=1.4, label="20MA")
        latest_px = idx_close.dropna().iloc[-1] if not idx_close.dropna().empty else np.nan
        title_px = f"  最新: {latest_px:,.2f}" if pd.notna(latest_px) else ""
        ax_price.set_title(
            f"{market_label} 大盤走勢與市場廣度背景（綠=創高多 / 紅=創低多）{title_px}",
            fontsize=13,
            fontweight="bold",
            loc="left",
        )
        ax_price.legend(loc="upper left", fontsize=11, frameon=True)
    else:
        # Fallback if index data unavailable offline: show active stock count trend
        ax_price.plot(dates, plot_df["stock_count"], color="#111111", linewidth=1.6, label="有效統計家數")
        ax_price.set_title(
            f"{market_label} 市場廣度（未取得大盤指數，顯示統計家數）",
            fontsize=13,
            fontweight="bold",
            loc="left",
        )
        ax_price.legend(loc="upper left", fontsize=11)
    ax_price.grid(True, linestyle="--", alpha=0.35)
    ax_price.tick_params(axis="both", labelsize=11)

    # --- Panel 2: Net Highs / Lows ---
    valid_nhnl = net_series.dropna()
    bar_colors = ["#27ae60" if v >= 0 else "#c0392b" for v in valid_nhnl]
    ax_nhnl.bar(valid_nhnl.index, valid_nhnl.values, color=bar_colors, width=0.8)
    ax_nhnl.axhline(0, color="#555555", linewidth=1.0)
    latest_h = plot_df["highs"].dropna().iloc[-1] if not plot_df["highs"].dropna().empty else np.nan
    latest_l = plot_df["lows"].dropna().iloc[-1] if not plot_df["lows"].dropna().empty else np.nan
    latest_net = valid_nhnl.iloc[-1] if not valid_nhnl.empty else np.nan
    nhnl_summary = (
        f"  最新 Net: {int(latest_net):+d} (創高 {int(latest_h)} / 創低 {int(latest_l)})"
        if pd.notna(latest_net)
        else ""
    )
    ax_nhnl.set_title(
        f"Net Highs / Lows（{high_low_window}日創高減創低家數）{nhnl_summary}",
        fontsize=12,
        fontweight="bold",
        loc="left",
    )
    ax_nhnl.grid(True, linestyle="--", alpha=0.35)
    ax_nhnl.tick_params(axis="both", labelsize=11)

    # --- Panel 3: % of Stocks Above N-Day MA (Taiwan MMTH) ---
    pct_ma = plot_df["pct_above_ma"].dropna()
    if not pct_ma.empty:
        ax_ma.step(pct_ma.index, pct_ma.values, where="mid", color="#1b2631", linewidth=1.6)
        latest_pct = pct_ma.iloc[-1]
        ma_summary = f"  最新: {latest_pct:.2f}%"
    else:
        ma_summary = "  （資料庫天數不足以計算此均線）"
    ax_ma.axhline(50.0, color="#e74c3c", linestyle="--", linewidth=1.3, label="50% 多空分界")
    ax_ma.set_ylim(0, 100)
    ax_ma.set_title(
        f"站上 {ma_window} 日均線家數比例（台股版 MMTH）{ma_summary}",
        fontsize=12,
        fontweight="bold",
        loc="left",
    )
    ax_ma.legend(loc="upper left", fontsize=10)
    ax_ma.grid(True, linestyle="--", alpha=0.35)
    ax_ma.tick_params(axis="both", labelsize=11)

    # --- Panel 4: Advance / Decline Ratio (Taiwan ADRN) ---
    ad_series = plot_df["ad_ratio"].dropna()
    if not ad_series.empty:
        # Cap extreme spikes visually at 10.0 so normal days stay readable
        ad_clipped = ad_series.clip(upper=10.0)
        ax_ad.plot(ad_clipped.index, ad_clipped.values, color="#d68910", linewidth=1.6)
        latest_ad = ad_series.iloc[-1]
        latest_adv = int(plot_df["advances"].dropna().iloc[-1])
        latest_dec = int(plot_df["declines"].dropna().iloc[-1])
        ad_summary = f"  最新: {latest_ad:.2f} (漲 {latest_adv} / 跌 {latest_dec})"
    else:
        ad_summary = ""
    ax_ad.axhline(1.0, color="#7f8c8d", linestyle="--", linewidth=1.1, label="1.0 漲跌平衡線")
    ax_ad.set_title(
        f"漲跌家數比 Advance / Decline Ratio（台股版 ADRN）{ad_summary}",
        fontsize=12,
        fontweight="bold",
        loc="left",
    )
    ax_ad.legend(loc="upper left", fontsize=10)
    ax_ad.grid(True, linestyle="--", alpha=0.35)
    ax_ad.tick_params(axis="both", labelsize=11)

    # 2026-12-20 Gemini CLI: Show clear date axis on both top main panel and bottom panel
    # so the time axis stays visible even inside compact Notebook heights.
    date_fmt = mdates.DateFormatter("%Y-%m")
    date_loc = mdates.AutoDateLocator(minticks=5, maxticks=10)
    for ax in (ax_price, ax_ad):
        ax.xaxis.set_major_formatter(date_fmt)
        ax.xaxis.set_major_locator(date_loc)
        ax.tick_params(axis="x", labelbottom=True, labelsize=11)
    for ax in (ax_nhnl, ax_ma):
        ax.tick_params(labelbottom=False)

    fig.subplots_adjust(left=0.07, right=0.97, top=0.94, bottom=0.09)
    return fig


def compute_ftd_dd(
    index_df,
    dd_drop_threshold=-0.002,
    dd_expire_days=25,
    dd_rally_expire_pct=0.05,
    ftd_gain_threshold=0.0125,
    ftd_min_day=4,
    ftd_max_day=15,
):
    """
    2026-12-21 Gemini CLI: Compute William O'Neil / IBD-standard Distribution Days (DD)
    and Follow-Through Days (FTD) on benchmark index OHLCV history.

    Rules:
    - DD: Close pct change <= -0.2% AND Volume > prior day Volume (both > 0).
          Expires after 25 trading days OR when index rallies >= +5% above the DD close.
    - FTD: After a pullback (Close < 20MA or making a 10-day low), Day 1 begins on an up-close
           day establishing `rally_low = min(Low_t, Low_{t-1})`. If price stays >= rally_low,
           the first day between Day 4 and Day 15 with gain >= +1.25% on higher volume
           triggers an FTD. Undercutting `rally_low` resets the rally attempt.
    """
    if index_df is None or index_df.empty or "Close" not in index_df.columns:
        return pd.DataFrame()

    df = index_df.copy()
    df.index = pd.to_datetime(df.index).tz_localize(None)
    df = df.sort_index()
    df = df.dropna(subset=["Close"])

    close = df["Close"].astype(float).values
    low = df["Low"].astype(float).values if "Low" in df.columns else close.copy()
    vol = df["Volume"].astype(float).values if "Volume" in df.columns else np.zeros(len(df))
    ma20 = pd.Series(close).rolling(20).mean().values
    roll_low10 = pd.Series(low).rolling(10).min().values

    n = len(df)
    is_dd = np.zeros(n, dtype=bool)
    active_dd_count = np.zeros(n, dtype=int)
    is_ftd = np.zeros(n, dtype=bool)
    is_ftd_fail = np.zeros(n, dtype=bool)  # 2026-12-21 Gemini CLI: Track first close below an active FTD's low
    ftd_fail_ref = [""] * n
    rally_day = np.zeros(n, dtype=int)
    pct_chg = np.full(n, np.nan)

    # Track active DDs as list of (day_index, dd_close)
    active_dds = []
    # Track pending FTD validation: (ftd_idx, ftd_low, ftd_close, ftd_date_str)
    pending_ftd = None
    # Track rally attempt state
    in_rally = False
    current_rally_day = 0
    rally_low = np.nan
    ftd_fired_in_rally = False
    was_in_pullback = False

    for i in range(1, n):
        if close[i - 1] <= 0:
            continue
        chg = (close[i] - close[i - 1]) / close[i - 1]
        pct_chg[i] = chg
        valid_vol = (vol[i] > 0) and (vol[i - 1] > 0)
        vol_up = valid_vol and (vol[i] > vol[i - 1])

        # --- 1. Expire old DDs (25 trading days OR +5% rally above DD close) ---
        active_dds = [
            (dd_idx, dd_px)
            for (dd_idx, dd_px) in active_dds
            if (i - dd_idx) <= dd_expire_days and close[i] < dd_px * (1.0 + dd_rally_expire_pct)
        ]

        # --- 2. Check new DD ---
        if chg <= dd_drop_threshold and vol_up:
            is_dd[i] = True
            active_dds.append((i, close[i]))

        active_dd_count[i] = len(active_dds)

        # --- 2b. Check whether a recent FTD succeeded (+5% or >25D) or failed (close < FTD low) ---
        if pending_ftd is not None:
            f_idx, f_low, f_close, f_dt = pending_ftd
            if close[i] < f_low:
                is_ftd_fail[i] = True
                ftd_fail_ref[i] = f_dt
                pending_ftd = None
            elif (i - f_idx) > dd_expire_days or close[i] >= f_close * (1.0 + dd_rally_expire_pct):
                # FTD held up and followed through -> confirmed, stop failure watch
                pending_ftd = None

        # --- 3. Track pullback & Rally Attempt / FTD ---
        in_pullback_now = (
            (not np.isnan(ma20[i]) and close[i] < ma20[i])
            or (not np.isnan(roll_low10[i]) and low[i] <= roll_low10[i])
        )
        if in_pullback_now and chg < 0:
            was_in_pullback = True

        if in_rally:
            # 2026-12-21 Gemini CLI: Reset rally state on undercut OR when a completed/expired rally enters a new pullback
            if low[i] < rally_low or (
                (ftd_fired_in_rally or current_rally_day > ftd_max_day) and in_pullback_now and chg < 0
            ):
                in_rally = False
                current_rally_day = 0
                ftd_fired_in_rally = False
                was_in_pullback = True
            else:
                current_rally_day += 1
                if (
                    not ftd_fired_in_rally
                    and ftd_min_day <= current_rally_day <= ftd_max_day
                    and chg >= ftd_gain_threshold
                    and vol_up
                ):
                    is_ftd[i] = True
                    ftd_fired_in_rally = True
                    pending_ftd = (i, low[i], close[i], df.index[i].strftime("%Y-%m-%d"))

        # Start Day 1 of rally attempt on an up-close day after a pullback
        if not in_rally and was_in_pullback and chg > 0:
            in_rally = True
            current_rally_day = 1
            rally_low = min(low[i], low[i - 1])
            ftd_fired_in_rally = False
            was_in_pullback = False

        rally_day[i] = current_rally_day

    return pd.DataFrame(
        {
            "pct_chg": pct_chg,
            "is_dd": is_dd,
            "active_dd_count": active_dd_count,
            "is_ftd": is_ftd,
            "is_ftd_fail": is_ftd_fail,
            "ftd_fail_ref": ftd_fail_ref,
            "rally_day": rally_day,
        },
        index=df.index,
    )

