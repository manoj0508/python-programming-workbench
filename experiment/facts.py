#!/usr/bin/env python3
"""Export NSE daily open/close prices for the range in EQ_Input.json.

    python3 facts.py

The input file supplies NSE symbols and dates. Prices are in INR; daily
profit/loss is calculated from open to close. Date handling uses IST.
"""

import argparse
import csv
import datetime as _dt
import http.cookiejar
import json
import logging
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

NSE_ORIGIN = "https://www.nseindia.in"
NSE_QUOTE_API = NSE_ORIGIN + "/api/NextApi/apiClient/GetQuoteApi"
NSE_USER_AGENT = "NSEQuoteReader/1.0"
IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30), "IST")
REQUEST_INTERVAL = 0.25
HISTORY_CHUNK_DAYS = 80
LARGE_MOVE_WARNING_PERCENT = Decimal("20")
CENT = Decimal("0.01")
PRICE_BASIS = "adjusted"
logger = logging.getLogger("facts")
CSV_COLUMNS = {
    "symbol": "Symbol",
    "date": "Date",
    "open": "Opening (INR, bonus/split-adjusted)",
    "close": "Close (INR, bonus/split-adjusted)",
    "profit_loss_percent": "Profit/loss (%)",
}
BONUS_PATTERN = re.compile(r"\bbonus\s+(\d+)\s*:\s*(\d+)\b", re.I)
SPLIT_PATTERN = re.compile(
    r"\bfrom\s+(?:rs\.?|re)\s*([\d.]+)\s*/-\s*(?:per share\s*)?"
    r"to\s+(?:rs\.?|re)\s*([\d.]+)\s*/-",
    re.I)


class FactsError(Exception):
    pass


class NSEUnavailableError(FactsError):
    pass


def _action_adjustment_factor(subject, symbol, ex_date):
    bonus = BONUS_PATTERN.search(subject)
    if bonus:
        bonus_shares, existing_shares = map(Decimal, bonus.groups())
        total_shares = bonus_shares + existing_shares
        if bonus_shares <= 0 or existing_shares <= 0:
            raise FactsError(
                "invalid bonus ratio for %s on %s: %s" %
                (symbol, ex_date, subject))
        factor = existing_shares / total_shares
        logger.info(
            "applying bonus adjustment symbol=%s ex_date=%s factor=%s",
            symbol, ex_date, factor)
        return factor

    split = SPLIT_PATTERN.search(subject)
    if split:
        old_face_value, new_face_value = map(Decimal, split.groups())
        if old_face_value <= 0 or new_face_value <= 0:
            raise FactsError(
                "invalid split face value for %s on %s: %s" %
                (symbol, ex_date, subject))
        factor = new_face_value / old_face_value
        logger.info(
            "applying face-value split adjustment symbol=%s ex_date=%s factor=%s",
            symbol, ex_date, factor)
        return factor

    if re.search(r"\brights\b", subject, re.I):
        raise FactsError(
            "%s has a rights issue on %s (%s); adjusted prices are not exported "
            "until its entitlement adjustment is verified" %
            (symbol, ex_date, subject))
    if re.search(r"\b(bonus|split|sub[\s-]*division)\b", subject, re.I):
        raise FactsError(
            "could not parse price-adjusting corporate action for %s on %s: %s" %
            (symbol, ex_date, subject))
    return None


def certificate_context():
    try:
        import certifi
    except ImportError:
        raise FactsError(
            "missing certifi CA bundle; install dependencies with "
            "python -m pip install -r requirements.txt")
    try:
        context = ssl.create_default_context(cafile=certifi.where())
        ca_file = os.environ.get("SSL_CERT_FILE")
        ca_dir = os.environ.get("SSL_CERT_DIR")
        if ca_file or ca_dir:
            context.load_verify_locations(cafile=ca_file, capath=ca_dir)
        return context
    except (OSError, ssl.SSLError) as exc:
        raise FactsError("could not load a trusted CA bundle: %s" % exc)


class NSEClient(object):
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=certificate_context()),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.last_request = 0.0
        self.ready = False

    def _get(self, url, referer):
        gap = time.monotonic() - self.last_request
        if gap < REQUEST_INTERVAL:
            time.sleep(REQUEST_INTERVAL - gap)
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Referer": referer,
                "User-Agent": NSE_USER_AGENT,
            })
        self.last_request = time.monotonic()
        logger.debug("HTTP GET %s (referer=%s)", url, referer)
        try:
            with self.opener.open(request, timeout=30) as response:
                body = response.read()
                logger.debug(
                    "HTTP response status=%s bytes=%s url=%s",
                    response.status, len(body), url)
                return body
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise NSEUnavailableError(
                    "NSE denied the request (HTTP 403). Check NSE website access "
                    "or use an authorized market-data provider.")
            if exc.code == 429:
                raise NSEUnavailableError(
                    "NSE rate-limited the request (HTTP 429); wait before retrying.")
            if exc.code >= 500:
                raise NSEUnavailableError("NSE returned HTTP %s" % exc.code)
            if exc.code == 404:
                raise FactsError(
                    "NSE returned HTTP 404. Check the symbol; the historical-data "
                    "endpoint may also have changed.")
            raise FactsError("NSE returned HTTP %s for %s" % (exc.code, url))
        except TimeoutError as exc:
            raise NSEUnavailableError("NSE request timed out: %s" % exc)
        except urllib.error.URLError as exc:
            raise NSEUnavailableError("could not reach NSE: %s" % exc.reason)

    def json(self, url, referer):
        if not self.ready:
            self._get(NSE_ORIGIN + "/", NSE_ORIGIN + "/")
            self.ready = True
        raw = self._get(url, referer)
        try:
            payload = json.loads(
                raw.decode("utf-8"), parse_float=Decimal, parse_int=Decimal)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise FactsError("NSE returned invalid JSON: %s" % exc)
        count = len(payload) if isinstance(payload, list) else "n/a"
        logger.debug("decoded NSE JSON type=%s rows=%s url=%s",
                     type(payload).__name__, count, url)
        return payload

    def corporate_actions(self, symbol, date_from, date_to):
        params = urllib.parse.urlencode({
            "index": "equities",
            "symbol": symbol,
            "from_date": date_from.strftime("%d-%m-%Y"),
            "to_date": date_to.strftime("%d-%m-%Y"),
        })
        url = NSE_ORIGIN + "/api/corporates-corporateActions?" + params
        referer = NSE_ORIGIN + "/companies-listing/corporate-filings-actions"
        payload = self.json(url, referer)
        if not isinstance(payload, list):
            raise FactsError(
                "NSE returned an unexpected corporate-actions response for %s" % symbol)
        actions = []
        for action in payload:
            if not isinstance(action, dict):
                raise FactsError(
                    "NSE returned an invalid corporate action for %s" % symbol)
            action_symbol = action.get("symbol")
            if not isinstance(action_symbol, str) or action_symbol.upper() != symbol:
                raise FactsError(
                    "NSE returned a corporate action for unexpected symbol %r" %
                    action_symbol)
            subject = action.get("subject")
            if not isinstance(subject, str) or not subject.strip():
                raise FactsError(
                    "NSE returned an invalid corporate-action subject for %s" % symbol)
            ex_date_text = action.get("exDate")
            try:
                ex_date = _dt.datetime.strptime(ex_date_text, "%d-%b-%Y").date()
            except (TypeError, ValueError):
                raise FactsError(
                    "NSE returned an invalid corporate-action ex-date for %s" % symbol)
            if not date_from <= ex_date <= date_to:
                logger.debug(
                    "ignoring corporate action outside requested range: "
                    "symbol=%s ex_date=%s subject=%r",
                    symbol, ex_date, subject)
                continue
            action_record = {
                "symbol": symbol,
                "ex_date": ex_date,
                "subject": subject,
            }
            logger.info(
                "corporate action symbol=%s ex_date=%s subject=%r",
                symbol, ex_date, action_record["subject"])
            action_record["factor"] = _action_adjustment_factor(
                action_record["subject"], symbol, ex_date)
            actions.append(action_record)
        if not actions:
            logger.debug("no corporate actions in requested range for %s", symbol)
        return actions

    def daily_history(self, symbol, date_from, date_to):
        page = NSE_ORIGIN + "/get-quote/equity?symbol=" + urllib.parse.quote(symbol)
        logger.info("fetching NSE EQ history symbol=%s from=%s to=%s",
                    symbol, date_from, date_to)
        actions = self.corporate_actions(symbol, date_from, date_to)
        prices_by_date = {}
        chunk_start = date_from
        while chunk_start <= date_to:
            chunk_end = min(
                date_to,
                chunk_start + _dt.timedelta(days=HISTORY_CHUNK_DAYS - 1))
            params = urllib.parse.urlencode({
                "functionName": "getHistoricalTradeData",
                "symbol": symbol,
                "series": "EQ",
                "fromDate": chunk_start.strftime("%d-%m-%Y"),
                "toDate": chunk_end.strftime("%d-%m-%Y"),
            })
            url = NSE_QUOTE_API + "?" + params
            logger.debug(
                "history request symbol=%s chunk_from=%s chunk_to=%s",
                symbol, chunk_start, chunk_end)
            try:
                payload = self.json(url, page)
            except NSEUnavailableError as exc:
                raise NSEUnavailableError(
                    "%s to %s: %s" % (chunk_start, chunk_end, exc))
            except FactsError as exc:
                raise FactsError("%s to %s: %s" % (chunk_start, chunk_end, exc))
            if not isinstance(payload, list):
                raise FactsError(
                    "NSE returned an unexpected historical-data response for %s "
                    "(%s to %s)" % (symbol, chunk_start, chunk_end))
            logger.debug(
                "history response symbol=%s chunk_from=%s chunk_to=%s rows=%d",
                symbol, chunk_start, chunk_end, len(payload))

            for row in payload:
                if not isinstance(row, dict):
                    raise FactsError("NSE returned an invalid historical row for %s" % symbol)
                row_symbol = row.get("chSymbol")
                if not isinstance(row_symbol, str) or row_symbol.upper() != symbol:
                    raise FactsError(
                        "NSE returned symbol %r while requesting %s" %
                        (row_symbol, symbol))
                row_series = row.get("chSeries")
                if not isinstance(row_series, str) or row_series.upper() != "EQ":
                    raise FactsError(
                        "NSE returned series %r for %s; expected EQ" %
                        (row_series, symbol))
                try:
                    session_date = _dt.datetime.strptime(
                        row.get("mtimestamp"), "%d-%b-%Y").date()
                except (TypeError, ValueError):
                    raise FactsError("NSE returned an invalid session date for %s" % symbol)
                if not chunk_start <= session_date <= chunk_end:
                    logger.warning(
                        "ignoring out-of-range NSE row symbol=%s date=%s "
                        "chunk_from=%s chunk_to=%s",
                        symbol, session_date, chunk_start, chunk_end)
                    continue
                opening = _number(row.get("chOpeningPrice"), symbol, "opening price")
                close = _number(row.get("chClosingPrice"), symbol, "closing price")
                point = {
                    "date": session_date.isoformat(),
                    "raw_opening": opening,
                    "raw_close": close,
                }
                previous_point = prices_by_date.get(session_date)
                if previous_point is not None:
                    if previous_point != point:
                        raise FactsError(
                            "NSE returned conflicting duplicate rows for %s on %s" %
                            (symbol, session_date))
                    logger.warning(
                        "ignoring duplicate NSE row symbol=%s date=%s",
                        symbol, session_date)
                    continue
                prices_by_date[session_date] = point
            chunk_start = chunk_end + _dt.timedelta(days=1)

        dates = sorted(prices_by_date)
        if not dates:
            raise FactsError(
                "NSE returned no daily prices for %s between %s and %s" %
                (symbol, date_from, date_to))
        prices = []
        for session_date in dates:
            raw_point = prices_by_date[session_date]
            adjustment_factor = Decimal("1")
            for action in actions:
                if (action["factor"] is not None
                        and session_date < action["ex_date"]):
                    adjustment_factor *= action["factor"]
            exact_opening = raw_point["raw_opening"] * adjustment_factor
            exact_close = raw_point["raw_close"] * adjustment_factor
            opening = exact_opening.quantize(CENT, rounding=ROUND_HALF_UP)
            close = exact_close.quantize(CENT, rounding=ROUND_HALF_UP)
            profit_loss_percent = (
                ((exact_close - exact_opening) / exact_opening *
                 Decimal("100")).quantize(
                    CENT, rounding=ROUND_HALF_UP)
                if exact_opening else None)
            point = {
                "date": raw_point["date"],
                "opening": opening,
                "close": close,
                "raw_opening": raw_point["raw_opening"],
                "raw_close": raw_point["raw_close"],
                "adjustment_factor": adjustment_factor,
                "profit_loss_percent": profit_loss_percent,
            }
            prices.append(point)
        closes = [point["close"] for point in prices]
        for previous, current in zip(prices, prices[1:]):
            if previous["close"]:
                close_change_percent = (
                    Decimal("100") * (current["close"] - previous["close"]) /
                    previous["close"])
                if abs(close_change_percent) >= LARGE_MOVE_WARNING_PERCENT:
                    logger.warning(
                        "large close-to-close move symbol=%s from=%s to=%s "
                        "change=%+.2f%% (INR %.2f to INR %.2f); "
                        "check corporate actions and source data",
                        symbol, previous["date"], current["date"],
                        close_change_percent, previous["close"], current["close"])
        first_close, last_close = closes[0], closes[-1]
        change = last_close - first_close
        change_percent = (
            (Decimal("100") * change / abs(first_close)).quantize(
                CENT, rounding=ROUND_HALF_UP)
            if first_close else None)

        def average_last(count):
            return ((sum(closes[-count:]) / Decimal(count)).quantize(
                CENT, rounding=ROUND_HALF_UP)
                if len(closes) >= count else None)

        direction = "up" if change > 0 else "down" if change < 0 else "unchanged"
        logger.info(
            "loaded NSE history symbol=%s observations=%d first_date=%s "
            "last_date=%s first_close=%s last_close=%s",
            symbol, len(prices), dates[0], dates[-1], first_close, last_close)
        return {
            "exchange": "NSE",
            "symbol": symbol,
            "series": "EQ",
            "currency": "INR",
            "period": {
                "requested_from": date_from.isoformat(),
                "requested_to": date_to.isoformat(),
                "first_trading_date": dates[0].isoformat(),
                "last_trading_date": dates[-1].isoformat(),
                "observation_count": len(prices),
            },
            "trend": {
                "direction": direction,
                "first_close": first_close,
                "last_close": last_close,
                "change": change.quantize(CENT, rounding=ROUND_HALF_UP),
                "change_percent": change_percent,
                "lowest_close": min(closes),
                "highest_close": max(closes),
                "sma_20": average_last(20),
                "sma_50": average_last(50),
            },
            "prices": prices,
            "price_basis": PRICE_BASIS,
            "retrieved_at": _dt.datetime.now(IST).isoformat(),
            "timezone": "Asia/Kolkata",
        }


def _number(value, symbol, field):
    try:
        result = Decimal(str(value).replace(",", ""))
    except (InvalidOperation, TypeError, ValueError):
        raise FactsError("NSE returned an invalid %s for %s" % (field, symbol))
    if not result.is_finite() or result <= 0:
        raise FactsError("NSE returned an invalid %s for %s" % (field, symbol))
    return result


def read_input(path):
    try:
        with open(path, encoding="utf-8") as source:
            config = json.load(source)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FactsError("could not read input JSON %s: %s" % (path, exc))
    if not isinstance(config, dict):
        raise FactsError("input JSON must contain an object")

    raw_symbols = config.get("EQs")
    if isinstance(raw_symbols, str):
        raw_symbols = raw_symbols.split(",")
    if not isinstance(raw_symbols, list) or not raw_symbols:
        raise FactsError("EQs must be a non-empty list of NSE symbols")
    symbols = []
    for symbol in raw_symbols:
        if not isinstance(symbol, str) or not symbol.strip():
            raise FactsError("each entry in EQs must be a non-empty symbol string")
        symbols.append(symbol.strip().upper())

    def input_date(key):
        value = config.get(key)
        if not isinstance(value, str):
            raise FactsError("%s must use YYYY-MM-DD format" % key)
        try:
            parsed = _dt.date.fromisoformat(value)
        except (TypeError, ValueError):
            raise FactsError("%s must use YYYY-MM-DD format" % key)
        if parsed.isoformat() != value:
            raise FactsError("%s must use YYYY-MM-DD format" % key)
        return parsed

    date_from = input_date("date_from")
    date_to = input_date("date_to")
    today = _dt.datetime.now(IST).date()
    if date_to > today:
        logger.warning(
            "date_to %s is in the future; using today (%s IST)", date_to, today)
        date_to = today
    if date_from > date_to:
        raise FactsError("date_from must not be after date_to (capped to today)")

    fields = config.get("fields")
    if (not isinstance(fields, list) or not fields
            or any(not isinstance(field, str) or field not in CSV_COLUMNS
                   for field in fields)
            or len(fields) != len(set(fields))):
        raise FactsError(
            "fields must be a non-empty list of unique supported CSV fields: %s" %
            ", ".join(CSV_COLUMNS))
    if not {"symbol", "date"}.issubset(fields):
        raise FactsError("fields must include symbol and date")
    output_format = config.get("output_format")
    if not isinstance(output_format, str) or output_format.lower() != "csv":
        raise FactsError("output_format must be 'csv'")
    output_file = config.get("output_file")
    if not isinstance(output_file, str) or not output_file.strip():
        raise FactsError("output_file must be a non-empty path")
    price_basis = config.get("price_basis", PRICE_BASIS)
    if price_basis != PRICE_BASIS:
        raise FactsError("price_basis must be '%s'" % PRICE_BASIS)

    return symbols, date_from, date_to, fields, output_file, price_basis


def render_summary(history):
    trend = history["trend"]
    change = ("unavailable" if trend["change_percent"] is None else
              "{:+.2f}%".format(trend["change_percent"]))
    averages = ["{}-day SMA INR {:,.2f}".format(days, trend[key])
                for days, key in ((20, "sma_20"), (50, "sma_50"))
                if trend[key] is not None]
    summary = (
        "{} [{}]: trend {}, INR {:,.2f} to INR {:,.2f} ({}); close range INR "
        "{:,.2f} to INR {:,.2f}; {} trading days".format(
            history["symbol"], history["price_basis"], trend["direction"], trend["first_close"],
            trend["last_close"], change, trend["lowest_close"],
            trend["highest_close"], history["period"]["observation_count"]))
    if averages:
        summary += "; " + " | ".join(averages)
    return summary


def write_csv(path, histories, fields):
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    output_path = os.path.expanduser(path)
    if not os.path.isabs(output_path):
        output_path = os.path.join(project_root, output_path)
    output_path = os.path.abspath(output_path)
    output_dir = os.path.dirname(output_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    row_count = 0
    with open(output_path, "w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow([CSV_COLUMNS[field] for field in fields])
        for history in histories:
            for point in history["prices"]:
                values = {
                    "symbol": history["symbol"],
                    "date": point["date"],
                    "open": "{:.2f}".format(point["opening"]),
                    "close": "{:.2f}".format(point["close"]),
                    "profit_loss_percent": (
                        "n/a" if point["profit_loss_percent"] is None else
                        "{:+.2f}%".format(point["profit_loss_percent"])),
                }
                writer.writerow([values[field] for field in fields])
                row_count += 1
    return output_path, row_count


def configure_logging(debug=False, log_file=None):
    handlers = [logging.StreamHandler(sys.stderr)]
    if log_file:
        log_path = os.path.expanduser(log_file)
        log_dir = os.path.dirname(os.path.abspath(log_path))
        os.makedirs(log_dir, exist_ok=True)
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    default_input = os.path.join(os.path.dirname(os.path.abspath(__file__)), "EQ_Input.json")
    parser.add_argument("--input", default=default_input, help="input JSON file")
    parser.add_argument("--debug", action="store_true",
                        help="log raw NSE response rows and request details")
    parser.add_argument("--log-file", help="also write diagnostic logs to this file")
    args = parser.parse_args(argv)

    try:
        configure_logging(args.debug, args.log_file)
        symbols, date_from, date_to, fields, output_file, price_basis = read_input(args.input)
        client = NSEClient()
    except (FactsError, OSError) as exc:
        logger.error("%s", exc)
        return 2
    logger.info(
        "starting batch symbols=%d date_from=%s date_to=%s price_basis=%s output=%s",
        len(symbols), date_from, date_to, price_basis, output_file)
    histories = []
    failures = []
    stopped_early = False
    for symbol in symbols:
        try:
            histories.append(client.daily_history(symbol, date_from, date_to))
        except NSEUnavailableError as exc:
            logger.error("%s: %s", symbol, exc)
            failures.append(symbol)
            stopped_early = True
            break
        except FactsError as exc:
            logger.error("%s: %s", symbol, exc)
            failures.append(symbol)

    if not histories:
        logger.error("no data retrieved; CSV was not written")
        return 2
    try:
        output_path, row_count = write_csv(output_file, histories, fields)
    except (OSError, csv.Error) as exc:
        logger.error("could not write CSV: %s", exc)
        return 2
    state = "partial " if failures else ""
    print("wrote %sCSV: %d symbols, %d daily rows" %
          (state, len(histories), row_count))
    if stopped_early:
        logger.warning(
            "not attempted after NSE became unavailable: %d symbols",
            len(symbols) - len(histories) - len(failures))
    print(output_path)
    for history in histories:
        print(render_summary(history))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
