"""
Read access to the Socrates database (socrates.sqlite), written by the arrays extractor and shared
with this app. The schema and the market catalogue come from the socrates-common migrations, applied
once at startup by ensure(); every other call here opens the file read-only.

Rows are keyed by the Socrates market ID. A configured ticker is the user's label; the app maps it
to a market ID (stored in the extractor config) and queries by that.
"""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "socrates-common"))
import socratesdb

DB_NAME = socratesdb.DB_NAME
FRAMES = ("D", "W", "M", "Q", "Y")
CHART_FRAMES = ("W", "M", "Q", "Y")   # reversals drawn as rays on the price chart (not daily)


def ensure(path):
    """Create and migrate the database (schema and market catalogue). Call once at startup."""
    db = socratesdb.connect(path)
    db.close()


def _ro(path):
    """A read-only connection; the extractor is the only writer."""
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)


# --------------------------------------------------------------------------- market catalogue

def _rank(query, ticker, name):
    """Lower is better. Exact ticker, then ticker prefix/substring, then name substring, then a
    loose subsequence match on the ticker; None when nothing matches."""
    q, t, n = query.lower(), ticker.lower(), name.lower()
    if t == q:
        return (0, 0)
    if t.startswith(q):
        return (1, len(t))
    if q in t:
        return (2, t.index(q))
    if q in n:
        return (3, n.index(q))
    i = 0
    for ch in t:
        if i < len(q) and ch == q[i]:
            i += 1
    if i == len(q):
        return (4, len(t))
    return None


def search_markets(path, query, limit=30):
    """Markets whose ticker or name matches `query`, best first."""
    query = (query or "").strip()
    if not query:
        return []
    try:
        db = _ro(path)
    except sqlite3.Error:
        return []
    try:
        rows = db.execute("SELECT market_id, ticker, name, sector FROM markets").fetchall()
    except sqlite3.Error:
        return []
    finally:
        db.close()
    scored = []
    for market_id, ticker, name, sector in rows:
        rank = _rank(query, ticker, name or "")
        if rank is not None:
            scored.append((rank, {"marketId": market_id, "ticker": ticker, "name": name, "sector": sector}))
    scored.sort(key=lambda s: (s[0], s[1]["ticker"]))
    return [m for _, m in scored[:limit]]


def market(path, market_id):
    """One market's catalogue row, or None."""
    try:
        db = _ro(path)
    except sqlite3.Error:
        return None
    try:
        row = db.execute("SELECT market_id, ticker, name, sector FROM markets WHERE market_id = ?",
                         (market_id,)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return {"marketId": row[0], "ticker": row[1], "name": row[2], "sector": row[3]} if row else None


def provider_symbol(path, market_id, provider="twelvedata"):
    """The data-provider symbol for a market: the symbol string, "" when checked and not available,
    or None when the market has no row for this provider (not checked)."""
    if not market_id:
        return None
    try:
        db = _ro(path)
    except sqlite3.Error:
        return None
    try:
        row = db.execute("SELECT symbol FROM market_symbols WHERE market_id = ? AND provider = ?",
                         (market_id, provider)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return row[0] if row else None


# --------------------------------------------------------------------------- arrays

def _compact(iso):
    """'2026-12-02' -> '20261202', the form the Arrays page uses."""
    return iso.replace("-", "")


def array_dates(path, market_id):
    """{frame: [ascending 'YYYYMMDD' dates]} of the market's stored arrays."""
    out = {f: [] for f in FRAMES}
    if not market_id:
        return out
    try:
        db = _ro(path)
    except sqlite3.Error:
        return out
    try:
        rows = db.execute(
            "SELECT a.timeframe, r.array_date FROM arrays r JOIN analyses a USING (analysis_id) "
            "WHERE a.market_id = ? ORDER BY r.array_date", (market_id,)).fetchall()
    except sqlite3.Error:
        return out
    finally:
        db.close()
    for frame, iso in rows:
        if frame in out:
            out[frame].append(_compact(iso))
    return out


def array(path, market_id, frame, date):
    """One array for a market, frame and 'YYYYMMDD' date: its analysis ID, creation time and the
    12 columns (each with its label, full date and nine indicator cells). None when not stored."""
    iso = f"{date[:4]}-{date[4:6]}-{date[6:8]}"
    try:
        db = _ro(path)
    except sqlite3.Error:
        return None
    try:
        row = db.execute(
            "SELECT r.analysis_id, a.created FROM arrays r JOIN analyses a USING (analysis_id) "
            "WHERE a.market_id = ? AND a.timeframe = ? AND r.array_date = ? ORDER BY a.created DESC LIMIT 1",
            (market_id, frame, iso)).fetchone()
        if not row:
            return None
        analysis_id, created = row
        cells = db.execute(
            "SELECT col, indicator, label, value, above, color FROM array_cells "
            "WHERE analysis_id = ? ORDER BY col", (analysis_id,)).fetchall()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    columns = {}
    for col, indicator, label, value, above, color in cells:
        c = columns.setdefault(col, {"label": label, "cells": {}})
        c["cells"][indicator] = {"value": value, "above": bool(above), "color": color}
    return {"analysisId": analysis_id, "created": created, "date": date, "frame": frame,
            "columns": [columns[k] for k in sorted(columns)]}


# --------------------------------------------------------------------------- reversals

def read_reversals(path, market_id):
    """The market's weekly, monthly, quarterly and yearly reversals, for the chart's rays."""
    if not market_id:
        return []
    try:
        db = _ro(path)
    except sqlite3.Error:
        return []
    try:
        rows = db.execute(
            "SELECT timeframe, direction, price, major, double, status, elected_period, first_seen, id "
            "FROM reversals WHERE market_id = ? AND timeframe IN ('W', 'M', 'Q', 'Y')",
            (market_id,)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        db.close()
    return [{"timeframe": t, "direction": d, "price": p, "major": bool(m), "double": bool(dbl),
             "status": s, "electedPeriod": e, "firstSeen": f, "id": i}
            for t, d, p, m, dbl, s, e, f, i in rows]


def market_by_ticker(path, ticker):
    """The market ID of a catalogue ticker when exactly one market has it, else None."""
    try:
        db = _ro(path)
    except sqlite3.Error:
        return None
    try:
        rows = db.execute("SELECT market_id FROM markets WHERE ticker = ?", (ticker,)).fetchall()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return rows[0][0] if len(rows) == 1 else None


def markets_with_arrays(path):
    """{market ID: catalogue ticker} of every market with stored arrays"""
    try:
        db = _ro(path)
    except sqlite3.Error:
        return {}
    try:
        rows = db.execute("SELECT DISTINCT m.market_id, m.ticker FROM analyses a JOIN arrays r USING (analysis_id) "
                          "JOIN markets m ON m.market_id = a.market_id").fetchall()
    except sqlite3.Error:
        return {}
    finally:
        db.close()
    return dict(rows)
