"""SEC price changes, delivery ratios, accumulation and interpretation rankings."""

import csv
import io
import logging
import math
import os
import re
from collections import defaultdict, deque
from datetime import datetime
from html import escape
from pathlib import Path

from .download_bhavcopy import (
    BhavcopyError, accepted_observation, atomic_write, parse_dated_rows, positive_close,
)
from .nifty_screen import CSV_FIELDS, CSV_REPORT_NAME, REPORT_NAME, screen_report

LOG = logging.getLogger(__name__)
PREVIOUS_FIELDS = ["Date", "Symbol", "Series", "Close", "PreviousClose", "DeliveryPercentage", "PriceSMA",
          "DeliverySMA", "ReadingCount", "PriceChangePct", "DeliveryGrowth",
          "Interpretation", "SMAReadings"]
LEGACY_FIELDS = [field for field in PREVIOUS_FIELDS if field != "PreviousClose"]
LEGACY_FIELDS[LEGACY_FIELDS.index("PriceChangePct")] = "PriceGrowth"

QUANTITY_FIELDS = ["DeliveryQuantityValue", "DeliveryQuantitySMA", "DeliveryQuantityReadingCount", "DeliveryQuantity"]
FIELDS = PREVIOUS_FIELDS + QUANTITY_FIELDS
DAY_FIELDS = ("Date", "PriceChangePct", "DeliveryGrowth", "DeliveryQuantity", "Interpretation", "SMAReadings")
INTERPRETATION_SCORES = {"Accumulation": 1, "Speculative Trading": 0, "Distribution": -1}
REPORT_FILENAMES = ("analysis_history.csv", "accumulation_report.csv", "accumulation_report.html",
                    "interpretation_ranking_report.csv", "interpretation_ranking_report.html",
                    CSV_REPORT_NAME, REPORT_NAME)


def prepare_report_directory(output_dir, report_dir=None):
    """Move legacy generated files into reports without overwriting different files."""
    root = Path(output_dir)
    reports = Path(report_dir) if report_dir is not None else root / "reports"
    old_directories = [directory for directory in (root / "reports", root) if directory != reports]
    legacy = []
    for name in REPORT_FILENAMES:
        sources = [directory / name for directory in old_directories if (directory / name).exists()]
        if not sources:
            continue
        destination = reports / name
        reference = destination if destination.exists() else sources[0]
        if any(source != reference and source.read_bytes() != reference.read_bytes() for source in sources):
            raise BhavcopyError(f"Conflicting report files for {name}; reconcile before running")
        legacy.extend(sources)
    reports.mkdir(parents=True, exist_ok=True)
    for source in legacy:
        destination = reports / source.name
        if destination.exists():
            source.unlink()  # Identical copy already exists in the new location.
        else:
            source.rename(destination)
    return reports


def rsi14(closes):
    """Wilder RSI from chronological closes; seed with the first 14 changes."""
    if len(closes) < 15:
        return ""
    changes = [current - previous for previous, current in zip(closes, closes[1:])]
    gain = sum(max(change, 0) / 14 for change in changes[:14])
    loss = sum(max(-change, 0) / 14 for change in changes[:14])
    for change in changes[14:]:
        gain = gain * (13 / 14) + max(change, 0) / 14
        loss = loss * (13 / 14) + max(-change, 0) / 14
    if loss == 0:
        return 100.0 if gain else 50.0
    return 100 - 100 / (1 + gain / loss)


def interpretation_ranking(history, dates, as_of, readings, latest_rsi=None):
    """Rank symbol/series pairs using available interpretations in the saved-date window."""
    fields = ["ReportDate", "Symbol", "Series", "SMAReadings", "AvailableDateCount",
              "ScoredDayCount", "MissingDayCount", "TotalScore", "AccumulationSum",
              "DistributionSum", "SpeculativeTradingDays", "RSI14", "DaysSinceLatestAccumulation"] + [
                  f"{field}{i}" for i in range(1, len(dates) + 1)
                  for field in ("Date", "Interpretation", "Score")]
    lookup = {(row["Date"], row["Symbol"], row["Series"]): row
              for row in history if row["Date"] in dates}
    equities = {(symbol, series) for _, symbol, series in lookup}
    report, diagnostics = [], []
    for symbol, series in sorted(equities):
        item = dict(ReportDate=as_of.isoformat(), Symbol=symbol, Series=series,
                    SMAReadings=readings, AvailableDateCount=len(dates),
                    ScoredDayCount=0, MissingDayCount=0, TotalScore=0,
                    AccumulationSum=0, DistributionSum=0, SpeculativeTradingDays=0,
                    RSI14=(latest_rsi or {}).get((symbol, series), ""),
                    DaysSinceLatestAccumulation=-1)
        for i, day in enumerate(dates, 1):
            label = lookup.get((day, symbol, series), {}).get("Interpretation", "")
            score = INTERPRETATION_SCORES.get(label)
            item.update({f"Date{i}": day, f"Interpretation{i}": label,
                         f"Score{i}": "" if score is None else score})
            if score is not None:
                item["ScoredDayCount"] += 1
                item["TotalScore"] += score
                if score == 1:
                    item["AccumulationSum"] += score
                    item["DaysSinceLatestAccumulation"] = len(dates) - i
                elif score == -1:
                    item["DistributionSum"] += score
                else:
                    item["SpeculativeTradingDays"] += 1
        item["MissingDayCount"] = len(dates) - item["ScoredDayCount"]
        if item["ScoredDayCount"]:
            report.append(item)
            if item["RSI14"] == "":
                diagnostics.append(f"{symbol} ({series}): RSI14 unavailable; requires 15 valid closes "
                                   "and a valid close on the report date")
        else:
            diagnostics.append(f"Excluded {symbol} ({series}) from ranking: no valid interpretations in window")
    report.sort(key=lambda row: (-row["TotalScore"], row["Symbol"], row["Series"]))
    table = "<p>No equities with valid interpretations.</p>"
    if report:
        table = "<table><thead><tr>" + "".join(f"<th>{field}</th>" for field in fields)
        table += "</tr></thead><tbody>" + "".join(
            "<tr>" + "".join(f"<td>{escape(str(row[field]))}</td>" for field in fields) + "</tr>"
            for row in report) + "</tbody></table>"
    html = (f'<!doctype html><html><head><meta charset="utf-8"><title>Interpretation ranking</title></head>'
            f'<body><h1>Interpretation ranking — {as_of}</h1><p>Requested trading dates: {readings}; '
            f'available dates: {len(dates)}. Accumulation: 1; Speculative Trading: 0; Distribution: -1. '
            'Missing interpretations are unscored. Dates run oldest to newest. '
            'RSI14 uses Wilder smoothing of saved closes through the report date; '
            'unavailable values are blank. DaysSinceLatestAccumulation counts available trading dates '
            'after the latest Accumulation in the report window, including dates with missing '
            'interpretations; 0 means the latest report reading is Accumulation. '
            '-1 means no Accumulation in the window.</p>' + table)
    return fields, report, html, diagnostics

def report_fields(days):
    return ["ReportDate", "Symbol", "Series", "PriceChangeThreshold", "DeliveryGrowthThreshold", "DeliveryQuantityThreshold", "ConsecutiveDays"] + [
        f"{field}{i}" for i in range(1, days + 1)
        for field in DAY_FIELDS]


def configuration():
    try:
        readings = int(os.environ.get("BHAV_SMA_READINGS", "10"))
    except ValueError as exc:
        raise ValueError("BHAV_SMA_READINGS must be a positive integer") from exc
    if readings < 1:
        raise ValueError("BHAV_SMA_READINGS must be a positive integer")
    rebuild = os.environ.get("BHAV_RECALCULATE_HISTORY", "false").strip().lower()
    if rebuild not in {"true", "false"}:
        raise ValueError("BHAV_RECALCULATE_HISTORY must be true or false")
    thresholds = []
    for name in ("BHAV_PRICE_CHANGE_THRESHOLD", "BHAV_DELIVERY_GROWTH_THRESHOLD", "BHAV_DELIVERY_QUANTITY_THRESHOLD"):
        try:
            is_price = name == "BHAV_PRICE_CHANGE_THRESHOLD"
            threshold = float(os.environ.get(name, "0" if is_price else "1"))
            if not math.isfinite(threshold) or (not is_price and threshold <= 0):
                raise ValueError()
        except ValueError as exc:
            requirement = "finite number" if is_price else "finite positive number"
            raise ValueError(f"{name} must be a {requirement}") from exc
        thresholds.append(threshold)
    try:
        days = int(os.environ.get("BHAV_ACCUMULATION_DAYS", "3"))
        if days < 1:
            raise ValueError()
    except ValueError as exc:
        raise ValueError("BHAV_ACCUMULATION_DAYS must be a positive integer") from exc
    return readings, rebuild == "true", *thresholds, days


def interpretation(price, delivery, quantity, price_threshold=0, delivery_threshold=1, quantity_threshold=1):
    above = (price > price_threshold, delivery > delivery_threshold, quantity > quantity_threshold)
    if all(above):
        return "Accumulation"
    if not any(above):
        return "Distribution"
    return "Speculative Trading"


def ratio(value, average):
    if value == "" or average == "" or average <= 0:
        return ""
    result = value / average
    return result if math.isfinite(result) else ""


def price_change_pct(close, raw_previous):
    """Return a validated previous close and percentage-point price change."""
    try:
        previous = float(raw_previous)
        if not math.isfinite(previous) or previous <= 0:
            return "", ""
        change = (close - previous) / previous * 100
        return (previous, change) if math.isfinite(change) else (previous, "")
    except (TypeError, ValueError, OverflowError):
        return "", ""


def csv_bytes(fields, rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def generate_reports(output_dir, as_of, readings=10, rebuild=False,
                     price_threshold=0, delivery_threshold=1, days=3, quantity_threshold=1,
                     *, nifty_members=None, nifty_rsi_cutoff=35, report_dir=None):
    """Use raw observations for windows; calculate target dates and ranking gaps."""
    root = Path(output_dir)
    sources = []
    for path in root.glob("sec_bhavdata_full_*.csv"):
        match = re.fullmatch(r"sec_bhavdata_full_(\d{8})\.csv", path.name)
        if match:
            try:
                day = datetime.strptime(match[1], "%d%m%Y").date()
            except ValueError:
                continue
            if day <= as_of:
                sources.append((day, path))
    sources.sort()
    if as_of not in {day for day, _ in sources}:
        raise BhavcopyError("Downloaded date has no source file")

    diagnostics = []
    session_dates, holidays, observations = [], set(), {}
    rsi_closes = defaultdict(list)
    for day, path in sources:
        try:
            rows, raw_count = parse_dated_rows(path.read_bytes(), day)
        except BhavcopyError as exc:
            if day == as_of:
                raise
            message = f"Excluded {path.name}: {exc}"
            LOG.warning(message)
            diagnostics.append(message)
            # A structurally invalid archive can represent a missing trading session.
            session_dates.append(day)
            continue

        accepted = []
        for row in rows:
            observation = accepted_observation(row)
            if observation is not None:
                accepted.append((row["SYMBOL"], row["SERIES"], *observation,
                                 row["PREV_CLOSE"], row["DELIV_QTY"]))
        excluded = raw_count - len(accepted)
        if not accepted:
            holidays.add(day.isoformat())
            message = f"Treating {path.name} as a trading holiday; all {excluded} rows rejected"
        else:
            session_dates.append(day)
            observations[day] = accepted
            # On trading sessions RSI also uses valid closes from rows without delivery data.
            for row in rows:
                close = positive_close(row)
                if close is not None:
                    rsi_closes[row["SYMBOL"], row["SERIES"]].append((day, close))
            message = f"{path.name}: excluded {excluded} date/value rows"
        if excluded:
            LOG.warning(message)
            diagnostics.append(message)

    if not observations:
        raise BhavcopyError(f"No valid saved trading session through {as_of}")
    as_of = max(observations)
    session_dates = [day for day in session_dates if day <= as_of]
    rebuild_dates = set(session_dates[-readings:])
    target_dates = rebuild_dates if rebuild else {as_of}
    target_labels = {day.isoformat() for day in target_dates}
    ranking_dates = [day.isoformat() for day in session_dates[-readings:]]
    latest_dates = [day.isoformat() for day in session_dates[-days:]]
    backfill_dates = set(ranking_dates + latest_dates)

    reports = prepare_report_directory(root, report_dir)
    history_path = reports / "analysis_history.csv"
    retained = []
    upgrade = False
    if history_path.exists():
        with history_path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            upgrade = reader.fieldnames in (PREVIOUS_FIELDS, LEGACY_FIELDS)
            if reader.fieldnames != FIELDS and not upgrade:
                raise BhavcopyError("Invalid history schema; repair or remove analysis_history.csv")
            if upgrade:
                target_dates = rebuild_dates
                target_labels = {day.isoformat() for day in target_dates}
            for row in reader:
                if row["Date"] in target_labels or row["Date"] in holidays:
                    continue
                if upgrade:
                    row.pop("PriceGrowth", None)
                    row = {field: row.get(field, "") for field in FIELDS}
                    row["Interpretation"] = ""
                retained.append(row)

    cached_keys = {(row["Date"], row["Symbol"], row["Series"]) for row in retained}

    windows = defaultdict(lambda: deque(maxlen=readings))
    quantity_windows = defaultdict(lambda: deque(maxlen=readings))
    calculated = []
    if upgrade:
        message = "History upgraded: latest saved dates recalculated; older interpretations cleared"
        LOG.warning(message)
        diagnostics.append(message)
    for day, rows in observations.items():
        label_date = day.isoformat()
        for symbol, series, close, delivery, raw_previous, raw_quantity in rows:
            key = symbol, series
            window = windows[key]
            quantity_window = quantity_windows[key]
            try:
                quantity = float(raw_quantity)
                if not math.isfinite(quantity) or quantity < 0:
                    raise ValueError()
            except ValueError:
                quantity = ""
            # Read the prior windows before appending today's values, even for N=1.
            if day in target_dates or (label_date in backfill_dates and
                                      (label_date, *key) not in cached_keys):
                previous_close, price_change = price_change_pct(close, raw_previous)
                price_sma = sum(value[0] / len(window) for value in window) if window else ""
                delivery_sma = sum(value[1] / len(window) for value in window) if window else ""
                quantity_sma = sum(value / len(quantity_window) for value in quantity_window) if quantity_window else ""
                delivery_growth = ratio(delivery, delivery_sma)
                quantity_ratio = ratio(quantity, quantity_sma)
                label = ""
                if all(value != "" for value in (price_change, delivery_growth, quantity_ratio)):
                    label = interpretation(price_change, delivery_growth, quantity_ratio,
                                           price_threshold, delivery_threshold, quantity_threshold)
                else:
                    message = f"{day} {key}: missing metric (invalid value, no prior observations, or zero SMA); interpretation unavailable"
                    LOG.warning(message)
                    diagnostics.append(message)
                calculated.append(dict(zip(FIELDS, [
                    label_date, *key, close, previous_close, delivery, price_sma, delivery_sma,
                    len(window), price_change, delivery_growth, label, readings,
                    quantity, quantity_sma, len(quantity_window), quantity_ratio,
                ])))
            window.append((close, delivery))
            if quantity != "":
                quantity_window.append(quantity)

    history = sorted(retained + calculated, key=lambda row: (row["Date"], row["Symbol"], row["Series"]))
    # Reclassify cached metrics without recomputing their prior-only SMAs.
    for row in history:
        row["Interpretation"] = ""
        if all(row[field] != "" for field in ("PriceChangePct", "DeliveryGrowth", "DeliveryQuantity")):
            row["Interpretation"] = interpretation(float(row["PriceChangePct"]), float(row["DeliveryGrowth"]),
                                                   float(row["DeliveryQuantity"]), price_threshold,
                                                   delivery_threshold, quantity_threshold)
    lookup = {(row["Date"], row["Symbol"], row["Series"]): row for row in history}
    report = []
    if len(latest_dates) == days:
        for current in calculated:
            if current["Date"] != as_of.isoformat():
                continue
            matches = [lookup.get((day, current["Symbol"], current["Series"])) for day in latest_dates]
            if not all(row and row["Interpretation"] == "Accumulation" for row in matches):
                continue
            item = dict(ReportDate=as_of.isoformat(), Symbol=current["Symbol"], Series=current["Series"],
                        PriceChangeThreshold=price_threshold, DeliveryGrowthThreshold=delivery_threshold, DeliveryQuantityThreshold=quantity_threshold,
                        ConsecutiveDays=days)
            for i, row in enumerate(matches, 1):
                for field in DAY_FIELDS:
                    item[f"{field}{i}"] = row[field]
            report.append(item)
    report.sort(key=lambda row: (row["Symbol"], row["Series"]))
    fields = report_fields(days)
    table = f"<p>No qualifying stocks. {days} consecutive calculated trading dates are required.</p>"
    if report:
        table = "<table><thead><tr>" + "".join(f"<th>{field}</th>" for field in fields)
        table += "</tr></thead><tbody>" + "".join(
            "<tr>" + "".join(f"<td>{escape(str(row[field]))}</td>" for field in fields) + "</tr>"
            for row in report) + "</tbody></table>"
    html = (f'<!doctype html><html><head><meta charset="utf-8"><title>Accumulation report</title></head>'
            f'<body><h1>Accumulation report — {as_of}</h1><p>SMA readings: {readings}; '
            f'price change threshold: {price_threshold}%; delivery threshold: {delivery_threshold}; quantity threshold: {quantity_threshold}; consecutive days: {days}; '
            f'mode: {"latest " + str(readings) + " files" if rebuild or upgrade else "incremental"}.</p>{table}<h2>Data diagnostics</h2>'
            + "".join(f"<p>{escape(message)}</p>" for message in diagnostics) + "</body></html>")
    ranking_fields, ranking, ranking_html, ranking_diagnostics = interpretation_ranking(
        history, ranking_dates, as_of, readings,
        {key: rsi14([close for _, close in observations])
         for key, observations in rsi_closes.items() if observations[-1][0] == as_of})
    ranking_html += "<h2>Data diagnostics</h2>" + "".join(
        f"<p>{escape(message)}</p>" for message in diagnostics + ranking_diagnostics) + "</body></html>"
    # Calculate and serialize everything before publishing any outputs.
    outputs = [(history_path, csv_bytes(FIELDS, history)),
               (reports / "accumulation_report.csv", csv_bytes(fields, report)),
               (reports / "accumulation_report.html", html.encode("utf-8")),
               (reports / "interpretation_ranking_report.csv", csv_bytes(ranking_fields, ranking)),
               (reports / "interpretation_ranking_report.html", ranking_html.encode("utf-8"))]
    if nifty_members is not None:
        nifty_html, nifty_rows = screen_report(
            as_of, len(ranking_dates), ranking, nifty_members, nifty_rsi_cutoff)
        outputs.append((reports / CSV_REPORT_NAME, csv_bytes(CSV_FIELDS, nifty_rows)))
        outputs.append((reports / REPORT_NAME, nifty_html.encode("utf-8")))
    for path, content in outputs:
        atomic_write(path, content)
    LOG.info("Calculated %d observations; %d accumulation matches", len(calculated), len(report))
    return history, report
