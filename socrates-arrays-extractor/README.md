# Socrates Platform Timing Arrays Extractor

**Created by** FatoYo November 2025

A Python script that collects the timing arrays and reversals from the Socrates Platform into the Socrates database (`socrates.sqlite`). It logs in once with a headless browser and reads everything else over plain HTTP, so it is fast and sends few requests.

## What it does

After logging in, for each ticker it:

- stores the timing array of each chosen timeframe as data (the bar values, not a picture), with the raw response kept for audit
- stores the reversals of each chosen timeframe: active and elected for daily, weekly and monthly, active only for quarterly and yearly (the site lists no elected ones for them)
- supports Daily (D), Weekly (W), Monthly (M), Quarterly (Q) and Yearly (Y); some markets have no quarterly or yearly array, but their reversals are still stored
- optionally, with `--screenshots`, draws each array from its data into the same cropped PNG the site's popup produced

Everything goes into one `socrates.sqlite` next to `config.json`, created on the first run. The market catalogue and the Twelve Data symbol mapping are built into it from the shared `socrates-common` migrations.

## Installation

### First-time setup

1. Make sure you have Python 3.11 or higher installed
2. Keep the `socrates-common` folder of the repository next to this one (it holds the database setup and the array drawing); the script needs nothing else from the Socrates web app
3. Configure your credentials and markets in `config.json` (see Configuration section)
4. Run the script - it will automatically create the virtual environment and install dependencies on first run

```bash
./socrates-arrays.sh
```

The script automatically handles virtual environment creation and dependency installation when run for the first time.

### Configuration

Copy `config.example.json` to `config.json` and fill in your Socrates Platform credentials and ticker settings. `config.json` is git-ignored so your password is never committed. When you use the Socrates web app (`socrates-app`), its Settings page edits this file for you.

```bash
cp config.example.json config.json
```

```json
{
  "credentials": {
    "url": "https://standard.socratesplatform.com/",
    "username": "your-email@example.com",
    "password": "your-password"
  },
  "tickers": {
    "TQQQ": {
      "marketId": "6227aa32cd03993bec015eca",
      "archivePath": "/path/to/arrays/TQQQ"
    }
  }
}
```

Each market is a key (the ticker, your label for it) with its Socrates market ID (`marketId`); the script opens the market's current analysis from the ID. `archivePath` is only needed with `--screenshots`. The Socrates web app fills both in when you add a market on its Settings page.

#### Finding a market ID

1. Log in to the Socrates Platform and open the market's page.
2. View the page source: `Ctrl` + `U` (Windows, Linux) or `Option` + `Cmd` + `U` (Mac).
3. Search the source for `ResearchItemId`. Its `value` is the market ID, 24 characters, e.g. `5c41719e2bbac1517cff4b48` for VOO.

The ID in the page's address (`analysisId=…`) is a different one: it changes with every new analysis.

## Usage

Run the script using the provided shell wrapper:

```bash
./socrates-arrays.sh [options]
```

### Examples

Extract daily arrays for TQQQ:
```bash
./socrates-arrays.sh -d --ticker "TQQQ"
```

Extract all timeframes and their reversals for two tickers:
```bash
./socrates-arrays.sh -dwmqy --ticker "TQQQ,UCO"
```
Store only the weekly and monthly reversals, without arrays:
```bash
./socrates-arrays.sh -wm --reversals-only
```
Store only the weekly arrays of all configured tickers, without reversals:
```bash
./socrates-arrays.sh -w --arrays-only
```
Also save the daily arrays as pictures:
```bash
./socrates-arrays.sh -d --screenshots
```

Also show progress (login steps, each array processed and saved):
```bash
./socrates-arrays.sh -dwm --log-level debug
```

### Options

- `-d, --daily`: Daily timeframe
- `-w, --weekly`: Weekly timeframe
- `-m, --monthly`: Monthly timeframe
- `-q, --quarterly`: Quarterly timeframe
- `-y, --yearly`: Yearly timeframe
- `--arrays-only`: Store only the arrays, without the reversals
- `--reversals-only`: Store only the reversals, without the arrays

Without either, both the arrays and the reversals are stored. The two can't be combined.
- `--screenshots`: Also save each array as a cropped PNG in the ticker's archive folder
- `--ticker TICKER`: Comma-separated list of tickers (e.g., TQQQ,UCO)
- `--log-level LEVEL`: Lowest level of log messages to show: `debug`, `info` (default), `warning` or `error`
- `--config PATH`: Config file to use (default: `config.json` next to the script)

The timeframe flags can be combined (`-dwm`). If none is given, Daily is used.
If no ticker is specified, all tickers in config.json are processed.
`--screenshots` needs an `archivePath` per ticker (see Configuration); without it, no folders are needed.

## Logging

Every output line has a date, time and level:

```
[2026-11-11 08:48:19] INFO    Starting extraction for 23 ticker(s), arrays: D, with reversals
[2026-11-11 08:48:21] DEBUG   Logging in to Socrates Platform...
[2026-11-11 08:48:31] DEBUG   Login successful
[2026-11-11 08:48:36] DEBUG   Array: TQQQ D 2026-11-11
[2026-11-11 08:48:36] DEBUG   Reversals: TQQQ D, 10 active and 10 elected on the site, 20 new, 0 newly elected
[2026-11-11 08:49:50] WARNING Outdated: SLV D, no new analysis since 2026-11-10 04:38 UTC
[2026-11-11 08:50:31] ERROR   Failed: UCO - D array: the Socrates Platform returned HTTP 500
[2026-11-11 08:51:40] ERROR   Extraction finished with errors: 21 array(s) stored, 22 reversal table(s) stored, failed: UCO D, outdated: SLV D
```

`Array:` is logged once the array's data is stored (or `(already stored)` when the analysis is unchanged since a previous run). `Reversals:` reports the counts. With `--screenshots`, a `Saved: 20261111 D TQQQ.png` line follows each array.

| Level | Used for |
|-------|----------|
| `INFO` | Start of the run, `Extraction complete! …`, and a market that has no quarterly or yearly array |
| `DEBUG` | Progress: login, each array stored and each reversal table stored |
| `WARNING` | An array is outdated (see below), tickers given with `--ticker` that are not in `config.json` (they are skipped), or the run was stopped with Ctrl+C |
| `ERROR` | An array, a set of reversals, the login or the browser failed. The message gives a short reason instead of a stack trace, and the final summary lists what failed |

By default (`--log-level info`) the `INFO`, `WARNING` and `ERROR` lines are shown, so errors always appear. Add `--log-level debug` to also see the `DEBUG` progress lines. The example above is a run with `--log-level debug`.

## Error Handling and Exit Status

- If one timeframe fails, the error is logged and the run continues. The final line lists what failed so you can run just those again, e.g. `./socrates-arrays.sh -d --ticker UCO`.
- If the login fails, Chrome cannot start, or the browser crashes, the run stops with an error message and closes the browser.
- A market with no quarterly or yearly array is logged at `INFO`, not counted as a failure; its reversals for that timeframe are still stored.

| Status | Meaning |
|--------|---------|
| `0` | Everything requested was stored and the arrays are current |
| `1` | At least one timeframe failed, or the run stopped because of a login, browser or config error |
| `2` | Nothing failed, but the site still showed the previous period's array for some tickers |
| `130` | Stopped with Ctrl+C |

## Outdated arrays

Sometimes the Socrates Platform hasn't updated yet and still shows the previous period's array. Its data is still stored (it is a real analysis), it is logged as outdated with the analysis's creation time, its reversals are skipped, and the run exits with status `2`. An array whose analysis is unchanged since a previous run is not fetched again.

## How it reads the site

The browser (headless) is used only to log in. Its session cookies are then used for plain HTTP requests: one request per ticker page (for the market, the analysis IDs and the request token) and one small data request per array and per reversal table. Daily, weekly and monthly reversals come from the table the R key shows; quarterly and yearly ones from the chart's reversal lines, which carry the same position, Major and Extended flags but no order number. The site answers more than about one ticker page every 5 seconds with HTTP 429, so page requests are paced; after a 429 the request waits and tries again. The data requests in between are not paced.

With `--screenshots`, one ticker page is opened in the browser and every array is drawn on it from its data, using the site's own styles, so the PNG is identical to the one the site's popup produced.

## The database

Everything is stored in `socrates.sqlite` next to `config.json`, shared with the Socrates web app. Its schema and the market catalogue come from the migrations in the `socrates-common` folder, applied on the first open.

- `arrays` and `array_cells`: one row per array (keyed by its analysis ID) and one row per value (12 columns x 9 indicators), with the full date of each column.
- `reversals`: one row per reversal, with its market, timeframe, direction, price, the position and order numbers, the Major, Double and Extended flags, and whether it is active or elected (and in which day, week or month). New reversals are added and an elected one is updated, so elected reversals are kept after they leave the site's list. Each row records the analysis it was first seen in (`source`), first seen elected in (`elected_source`) and last seen in (`last_source`).
- `analyses`: every analysis seen, with its creation time decoded from the ID.
- `markets` and `market_symbols`: the Socrates market catalogue and the Twelve Data symbol for each market.

## Requirements

- Python 3.11+
- Chrome browser (for the login)
- Valid Socrates Platform account

## Troubleshooting

### Permission denied error
If you get a "Permission denied" error when running the script:
```bash
chmod +x socrates-arrays.sh
```

### Python not found
If you get "python3: command not found":
- On macOS: Install Python via Homebrew or python.org
- On Linux: `sudo apt install python3 python3-venv` (Ubuntu/Debian)

### Virtual environment creation fails
If venv creation fails, try:
```bash
python3 -m pip install --user virtualenv
python3 -m virtualenv venv
```

### Chrome/ChromeDriver issues
Ensure Chrome browser is installed and up to date. The script uses Chrome's built-in WebDriver.

## License

Copyright (C) 2025-2026 FatoYo

Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0), see [LICENSE](../LICENSE). This project is not affiliated with Armstrong Economics or the Socrates Platform. It needs your own subscription, and you are responsible for following those sites' terms of use.
