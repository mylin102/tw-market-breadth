import os
import sqlite3
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import build_breadth_web as web  # noqa: E402

DATES = pd.bdate_range("2025-01-02", periods=420)


def _index(volume):
    close = 9000 + np.sin(np.arange(len(DATES)) / 5) * 400
    return pd.DataFrame(
        {"Open": close, "High": close + 20, "Low": close - 20, "Close": close, "Volume": volume}, index=DATES
    )


def _db(path, tickers=30):
    rows = []
    for i in range(tickers):
        for n, day in enumerate(DATES):
            px = 100 + i + np.sin((n + i) / 7) * 10
            rows.append((f"T{i}", day.strftime("%Y-%m-%d"), px, px + 1, px - 1, px, 1000))
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE stock_history (ticker TEXT, date TEXT, Open REAL, High REAL, Low REAL, Close REAL, Volume INTEGER)"
        )
        conn.executemany("INSERT INTO stock_history VALUES (?,?,?,?,?,?,?)", rows)


def _proxy(kind):
    good = pd.DataFrame({"Volume": 1000 + (np.arange(len(DATES)) % 7) * 100.0}, index=DATES)
    if kind == "good":
        return good
    if kind == "empty":
        return pd.DataFrame()
    if kind == "no_volume_column":
        return good.rename(columns={"Volume": "Other"})
    if kind == "latest_day_missing":
        return good.iloc[:-1]
    if kind == "gap":
        return good.drop(good.index[-50])
    zero = good.copy()
    zero.iloc[-1, 0] = 0
    return zero


@pytest.mark.parametrize("kind", ["empty", "no_volume_column", "latest_day_missing", "gap", "zero", "good"])
def test_ftd_dd_is_computed_only_with_complete_proxy_volume(tmp_path, monkeypatch, kind):
    db = str(tmp_path / "sox.db")
    _db(db)
    monkeypatch.setattr(
        web, "fetch_index_history",
        lambda ticker, period="3y": _proxy(kind) if ticker == "SOXQ" else _index(0),
    )

    payload = web.build_payload(db, market="SOX")

    assert payload["volume_proxy"] == "SOXQ"
    assert payload["index"] is not None
    if kind == "good":
        assert payload["ftd_dd"] is not None and any(payload["ftd_dd"]["is_dd"])
    else:
        assert payload["ftd_dd"] is None


def test_short_history_is_not_enough_for_proxy_volume():
    short = DATES[-299:]
    index = _index(0).loc[short]
    assert web.apply_proxy_volume(index, _proxy("good").loc[short]) is None
    longer = DATES[-300:]
    assert web.apply_proxy_volume(_index(0).loc[longer], _proxy("good").loc[longer]) is not None


def test_one_market_failing_does_not_stop_the_others(monkeypatch):
    import update_and_build as runner

    built = []

    def build(root, market):
        if market == "SOX":
            raise RuntimeError("quality gate")
        built.append(market)

    monkeypatch.setattr(runner, "build_single_market", build)
    monkeypatch.setattr(sys, "argv", ["x", "--markets", "SOX", "SP500", "NASDAQ"])
    monkeypatch.setattr(runner.sys, "platform", "linux")

    with pytest.raises(SystemExit) as exit_info:
        runner.main()

    assert built == ["SP500", "NASDAQ"] and "SOX" in str(exit_info.value)
