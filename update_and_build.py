"""
CI/CD runner for GitHub Actions: batch-downloads TWSE / S&P 500 / NASDAQ 100
stock history from yfinance into per-market temporary SQLite DBs, then builds
`docs/index.html`, `docs/sp500.html`, and `docs/nasdaq.html`.

2026-12-21 Gemini CLI: Created so GitHub Actions can refresh Taiwan market
breadth daily without committing a large SQLite database to Git.
2026-12-22 Gemini CLI: Extended to support multi-market builds (`TW`, `SP500`, `NASDAQ`)
with isolated per-market temp DBs and US ticker normalization (`.` -> `-`).
"""

import argparse
import datetime
import json
import os
import sqlite3
import sys
import time
import pandas as pd
import yfinance as yf

from build_breadth_web import build_payload, HTML_TEMPLATE

# 2026-12-22 Gemini CLI: Config-driven market build specs (isolated DB per market prevents SP500/NASDAQ overlap)
MIN_TRADING_DAYS = 120
MARKET_BUILD_CONFIG = {
    "TW": {
        "csv": "tw_tickers.csv",
        "col": "公司代號",
        "suffix": ".TW",
        "digits_only": True,
        "out": os.path.join("docs", "index.html"),
        "min_stocks": 700,
    },
    "SP500": {
        "csv": "us_sp500_tickers.csv",
        "col": "Symbol",
        "suffix": "",
        "digits_only": False,
        "out": os.path.join("docs", "sp500.html"),
        "min_stocks": 400,
    },
    "NASDAQ": {
        "csv": "us_nasdaq100_tickers.csv",
        "col": "Ticker",
        "suffix": "",
        "digits_only": False,
        "out": os.path.join("docs", "nasdaq.html"),
        "min_stocks": 80,
    },
    # 費城半導體：30 檔成分股，清單來源見 README
    "SOX": {
        "csv": "us_sox_tickers.csv",
        "col": "Ticker",
        "suffix": "",
        "digits_only": False,
        "out": os.path.join("docs", "sox.html"),
        "min_stocks": 28,
    },
}


def load_market_tickers(csv_path, col_name, suffix="", digits_only=False):
    """Read constituent tickers from CSV and normalize for yfinance."""
    df = pd.read_csv(csv_path, dtype=str)
    if col_name not in df.columns:
        raise ValueError(f"Expected column '{col_name}' in {csv_path}")
    raw = df[col_name].dropna().str.strip()
    tickers = []
    for sym in raw:
        if not sym:
            continue
        if digits_only:
            if sym.isdigit():
                tickers.append(f"{sym}{suffix}")
        else:
            # 2026-12-22 Gemini CLI: Yahoo Finance uses hyphens for US share classes (e.g., BRK.B -> BRK-B)
            tickers.append(f"{sym.replace('.', '-')}{suffix}")
    return sorted(set(tickers))


def init_temp_db(db_path):
    """Create minimal stock_history table matching market_breadth.py schema."""
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stock_history (
                ticker TEXT NOT NULL,
                date TEXT NOT NULL,
                Open REAL, High REAL, Low REAL, Close REAL, Volume INTEGER,
                Dividends REAL, "Stock Splits" REAL,
                PRIMARY KEY (ticker, date)
            )
            """
        )
        conn.commit()


def download_all_to_db(tickers, db_path, lookback_days=660, batch_size=100, max_retries=3):
    """
    Download ~22 months of daily OHLCV so 200-day MA has full 1-year coverage.
    2026-12-21 Gemini CLI: Added per-batch retry with backoff against Yahoo Finance rate limits.
    """
    start_str = (datetime.date.today() - datetime.timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    total_rows = 0
    total_batches = (len(tickers) + batch_size - 1) // batch_size

    for i in range(0, len(tickers), batch_size):
        batch = tickers[i : i + batch_size]
        batch_num = i // batch_size + 1
        data = None
        for attempt in range(1, max_retries + 1):
            print(
                f"Downloading batch {batch_num}/{total_batches} ({len(batch)} tickers, attempt {attempt}/{max_retries})...",
                flush=True,
            )
            try:
                data = yf.download(
                    batch,
                    start=start_str,
                    group_by="ticker",
                    auto_adjust=False,
                    threads=True,
                    progress=False,
                )
                if data is not None and not data.empty:
                    break
            except Exception as e:
                print(f"Batch {batch_num} attempt {attempt} error: {e}", flush=True)
            if attempt < max_retries:
                time.sleep(5 * attempt)

        if data is None or data.empty:
            print(f"Warning: batch {batch_num} remained empty after {max_retries} attempts.", flush=True)
            continue

        rows = []
        has_multi = isinstance(data.columns, pd.MultiIndex)
        for t in batch:
            try:
                if has_multi:
                    if t not in data.columns.get_level_values(0):
                        continue
                    tdf = data[t]
                else:
                    tdf = data
                tdf = tdf.dropna(subset=["Close"])
                if tdf.empty:
                    continue
                for dt, row in tdf.iterrows():
                    rows.append(
                        (
                            t,
                            pd.Timestamp(dt).strftime("%Y-%m-%d"),
                            float(row["Open"]) if pd.notna(row.get("Open")) else None,
                            float(row["High"]) if pd.notna(row.get("High")) else None,
                            float(row["Low"]) if pd.notna(row.get("Low")) else None,
                            float(row["Close"]) if pd.notna(row.get("Close")) else None,
                            int(row["Volume"]) if pd.notna(row.get("Volume")) else 0,
                            0.0,
                            0.0,
                        )
                    )
            except Exception:
                continue

        if rows:
            with sqlite3.connect(db_path) as conn:
                conn.executemany(
                    '''
                    INSERT OR REPLACE INTO stock_history
                    (ticker, date, Open, High, Low, Close, Volume, Dividends, "Stock Splits")
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    rows,
                )
                conn.commit()
            total_rows += len(rows)

    print(f"Downloaded total {total_rows:,} rows into {db_path}", flush=True)


def _parse_twse_num(val):
    """Parse TWSE numeric string (e.g. '1,234.50' or '--') into float or None."""
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s in ("--", "---", "X"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def supplement_tw_latest_from_twse(tickers, db_path):
    """
    2026-12-22 Gemini CLI: Supplement the latest post-market TWSE trading day
    via a single HTTP request to TWSE MI_INDEX (ALLBUT0999), so Taiwan market
    breadth is available immediately after 15:00 Taipei without waiting for
    Yahoo Finance's delayed overnight sync.
    """
    try:
        import requests

        resp = requests.get(
            "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALLBUT0999",
            timeout=15,
        ).json()
        if resp.get("stat") != "OK":
            print(f"[TW] TWSE MI_INDEX stat={resp.get('stat')}, skipping supplement.", flush=True)
            return

        date_raw = str(resp.get("date", "")).strip()
        if len(date_raw) != 8 or not date_raw.isdigit():
            print(f"[TW] Unexpected TWSE MI_INDEX date='{date_raw}', skipping supplement.", flush=True)
            return
        date_iso = f"{date_raw[:4]}-{date_raw[4:6]}-{date_raw[6:8]}"

        target_table = None
        for tbl in resp.get("tables", []) or []:
            fields = tbl.get("fields", []) or []
            if "證券代號" in fields and "收盤價" in fields:
                target_table = tbl
                break

        if not target_table:
            print("[TW] Could not locate stock price table in TWSE MI_INDEX response.", flush=True)
            return

        fields = target_table["fields"]
        idx_code = fields.index("證券代號")
        idx_vol = fields.index("成交股數") if "成交股數" in fields else None
        idx_open = fields.index("開盤價") if "開盤價" in fields else None
        idx_high = fields.index("最高價") if "最高價" in fields else None
        idx_low = fields.index("最低價") if "最低價" in fields else None
        idx_close = fields.index("收盤價")

        valid_tickers = set(tickers)
        rows = []
        for row in target_table.get("data", []) or []:
            code = str(row[idx_code]).strip()
            ticker = f"{code}.TW"
            if ticker not in valid_tickers:
                continue
            close_p = _parse_twse_num(row[idx_close])
            if close_p is None or close_p <= 0:
                continue
            open_p = _parse_twse_num(row[idx_open]) if idx_open is not None else close_p
            high_p = _parse_twse_num(row[idx_high]) if idx_high is not None else close_p
            low_p = _parse_twse_num(row[idx_low]) if idx_low is not None else close_p
            vol_v = _parse_twse_num(row[idx_vol]) if idx_vol is not None else 0.0
            rows.append(
                (
                    ticker,
                    date_iso,
                    open_p if open_p is not None else close_p,
                    high_p if high_p is not None else close_p,
                    low_p if low_p is not None else close_p,
                    close_p,
                    int(vol_v) if vol_v is not None else 0,
                    0.0,
                    0.0,
                )
            )

        if rows:
            with sqlite3.connect(db_path) as conn:
                conn.executemany(
                    '''
                    INSERT OR REPLACE INTO stock_history
                    (ticker, date, Open, High, Low, Close, Volume, Dividends, "Stock Splits")
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    rows,
                )
                conn.commit()
            print(f"[TW] Supplemented {len(rows)} constituent rows for {date_iso} from TWSE MI_INDEX.", flush=True)
    except Exception as e:
        print(f"[TW] Warning: TWSE MI_INDEX daily supplement failed: {e}", flush=True)


def validate_payload(payload, min_stocks):
    """
    2026-12-21 Gemini CLI: Fail-loud quality gate so incomplete Yahoo syncs
    never overwrite the live GitHub Pages dashboard.
    """
    stock_cnt = payload.get("latest_stock_count", 0)
    if stock_cnt < min_stocks:
        raise RuntimeError(
            f"Quality gate failed ({payload.get('market')}): latest_stock_count={stock_cnt} < {min_stocks}. "
            "Refusing to overwrite dashboard HTML."
        )
    if len(payload.get("dates", [])) < MIN_TRADING_DAYS:
        raise RuntimeError(
            f"Quality gate failed ({payload.get('market')}): trading_days={len(payload.get('dates', []))} < {MIN_TRADING_DAYS}."
        )
    if not payload.get("index"):
        raise RuntimeError(f"Quality gate failed ({payload.get('market')}): benchmark index data missing.")
    if not payload.get("weekly_trend"):
        raise RuntimeError(f"Quality gate failed ({payload.get('market')}): weekly trend (13W/40W) data missing.")


def build_single_market(repo_root, market):
    """Download constituent history into an isolated temp DB and atomically build market HTML."""
    cfg = MARKET_BUILD_CONFIG[market]
    csv_path = os.path.join(repo_root, cfg["csv"])
    out_html = os.path.join(repo_root, cfg["out"])
    temp_db = os.path.join("/tmp", f"{market.lower()}_breadth_ci.db")

    if os.path.exists(temp_db):
        os.remove(temp_db)

    tickers = load_market_tickers(
        csv_path,
        col_name=cfg["col"],
        suffix=cfg["suffix"],
        digits_only=cfg["digits_only"],
    )
    print(f"[{market}] Loaded {len(tickers)} tickers from {csv_path}", flush=True)
    init_temp_db(temp_db)
    download_all_to_db(tickers, temp_db)
    if market == "TW":
        supplement_tw_latest_from_twse(tickers, temp_db)

    payload = build_payload(temp_db, market=market, display_days=250)
    validate_payload(payload, min_stocks=cfg["min_stocks"])

    html = HTML_TEMPLATE.replace("__PAGE_TITLE__", payload["title"]).replace(
        "__PAYLOAD_JSON__", json.dumps(payload, ensure_ascii=False)
    )
    os.makedirs(os.path.dirname(out_html), exist_ok=True)
    # 2026-12-21 Gemini CLI: Atomic write only after quality gate passes
    tmp_html = out_html + ".tmp"
    with open(tmp_html, "w", encoding="utf-8") as f:
        f.write(html)
    os.replace(tmp_html, out_html)

    print(
        f"[{market}] Built {out_html} ({os.path.getsize(out_html):,} bytes) | "
        f"Latest={payload['latest_date']} | Stocks={payload['latest_stock_count']} | "
        f"Index={'OK' if payload['index'] else 'OFFLINE'} | Weekly={'OK' if payload['weekly_trend'] else 'OFFLINE'}",
        flush=True,
    )


def main():
    # 2026-12-21 Gemini CLI: macOS Silicon optimization — force process to E-Cores when run locally
    if sys.platform == "darwin":
        os.system(f"taskpolicy -b -p {os.getpid()}")

    parser = argparse.ArgumentParser(description="Download market constituents and build breadth HTML dashboards.")
    parser.add_argument(
        "--markets",
        nargs="+",
        default=["TW"],
        choices=list(MARKET_BUILD_CONFIG.keys()),
        help="One or more markets to update (default: TW)",
    )
    args = parser.parse_args()

    repo_root = os.path.dirname(os.path.abspath(__file__))
    # 單一市場失敗不影響其他市場；失敗市場的舊頁面保留（原子寫入），最後以非零碼結束
    failed = []
    for market in args.markets:
        try:
            build_single_market(repo_root, market)
        except Exception as e:
            print(f"Error: [{market}] build failed: {e}", flush=True)
            failed.append(market)
    if failed:
        sys.exit(f"Build failed for: {', '.join(failed)}")


if __name__ == "__main__":
    main()
