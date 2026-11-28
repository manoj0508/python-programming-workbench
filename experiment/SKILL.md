---
name: nse-quote-reader
description: >-
  Reads NSE daily open and close prices for configured symbols and exports
  the requested date range to CSV.
---

# NSE daily price export

The script reads `experiment/EQ_Input.json` and writes the configured output
file. `EQs` must be a list of NSE symbols. Set `date_from` and `date_to` in
`YYYY-MM-DD` format; a future `date_to` is capped to today's date in IST.
The script splits large ranges into smaller requests so the NSE endpoint's
per-request row limit does not omit earlier trading days.
The input's `price_basis` is `adjusted`: historical prices before supported
bonus and face-value split ex-dates are scaled to the post-action share basis.
Cash dividends are not total-return adjusted. A rights issue that needs
adjustment causes that symbol to be rejected rather than guessed.

The configured CSV contains one row per symbol and trading date, with Symbol,
Date, Opening (INR), Close (INR), and daily Profit/loss (percentage %). Daily
profit/loss is calculated from open to close; positive values include `+` and
negative values include `-`. Non-trading days have no row. A concise trend,
close-range, and moving-average summary is also printed for each symbol.
If individual symbols fail, the script reports them and writes a partial CSV
with a nonzero exit status. If NSE is unavailable or rate-limits requests, it
stops fetching rather than continuing to send requests.

For detailed diagnostics, including request ranges, corporate actions, and
large day-to-day moves (without logging every price row), use:

```bash
python3 experiment/facts.py --debug --log-file experiment/facts-debug.log
```

From the repository root, run:

```bash
python3 experiment/facts.py
```

By default, the script reads `experiment/EQ_Input.json`. Use `--input PATH` to
select another JSON input. Relative `output_file` paths are resolved from the
repository root.

## HTTPS certificates

Use the same Python environment that runs the script. From the repository root,
install or update the certificate bundle:

```bash
python -m pip install --upgrade -r requirements.txt
```

On Windows, use `py -m pip` or `.venv\Scripts\python.exe -m pip` instead of
`python -m pip`. The script uses `certifi`'s public root certificates on
macOS, Windows, and Linux; it does not rely on the system's OpenSSL CA path.
For Python.org's macOS installation, `Install Certificates.command` is an
additional fix for other Python programs that use the interpreter's default
CA store, but it is not normally needed by this script.

If you're on a work network that intercepts HTTPS, ask the administrator for
the trusted root CA in PEM format. Set `SSL_CERT_FILE` to that file; the script
adds it to the certifi bundle and continues to verify certificates:

```bash
export SSL_CERT_FILE="/path/to/organization-ca.pem"   # macOS/Linux
$env:SSL_CERT_FILE = "C:\path\to\organization-ca.pem"  # PowerShell
```

Do not disable TLS verification. After setting up certificates, run:

```bash
python3 experiment/facts.py
```

No SEC User-Agent, name, or email is needed. This tool reads stock-price
history, not quarterly company fundamentals or earnings filings.

The NSE website's chart endpoint is not a guaranteed stable market-data feed
and may change or refuse automated requests. If it does, check the NSE quote
page or use an authorized market-data provider. The trend summary describes
past closes only; it is not a forecast or investment advice.
