"""
CI/CD runner for GitHub Actions: batch-downloads TWSE listed stock history from
yfinance into a temporary SQLite DB, then builds `docs/index.html`.

2026-12-21 Gemini CLI: Created so GitHub Actions can refresh Taiwan market
breadth daily without committing a large SQLite database to Git.
"""

import datetime
import os
import sqlite3
import sys
import pandas as pd
import yfinance as yf

from build_breadth_web import build_payload, HTML_TEMPLATE
import json


def load_tw_tickers(csv_path):
    """Read 4-digit TWSE stock codes from tw_tickers.csv and append `.TW`."""
    df = pd.read_csv(csv_path, dtype=str)
    if "公司代號" not in df.columns:
        raise ValueError(f"Expected column '公司代號' in {csv_path}")
    codes = df["公司代號"].dropna().str.strip()
    tickers = [f"{c}.TW" for c in codes if c.isdigit()]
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


def download_all_to_db(tickers, db_path, lookback_days=660, batch_size=100):
    """
    Download ~22 months of daily OHLCV so 200-day MA has full 1-year coverage.
    """
    start_str = (datetime.date.today() - datetime.timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    total_rows = 0
    total_batches = (len(tickers) + batch_size - 1) // batch_size

    for i in range(0, len(tickers), batch_size):
        batch = tickers[i : i + batch_size]
        print(f"Downloading batch {i // batch_size + 1}/{total_batches} ({len(batch)} tickers)...", flush=True)
        try:
            data = yf.download(
                batch,
                start=start_str,
                group_by="ticker",
                auto_adjust=False,
                threads=True,
                progress=False,
            )
        except Exception as e:
            print(f"Batch download error: {e}", flush=True)
            continue

        if data is None or data.empty:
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


def main():
    # 2026-12-21 Gemini CLI: macOS Silicon optimization — force process to E-Cores when run locally
    if sys.platform == "darwin":
        os.system(f"taskpolicy -b -p {os.getpid()}")

    repo_root = os.path.dirname(os.path.abspath(__file__))
    csv_path = os.path.join(repo_root, "tw_tickers.csv")
    out_html = os.path.join(repo_root, "docs", "index.html")
    temp_db = os.path.join("/tmp", "tw_breadth_ci.db")

    if os.path.exists(temp_db):
        os.remove(temp_db)

    tickers = load_tw_tickers(csv_path)
    print(f"Loaded {len(tickers)} TW tickers from {csv_path}", flush=True)
    init_temp_db(temp_db)
    download_all_to_db(tickers, temp_db)

    payload = build_payload(temp_db, market="TW", display_days=250)
    html = HTML_TEMPLATE.replace("__PAGE_TITLE__", payload["title"]).replace(
        "__PAYLOAD_JSON__", json.dumps(payload, ensure_ascii=False)
    )
    os.makedirs(os.path.dirname(out_html), exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(html)

    print(
        f"Built {out_html} ({os.path.getsize(out_html):,} bytes) | "
        f"Latest={payload['latest_date']} | Stocks={payload['latest_stock_count']} | "
        f"Index={'OK' if payload['index'] else 'OFFLINE'} | Weekly={'OK' if payload['weekly_trend'] else 'OFFLINE'}",
        flush=True,
    )


if __name__ == "__main__":
    main()
