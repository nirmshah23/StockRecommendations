"""Screen Nifty 50 constituents and find exact interpretation matches."""

import csv
import io
import os
from collections import defaultdict
from html import escape

import requests

from .download_bhavcopy import BhavcopyError

CONSTITUENTS_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv"
REPORT_NAME = "nifty50_rsi_report.html"
CSV_REPORT_NAME = "nifty50_rsi_report.csv"
CSV_FIELDS = ("Date", "Group", "MatchedNiftySymbols", "Symbol", "Series", "RSI14",
              "TotalScore", "DaysSinceLatestAccumulation")


def rsi_cutoff():
    name = "BHAV_NIFTY50_RSI_THRESHOLD"
    try:
        cutoff = float(os.environ.get(name, "35"))
        if 0 <= cutoff <= 100:
            return cutoff
    except ValueError:
        pass
    raise ValueError(f"{name} must be a number from 0 to 100")


def fetch_constituents():
    try:
        response = requests.get(CONSTITUENTS_URL, timeout=(10, 30),
                                headers={"User-Agent": "Mozilla/5.0", "Accept": "text/csv,*/*"})
        response.raise_for_status()
        reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        if {"Symbol", "Series"}.issubset(reader.fieldnames or ()):
            members = [(row["Symbol"], row["Series"]) for row in reader]
            if members and all(symbol and series for symbol, series in members):
                return set(members)
    except (requests.RequestException, UnicodeError) as exc:
        raise BhavcopyError(f"Cannot download Nifty 50 constituents: {exc}") from exc
    raise BhavcopyError("Invalid Nifty 50 constituent CSV")


def screen_report(as_of, window, ranking, members, cutoff):
    seeds = []
    matched_pairs = defaultdict(list)
    for row in ranking:
        if (row["Symbol"], row["Series"]) in members and row["RSI14"] != "" and row["RSI14"] < cutoff:
            seeds.append(row)
            pair = row["TotalScore"], row["DaysSinceLatestAccumulation"]
            matched_pairs[pair].append(row["Symbol"])
    seeds.sort(key=lambda row: (row["RSI14"], row["Symbol"], row["Series"]))
    seed_symbols = {row["Symbol"] for row in seeds}
    matches = defaultdict(list)
    for row in ranking:
        pair = row["TotalScore"], row["DaysSinceLatestAccumulation"]
        if row["Symbol"] not in seed_symbols and pair in matched_pairs:
            matches[pair].append(row)

    title = f"Nifty 50 RSI screen — {as_of}"
    html = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        f'<title>{title}</title></head><body><h1>{title}</h1>',
        f'<p>Wilder RSI14 below {cutoff:g}. Interpretation window covers {window} saved trading dates.</p>',
        '<p>Total Score sums +1 for Accumulation, 0 for Speculative Trading, and −1 for Distribution. '
        'Days Since Last Accumulation counts saved trading dates after the latest Accumulation. '
        '-1 means no Accumulation in the window.</p>',
        '<h2>Nifty 50 stocks below the cutoff</h2>',
        stock_table(seeds) if seeds else '<p>No Nifty 50 stocks qualified.</p>',
        '<h2>Other NSE stocks with the same score and accumulation age</h2>',
    ]
    if not matched_pairs:
        html.append('<p>No qualifying Nifty 50 stocks to match.</p>')
    csv_rows = [
        dict(row, Date=as_of, Group="Nifty 50 below cutoff", MatchedNiftySymbols="")
        for row in seeds
    ]
    for pair, symbols in sorted(matched_pairs.items()):
        score, age = pair
        matched_symbols = ", ".join(sorted(symbols))
        html.append(f'<h3>{escape(matched_symbols)}, score {score}, age {age}</h3>')
        html.append(stock_table(matches[pair]) if matches[pair] else '<p>No exact matches.</p>')
        csv_rows.extend(
            dict(row, Date=as_of, Group="Exact match", MatchedNiftySymbols=matched_symbols)
            for row in matches[pair]
        )
    html.append(f'<p><a href="{CONSTITUENTS_URL}">Official NSE Nifty 50 constituent list</a></p></body></html>')
    return "\n".join(html), [{field: row[field] for field in CSV_FIELDS} for row in csv_rows]


def stock_table(rows):
    table = [
        '<table><thead><tr><th>Symbol</th><th>Series</th><th>RSI14</th><th>Total Score</th>'
        '<th>Days Since Last Accumulation</th></tr></thead><tbody>'
    ]
    for row in rows:
        rsi = row["RSI14"]
        values = (row["Symbol"], row["Series"], f"{rsi:.2f}" if rsi != "" else "Unavailable",
                  row["TotalScore"], row["DaysSinceLatestAccumulation"])
        table.append("<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in values) + "</tr>")
    return "\n".join(table + ["</tbody></table>"])
