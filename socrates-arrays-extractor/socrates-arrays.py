"""
Socrates Platform Timing Arrays Extractor

Collects the Daily, Weekly, Monthly, Quarterly and Yearly timing arrays and reversals from the
Socrates Platform into the Socrates database (socrates.sqlite).

The browser (headless Chromium) is used only to log in; everything after that is plain HTTP with the
login session's cookies. The array images are not downloaded: each array comes as data and, with
--screenshots, is drawn from that data into the same PNG the site's popup produced.
"""

import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Disable Selenium Manager's anonymous usage stats (sent to plausible.io)
os.environ.setdefault("SE_AVOID_STATS", "true")

import requests
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.common.exceptions import (
    InvalidSessionIdException, NoSuchElementException, NoSuchWindowException,
    TimeoutException, WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from PIL import Image

# The shared Socrates database component (schema, migrations, market catalogue)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "socrates-db"))
import socratesdb

PAGE_LOAD_TIMEOUT = 60  # seconds; stops a page that never finishes loading from hanging the login
HTTP_TIMEOUT = 60       # seconds for each HTTP request
OUTDATED_EXIT = 2       # exit status: nothing failed, but some arrays were the previous period's
PAGE_GAP = 5            # seconds from one ticker page request to the next; faster ones get HTTP 429
RATE_LIMIT_WAIT = 10    # seconds to wait after an HTTP 429 before trying again
RATE_LIMIT_RETRIES = 3

FRAME_NAMES = {'D': 'Daily', 'W': 'Weekly', 'M': 'Monthly', 'Q': 'Quarterly', 'Y': 'Yearly'}
TIMELEVELS = {'D': 1, 'W': 2, 'M': 3, 'Q': 4, 'Y': 5}
# Reversals come from two requests. The R-key table (active and elected, with order numbers) exists
# for D, W and M; for Q and Y only the chart's reversal lines exist, which list the active ones.
TABLE_REVERSAL_FRAMES = ('D', 'W', 'M')
DATED_FRAMES = ('D', 'W', 'M')  # frames whose array date says whether the site is up to date
OBJECT_ID_RE = re.compile(r'[0-9a-f]{24}')

# The nine array indicators, in the row order the data returns them (0..8)
INDICATORS = ['aggregate', 'l_wave', 'empirical', 'long_term', 'trading_cycle',
              'direction_change', 'panic_cycle', 'internal_volatility', 'overnight_volatility']

# Per indicator: the site's CSS class, the label shown, the help id, and whether the label carries
# the (cosmetic) tooltipstered class. Used only to redraw the popup for --screenshots.
ARRAY_ROWS = [
    ('aggregate', 'Aggregate', 'composite', 'helpComposite', True),
    ('l_wave', 'L-Wave', 'compositeII', 'helpCompositeII', False),
    ('empirical', 'Empirical', 'empirical', 'helpEmpirical', True),
    ('long_term', 'Long Term', 'longterm', 'helpLongterm', False),
    ('trading_cycle', 'Trading Cycle', 'tradingCycle', 'helpTradingCycle', True),
    ('direction_change', 'Direction Change', 'directionChange', 'helpDirection', True),
    ('panic_cycle', 'Panic Cycle', 'panicCycle', 'helpPanic', True),
    ('internal_volatility', 'Internal Volatility', 'volatility', 'helpVolatility', True),
    ('overnight_volatility', 'Overnight Volatility', 'ovnVolatility', 'helpOvnVolatility', True),
]
# The Trading Cycle row has no above/below; its colour decides the CSS class.
TC_CLASS = {'#25AE60': 'up', '#E94D41': 'negative', '#F1C50E': 'neutral'}

log = logging.getLogger('socrates-arrays')

def setup_logging(level_name):
    """Log lines look like: [2026-11-11 08:48:19] INFO    message"""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter('[%(asctime)s] %(levelname)-7s %(message)s',
                                           '%Y-%m-%d %H:%M:%S'))
    log.handlers[:] = [handler]
    log.setLevel(getattr(logging, level_name.upper()))
    log.propagate = False

class ExtractionError(Exception):
    """A failure whose message is already readable"""

class BrowserGone(Exception):
    """The browser crashed or was closed, so the login session is lost"""

def browser_is_gone(e):
    msg = getattr(e, 'msg', None) or ''
    return (isinstance(e, (InvalidSessionIdException, NoSuchWindowException))
            or 'chrome not reachable' in msg or 'session deleted' in msg
            or 'disconnected' in msg)

def describe_error(e):
    """Short, readable reason for a failure instead of a Python, Selenium or requests stack trace"""
    if isinstance(e, (ExtractionError, BrowserGone)):
        return str(e)
    if isinstance(e, TimeoutException):
        return 'the page did not respond in time (the Socrates Platform may be slow or unavailable)'
    if isinstance(e, NoSuchElementException):
        return 'an expected element was not found on the page (the page layout may have changed)'
    if isinstance(e, requests.Timeout):
        return 'the request timed out (the Socrates Platform may be slow or unavailable)'
    if isinstance(e, requests.ConnectionError):
        return 'could not connect to the Socrates Platform'
    if isinstance(e, requests.HTTPError):
        status = e.response.status_code if e.response is not None else '?'
        return f'the Socrates Platform returned HTTP {status}'
    if isinstance(e, WebDriverException):
        if browser_is_gone(e):
            return 'the browser closed unexpectedly'
        lines = (e.msg or '').strip().splitlines()
        return f'browser error ({lines[0]})' if lines else 'browser error'
    if isinstance(e, OSError):
        return f'file error - {e.strerror or e}' + (f': {e.filename}' if e.filename else '')
    lines = str(e).strip().splitlines()
    return f'{type(e).__name__}: {lines[0]}' if lines else type(e).__name__

DEFAULT_CONFIG = Path(__file__).parent / "config.json"

def load_config(config_path=DEFAULT_CONFIG):
    """Load configuration from config.json (by default the one next to this script)"""
    config_path = Path(config_path)
    if not config_path.exists():
        raise ExtractionError(f"config file not found: {config_path}")
    try:
        with open(config_path) as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        raise ExtractionError(f"{config_path.name} is not valid JSON (line {e.lineno}: {e.msg})") from None

def container_chrome(options):
    """Settings for Chromium in a container (the Socrates Docker image sets these variables):
    CHROME_BIN and CHROMEDRIVER_PATH point at the installed browser and driver, so Selenium
    never downloads one; CHROME_NO_SANDBOX=1 is needed when the container drops all privileges."""
    if os.environ.get("CHROME_BIN"):
        options.binary_location = os.environ["CHROME_BIN"]
    if os.environ.get("CHROME_NO_SANDBOX") == "1":
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
    return Service(executable_path=os.environ["CHROMEDRIVER_PATH"]) if os.environ.get("CHROMEDRIVER_PATH") else Service()

def setup_driver():
    """Start a headless Chrome, used only for the login (and drawing images with --screenshots)"""
    options = Options()
    options.add_argument('--headless=new')
    options.add_argument('--disable-gpu')
    options.add_argument('--user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36')
    options.add_argument('--window-size=1320,800')
    options.add_argument('--disable-blink-features=AutomationControlled')
    # Less memory: no extensions, background services or translation, and a small cache
    for flag in ('--disable-extensions', '--disable-background-networking', '--disable-component-update',
                 '--disable-default-apps', '--disable-sync', '--no-first-run',
                 '--disable-features=Translate,OptimizationHints,MediaRouter', '--disk-cache-size=33554432'):
        options.add_argument(flag)
    options.add_experimental_option('excludeSwitches', ['enable-automation'])
    options.add_experimental_option('useAutomationExtension', False)
    service = container_chrome(options)
    driver = webdriver.Chrome(options=options, service=service)
    driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)
    driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    return driver

def login(driver, config):
    """Log in to the Socrates Platform in the browser"""
    log.debug("Logging in to Socrates Platform...")
    submitted = False
    try:
        driver.get(config['credentials']['url'])
        login_link = WebDriverWait(driver, 10).until(
            EC.element_to_be_clickable((By.LINK_TEXT, "Login")))
        login_link.click()
        email_field = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "input[placeholder='Enter your email address']")))
        email_field.send_keys(config['credentials']['username'])
        password_field = driver.find_element(By.CSS_SELECTOR, "input[placeholder='Enter your password']")
        password_field.send_keys(config['credentials']['password'])
        submit_button = driver.find_element(By.XPATH, "//button[text()='Submit']")
        submit_button.click()
        submitted = True
        WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.LINK_TEXT, "Private Blog")))
    except TimeoutException:
        if submitted:
            raise ExtractionError("Login failed: it was not confirmed in time - check the username and "
                                  "password in config.json, or the Socrates Platform is slow") from None
        raise ExtractionError("Login failed: the Socrates Platform login page did not load in time "
                              "(the site may be slow or unavailable)") from None
    except KeyError as e:
        raise ExtractionError(f"Login failed: config.json has no credentials {e}") from None
    except WebDriverException as e:
        raise ExtractionError(f"Login failed: {describe_error(e)}") from None
    log.debug("Login successful")

def quit_driver(driver):
    """Close the browser, ignoring errors from a browser that already crashed"""
    try:
        driver.quit()
    except Exception:
        pass

def session_from_driver(driver):
    """A requests session carrying the browser's login cookies and user agent"""
    session = requests.Session()
    for cookie in driver.get_cookies():
        session.cookies.set(cookie['name'], cookie['value'],
                            domain=cookie.get('domain'), path=cookie.get('path', '/'))
    session.headers['User-Agent'] = driver.execute_script("return navigator.userAgent")
    return session

# ---- Analysis IDs -----------------------------------------------------------------------------

def analysis_time(analysis_id):
    """Creation time (UTC) of a Socrates analysis. Its ID is a MongoDB ObjectId, whose first
    8 hex digits are the Unix time it was created. None for anything else."""
    if not isinstance(analysis_id, str) or not OBJECT_ID_RE.fullmatch(analysis_id):
        return None
    return datetime.fromtimestamp(int(analysis_id[:8], 16), timezone.utc)

def since_text(analysis_id):
    """'no new analysis since 2026-11-01 09:16 UTC', for the Outdated lines"""
    created = analysis_time(analysis_id)
    return f"no new analysis since {created:%Y-%m-%d %H:%M} UTC" if created else "no new analysis yet"

# ---- HTTP -------------------------------------------------------------------------------------

class Pacer:
    """Keeps ticker page requests at least `gap` seconds apart; the site answers faster ones with
    HTTP 429. The array and reversal requests in between are not paced."""
    def __init__(self, gap=PAGE_GAP):
        self.gap = gap
        self.last = None

    def wait(self):
        if self.last is not None and self.gap:
            pause = self.last + self.gap - time.monotonic()
            if pause > 0:
                time.sleep(pause)
        self.last = time.monotonic()

def get_page(session, url, pacer):
    """GET a ticker page, keeping to the site's request limit and retrying after an HTTP 429"""
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        pacer.wait()
        response = session.get(url, timeout=HTTP_TIMEOUT)
        if response.status_code == 429 and attempt < RATE_LIMIT_RETRIES:
            log.debug(f"The site asked to slow down (HTTP 429), waiting {RATE_LIMIT_WAIT} s")
            time.sleep(RATE_LIMIT_WAIT)
            continue
        response.raise_for_status()
        return response.text
    return response.text

def post(session, url, data):
    """POST a data request (array or reversals). These are not rate-limited."""
    response = session.post(url, data=data, headers={'X-Requested-With': 'XMLHttpRequest'},
                            timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    return response

def hidden_value(html, name):
    """The value of a hidden <input> on the page, whatever the order of its attributes"""
    tag = re.search(r'<input\b[^>]*\bname="' + re.escape(name) + r'"[^>]*>', html)
    if not tag:
        return None
    value = re.search(r'\bvalue="([^"]*)"', tag.group(0))
    return value.group(1) if value else None

def parse_page(html):
    """The market, its name, the request token and the five analysis IDs from a ticker page"""
    ids = {code: hidden_value(html, f'DashboardData.{FRAME_NAMES[code]}AnalysisId') for code in FRAME_NAMES}
    return {
        'market_id': hidden_value(html, 'ResearchItemId'),
        'name': hidden_value(html, 'ResearchItemName'),
        'token': hidden_value(html, '__RequestVerificationToken'),
        'ids': ids,
    }

# ---- Arrays -----------------------------------------------------------------------------------

MONTHS = {'Jan': 1, 'Feb': 2, 'Mar': 3, 'Apr': 4, 'May': 5, 'Jun': 6,
          'Jul': 7, 'Aug': 8, 'Sep': 9, 'Oct': 10, 'Nov': 11, 'Dec': 12}

def array_date(label, timeframe, today):
    """Date of a day/week/month array column from its label: "25-Nov" (daily, weekly) or
    "Nov" (monthly). The label has no year, so the year is the one that puts the date closest to
    today: an outdated "31-Dec" array read on 1 January belongs to the year before."""
    if timeframe == 'M':
        month, day = MONTHS[label], 1
    else:
        day_text, month_text = label.split('-')
        month, day = MONTHS[month_text], int(day_text)
    candidates = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            candidates.append(date(year, month, day))
        except ValueError:  # 29-Feb in a year without it
            pass
    if not candidates:
        raise ValueError(label)
    return min(candidates, key=lambda d: abs((d - today).days))

def expected_date(timeframe, today):
    """Oldest date a current day/week/month array can have on `today`. A fresh array is labelled
    with the next trading day: Tuesday-Friday the daily array has that day, at the weekend the
    daily and weekly arrays have the coming Monday, and a monthly array has the 1st of the month."""
    if timeframe == 'D':
        return today
    if timeframe == 'W':
        week_of = today + timedelta(days=2)  # Saturday and Sunday count towards the next week
        return week_of - timedelta(days=week_of.weekday())
    return today.replace(day=1)

def parse_columns(data):
    """The array data request's JSON into a list of 12 columns, each with its label and the nine
    indicator cells (value 0..1, above/below flag, and the trading-cycle colour)."""
    columns = []
    for key in sorted((k for k in data if k.isdigit()), key=int):
        column = data[key]
        cells = {}
        for row, indicator in enumerate(INDICATORS):
            cell = column.get(str(row))
            if cell is None:
                continue
            cells[indicator] = {'value': float(cell['value']),
                                'above': int(bool(cell['above'])),
                                'color': cell.get('color')}
        columns.append({'label': column['date'], 'cells': cells, 'date': None})
    return columns

def assign_dates(columns, timeframe, today):
    """Give every column a full date and return the array's own date (its second column). Quarterly
    and yearly labels carry the year; day/week/month labels do not, so the year is walked across
    the columns from the second one (which is dated nearest to today)."""
    labels = [c['label'] for c in columns]
    if timeframe == 'Y':
        for c in columns:
            c['date'] = date(int(c['label']), 1, 1)
    elif timeframe == 'Q':
        for c in columns:
            month_text, year_text = c['label'].split('-')
            c['date'] = date(int(year_text), MONTHS[month_text], 1)
    else:
        month_day = []
        for label in labels:
            if timeframe == 'M':
                month_day.append((MONTHS[label], 1))
            else:
                day_text, month_text = label.split('-')
                month_day.append((MONTHS[month_text], int(day_text)))
        years = [None] * len(columns)
        years[1] = array_date(labels[1], timeframe, today).year
        for k in range(2, len(columns)):
            years[k] = years[k - 1] + (1 if month_day[k][0] < month_day[k - 1][0] else 0)
        years[0] = years[1] - (1 if month_day[0][0] > month_day[1][0] else 0)
        for k, c in enumerate(columns):
            try:
                c['date'] = date(years[k], month_day[k][0], month_day[k][1])
            except ValueError:
                c['date'] = None
    return columns[1]['date']

def fetch_array(session, site, market_id, analysis_id, token):
    """The timing array of one analysis, as data. Returns (columns JSON, raw text)."""
    response = post(session, f"{site}/DataArray/GetForecastArrayAsJson",
                    {'marketId': market_id, 'analysisId': analysis_id, '__RequestVerificationToken': token})
    try:
        return response.json(), response.text
    except ValueError:
        raise ExtractionError("the array data was not valid JSON (the page layout may have changed)") from None

def array_filename(day, code, ticker):
    return f"{day:%Y%m%d} {code} {ticker}.png"

# ---- Reversals --------------------------------------------------------------------------------

def reversal_period(text):
    """Start of the period a reversal was elected in: "Nov 19 2026" (daily),
    "Week of Nov 16 2026" (weekly) or "Month of May 2026" (monthly)."""
    parts = text.removeprefix('Week of ').removeprefix('Month of ').split()
    if len(parts) == 3:
        return date(int(parts[2]), MONTHS[parts[0]], int(parts[1]))
    if len(parts) == 2:
        return date(int(parts[1]), MONTHS[parts[0]], 1)
    raise ValueError(text)

KNOWN_TAGS = {'ReversalPosition', 'Importance', 'MajorMinor', 'Extended'}
unknown_tags = set()  # tags already reported, so each one is logged once per run

def parse_reversal_table(html):
    """The reversal table HTML into a title and one row per reversal, mirroring what the browser
    used to read: active rows carry the direction on the row, elected cells carry it in their text.
    Raises when the table has neither an Active nor an Elected block (e.g. a monthly changeover)."""
    soup = BeautifulSoup(html, 'html.parser')
    blocks = {}
    for block in soup.select('.block'):
        title_el = block.select_one('.title-bl')
        blocks[title_el.get_text(strip=True) if title_el else ''] = block
    active = next((t for t in blocks if t.endswith('Active Reversals')), None)
    elected = next((t for t in blocks if t.endswith('Elected Reversals')), None)
    if not active and not elected:
        shown = ', '.join(t for t in blocks if t) or 'empty'
        raise ExtractionError(f"unexpected table: {shown}")

    def texts(cell):
        return [t.strip() for t in cell.find_all(string=True, recursive=False) if t.strip()]

    def tags(cell):
        return [{'type': s.get('data-type'), 'value': s.get('data-value') or '',
                 'kind': s.get('data-reversaltype') or '', 'text': s.get_text(strip=True)}
                for s in cell.select('[data-type]')]

    rows = []
    if active:
        for tr in blocks[active].select('.tr'):
            cells = tr.find_all(class_='td', recursive=False)
            if not cells:
                continue
            side = cells[0].get_text(strip=True)
            for cell in cells[1:]:
                rows.append({'status': 'active', 'side': side, 'text': texts(cell), 'tags': tags(cell)})
    if elected:
        for cell in blocks[elected].select('.tr > .td'):
            rows.append({'status': 'elected', 'text': texts(cell), 'tags': tags(cell)})
    return (active or elected), rows

def parse_reversal(row):
    """One reversal from the table: direction, price, indicators and, once elected, its period"""
    text, tag_list = row['text'], row['tags']
    tags = {t['type']: t['value'] for t in tag_list}
    # "Dbl" (double reversal) has not been seen on the site yet, so it is recognised by its label
    # or a "Double" value on any tag
    double = any(t['text'] == 'Dbl' or 'Double' in (t['value'], t['kind']) for t in tag_list)
    for t in tag_list:
        if t['type'] not in KNOWN_TAGS and t['text'] != 'Dbl' and t['type'] not in unknown_tags:
            unknown_tags.add(t['type'])
            log.warning(f"Unknown reversal tag {t['type']}={t['value']} ('{t['text']}'), not saved")
    side = row['side'] if row['status'] == 'active' else (text[1] if len(text) > 1 else '')
    direction = side.split()[0].lower() if side else ''
    if direction not in ('bullish', 'bearish') or not text:
        raise ValueError(f"unexpected reversal {' / '.join(text) or 'without text'}")
    elected = None
    if row['status'] == 'elected':
        if len(text) < 3:
            raise ValueError(f"elected reversal without a period: {' / '.join(text)}")
        elected = reversal_period(text[2]).isoformat()
    return {
        'status': row['status'],
        'direction': direction,
        'price': float(text[0].replace(',', '')),
        'position': int(tags['ReversalPosition']) if 'ReversalPosition' in tags else None,
        'major': int(tags.get('MajorMinor') == 'Major'),
        'double': int(double),
        'extended': int('Extended' in tags),
        'order_number': int(tags['Importance']) if 'Importance' in tags else None,  # the site's tag name
        'elected_period': elected,
    }

def parse_reversal_lines(data):
    """The reversal-lines response into active reversals. Each line is [period start (ms), price,
    position, major/minor, flag]: position 1-4, or 5 for an Extended reversal (which has no
    position); 1 = Minor, 2 = Major. The lines carry no order number and no elected reversals."""
    reversals = []
    for key, direction in (('bearishReversals', 'bearish'), ('bullishReversals', 'bullish')):
        for line in data.get(key) or []:
            if len(line) < 4 or line[2] not in (1, 2, 3, 4, 5) or line[3] not in (1, 2):
                raise ValueError(f"unexpected reversal line {line}")
            reversals.append({
                'status': 'active',
                'direction': direction,
                'price': float(line[1]),
                'position': None if line[2] == 5 else int(line[2]),
                'major': int(line[3] == 2),
                'double': 0,
                'extended': int(line[2] == 5),
                'order_number': None,
                'elected_period': None,
            })
    return reversals

def fetch_reversal_lines(session, site, market_id, analysis_id, token):
    """The active reversals of one analysis from the chart's reversal lines (used for Q and Y)"""
    response = post(session, f"{site}/Chart/GetReversalsForFullscreen",
                    {'marketId': market_id, 'analysisId': analysis_id, '__RequestVerificationToken': token})
    try:
        return parse_reversal_lines(response.json())
    except (ValueError, KeyError, TypeError) as e:
        raise ExtractionError(f"could not read the reversal lines: {e}") from None

def fetch_reversals(session, site, market_id, daily_id, timeframe, token):
    """The reversal table for one timeframe (always requested with the daily analysis ID), parsed.
    Returns (title, parsed reversals)."""
    response = post(session, f"{site}/Chart/GetReversalTableFullscreen",
                    {'marketId': market_id, 'timelevel': TIMELEVELS[timeframe],
                     'dailyAnalysisId': daily_id, '__RequestVerificationToken': token})
    try:
        html = response.json()['html']
    except (ValueError, KeyError):
        raise ExtractionError("the reversals response was not valid (the page layout may have changed)") from None
    title, rows = parse_reversal_table(html)
    name = FRAME_NAMES[timeframe]
    if not title.startswith(name):
        raise ExtractionError(f"expected the {name} reversals, the site returned '{title}'")
    try:
        return title, [parse_reversal(row) for row in rows]
    except (KeyError, ValueError) as e:
        raise ExtractionError(f"could not read the reversals table: {e}") from None

# ---- Database ---------------------------------------------------------------------------------

def record_analysis(db, analysis_id, market_id, timeframe, now):
    """Store the analysis (idempotent), so arrays and reversals can reference it. The caller holds
    the transaction."""
    created = analysis_time(analysis_id)
    db.execute("INSERT OR IGNORE INTO analyses (analysis_id, market_id, timeframe, created, first_seen) "
               "VALUES (?, ?, ?, ?, ?)",
               (analysis_id, market_id, timeframe,
                created and created.strftime('%Y-%m-%d %H:%M:%S'), now))

def store_array(db, analysis_id, market_id, timeframe, array_day, columns, raw, now):
    """Store one analysis, its array and its 108 cells in one transaction (idempotent on the ID)"""
    with db:
        record_analysis(db, analysis_id, market_id, timeframe, now)
        db.execute("DELETE FROM array_cells WHERE analysis_id = ?", (analysis_id,))
        db.execute("INSERT OR REPLACE INTO arrays (analysis_id, array_date, raw, fetched_at) "
                   "VALUES (?, ?, ?, ?)", (analysis_id, array_day.isoformat(), raw, now))
        db.executemany("INSERT INTO array_cells (analysis_id, col, indicator, date, label, value, above, color) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       [(analysis_id, col, indicator,
                         c['date'].isoformat() if c['date'] else None, c['label'],
                         cell['value'], cell['above'], cell['color'])
                        for col, c in enumerate(columns) for indicator, cell in c['cells'].items()])

def store_reversals(db, market_id, timeframe, reversals, today, source):
    """Merge one reversal table read into the reversals table. A reversal is the same one when its
    market, timeframe, direction, price and position match: a known active one is updated, or marked
    elected when it shows up on the elected side, and anything new is added. Returns (added, elected)."""
    day = today.isoformat()
    added = newly_elected = 0
    with db:
        known = db.execute("SELECT id, direction, price, position, status, elected_period FROM reversals "
                           "WHERE market_id = ? AND timeframe = ?", (market_id, timeframe)).fetchall()
        used = set()

        def find(r, status, period=None):
            for rid, direction, price, position, st, ep in known:
                if (rid not in used and st == status
                        and (direction, price, position) == (r['direction'], r['price'], r['position'])
                        and (status == 'active' or ep == period)):
                    used.add(rid)
                    return rid
            return None

        # Elected ones first, so a reversal that was just elected is matched to its active row
        for r in sorted(reversals, key=lambda r: r['status'] != 'elected'):
            rid = find(r, r['status'], r['elected_period'])
            if rid is None and r['status'] == 'elected':
                rid = find(r, 'active')
                if rid is not None:
                    newly_elected += 1
                    db.execute("UPDATE reversals SET elected_source = COALESCE(elected_source, ?) WHERE id = ?",
                               (source, rid))
            if rid is not None:
                db.execute("UPDATE reversals SET major = ?, double = ?, extended = ?, order_number = ?, "
                           "status = ?, elected_period = ?, last_source = ? WHERE id = ?",
                           (r['major'], r['double'], r['extended'], r['order_number'],
                            r['status'], r['elected_period'], source, rid))
            else:
                db.execute("INSERT INTO reversals (market_id, timeframe, direction, price, position, major, "
                           "double, extended, order_number, status, elected_period, first_seen, source, "
                           "elected_source, last_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (market_id, timeframe, r['direction'], r['price'], r['position'], r['major'],
                            r['double'], r['extended'], r['order_number'], r['status'], r['elected_period'],
                            day, source, source if r['status'] == 'elected' else None, source))
                added += 1
    return added, newly_elected

def ensure_market(db, market_id, ticker, name, now):
    """Add a market the catalogue doesn't have yet (a ticker tracked but not in the shipped list)"""
    if db.execute("SELECT 1 FROM markets WHERE market_id = ?", (market_id,)).fetchone():
        return
    with db:
        db.execute("INSERT INTO markets (market_id, ticker, name, sector) VALUES (?, ?, ?, ?)",
                   (market_id, ticker, name, None))
    log.debug(f"Added market {ticker} ({market_id}) to the catalogue")

# ---- Screenshots (optional) -------------------------------------------------------------------

# Writes the array's year at the right end of the title bar, in the style of the date labels
YEAR_SCRIPT = """
const title = document.querySelectorAll('#move-popup-01 .title-bl')[1];
if (!title) return false;
title.style.display = 'flex';
title.style.justifyContent = 'space-between';
title.style.alignItems = 'center';
const year = document.createElement('span');
year.textContent = arguments[0];
year.style.cssText = 'color:#fff;font-size:11px;font-family:ProximaNova-Regular';
title.appendChild(year);
return true;
"""

# Shows a prebuilt array popup on the open page, styled exactly as the site styles its own popup
RENDER_SCRIPT = """
const [html, title] = arguments;
const existing = document.querySelector('#move-popup-01');
if (existing) existing.remove();
document.body.insertAdjacentHTML('beforeend', html);
const popup = document.querySelector('#move-popup-01');
if (popup) {
    popup.style.cssText = 'position:absolute;top:100px;left:100px;width:100%;max-width:1000px;height:auto;z-index:999999;display:block;visibility:visible;overflow:visible;opacity:1';
    const blockDiv = popup.querySelector('.block.block-3c');
    if (blockDiv) {
        blockDiv.style.cssText = 'background-color:rgb(43,51,66);border:2px solid #666;border-radius:5px;padding:20px;width:auto;height:auto;overflow:visible';
        document.body.classList.add('premium-mt-page');
        popup.querySelectorAll('.title-bl')[1].textContent = title;
        popup.querySelectorAll('.dateRowLabel').forEach(el => el.style.cssText = 'color:#fff;font-size:11px;text-align:center;font-family:ProximaNova-Regular');
        popup.querySelectorAll('td.datalabel').forEach(el => el.style.cssText = 'color:#fff;font-size:12px;font-family:ProximaNova-Regular');
        const table = blockDiv.querySelector('table');
        if (table) table.style.cssText = 'color:#fff;font-size:12px';
    }
}
return !!popup;
"""

def build_popup_html(timeframe, columns):
    """The array popup HTML, rebuilt from the data with the same structure the site's popup uses"""
    out = ['<div id="move-popup-01"><div class="bl-chart bl-chart-01"><div class="block block-3c">',
           '<div class="title-bl"></div>', f'<div class="title-bl">{FRAME_NAMES[timeframe]} Timing Arrays</div>',
           '<table class="table table-rev table-dataArray"><tbody>']
    for row, (indicator, label, css, help_id, tip) in enumerate(ARRAY_ROWS):
        position = ' first-child' if row == 0 else ' last-child' if row == len(ARRAY_ROWS) - 1 else ''
        tip_class = ' class="tooltipstered"' if tip else ''
        out.append(f'<tr><td class="td datalabel{position}"><div class="arrayLabel">'
                   f'<label id="{help_id}"{tip_class}>{label}</label></div></td>')
        for c in columns:
            cell = c['cells'][indicator]
            if css == 'tradingCycle':
                state = TC_CLASS.get(cell['color'] or '', '')
            else:
                state = 'greater' if cell['above'] else 'lesser'
            out.append(f'<td class="td dataArrayCell data"><div style="height:{cell["value"] * 100}%;" '
                       f'class="dataArrayItem {css} {state}"></div></td>')
        out.append('</tr>')
    out.append('<tr class="tr date-row"><td class="td text-left"></td>')
    out += [f'<td class="td dateRow"><div class="dateRowLabel">{c["label"]}</div></td>' for c in columns]
    out.append('</tr></tbody></table></div></div></div>')
    return '\n'.join(out)

def crop_image(image_path, driver):
    """Crop the screenshot to the popup, handling Retina (device pixel ratio) displays"""
    img = Image.open(image_path)
    pixel_ratio = driver.execute_script("return window.devicePixelRatio")
    base_left, base_top = 119, 119
    base_width, base_height = 960, 566
    left, top = int(base_left * pixel_ratio), int(base_top * pixel_ratio)
    width, height = int(base_width * pixel_ratio), int(base_height * pixel_ratio)
    cropped = img.crop((left, top, left + width, top + height))
    if pixel_ratio != 1.0:
        cropped = cropped.resize((base_width, base_height), Image.LANCZOS)
    cropped.save(image_path)

def save_screenshot(driver, ticker, timeframe, columns, array_day, path):
    """Draw the array popup from its data on the open page and save the cropped screenshot"""
    if not driver.execute_script(RENDER_SCRIPT, build_popup_html(timeframe, columns),
                                 f"{ticker} {FRAME_NAMES[timeframe]} Timing Arrays"):
        raise ExtractionError("could not draw the array popup")
    if not driver.execute_script(YEAR_SCRIPT, str(array_day.year)):
        log.debug("Title bar not found, the array is saved without the year")
    time.sleep(0.5)
    if not driver.save_screenshot(str(path)):
        raise ExtractionError(f"could not save the screenshot to {path}")
    crop_image(path, driver)

def open_host_page(driver, pacer, tickers):
    """Open one ticker page in the browser; the array popups are drawn on it for --screenshots.
    Returns the market whose page is open, or raises if none of the first three open."""
    for ticker in list(tickers)[:3]:
        try:
            pacer.wait()
            driver.get(tickers[ticker]['url'])
            WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.XPATH, "//*[contains(text(), 'Daily Price Chart')]")))
            time.sleep(1)
            return ticker
        except Exception as e:
            if isinstance(e, WebDriverException) and browser_is_gone(e):
                raise BrowserGone("The browser closed unexpectedly, stopping") from None
            log.error(f"Failed: could not open the {ticker} page: {describe_error(e)}")
    raise ExtractionError("Could not open a ticker page to draw the arrays on")

# ---- The run ----------------------------------------------------------------------------------

def extract(args):
    """Run the extraction. Returns the exit status."""
    frames = [code for code, wanted in
              (('D', args.daily), ('W', args.weekly), ('M', args.monthly),
               ('Q', args.quarterly), ('Y', args.yearly)) if wanted]

    config = load_config(args.config)
    site = config['credentials']['url'].rstrip('/')

    if args.ticker:
        ticker_list = [t.strip().upper() for t in args.ticker.split(',') if t.strip()]
        unknown = [t for t in ticker_list if t not in config['tickers']]
        if unknown:
            log.warning(f"Ignoring ticker(s) not in config.json: {', '.join(unknown)}")
        tickers = {t: config['tickers'][t] for t in ticker_list if t in config['tickers']}
        if not tickers:
            raise ExtractionError("No valid tickers specified")
    else:
        tickers = config['tickers']

    what = (f"reversals: {', '.join(frames)}" if args.reversals_only else
            f"arrays: {', '.join(frames)}" + (", with reversals" if args.reversals else ""))
    log.info(f"Starting extraction for {len(tickers)} ticker(s), {what}")

    today = datetime.now().date()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    arrays_stored = reversals_stored = 0
    failed, outdated, rev_failed, rev_outdated = [], [], [], []

    db = socratesdb.connect(Path(args.config).resolve().parent / socratesdb.DB_NAME)
    pacer = Pacer()
    driver = None
    session = None
    host_ticker = None
    try:
        try:
            driver = setup_driver()
        except WebDriverException as e:
            raise ExtractionError(f"Could not start Chrome: {describe_error(e)}") from None
        login(driver, config)
        session = session_from_driver(driver)
        if args.screenshots:
            host_ticker = open_host_page(driver, pacer, tickers)
        else:
            quit_driver(driver)
            driver = None

        for ticker, ticker_config in tickers.items():
            try:
                page = parse_page(get_page(session, ticker_config['url'], pacer))
            except Exception as e:
                for code in frames:
                    (rev_failed if args.reversals_only else failed).append(f"{ticker} {code}")
                log.error(f"Failed: {ticker} page: {describe_error(e)}")
                continue
            market_id, ids, token = page['market_id'], page['ids'], page['token']
            if not market_id or not token:
                for code in frames:
                    (rev_failed if args.reversals_only else failed).append(f"{ticker} {code}")
                log.error(f"Failed: {ticker} page: the market or the request token was not found")
                continue
            ensure_market(db, market_id, ticker, page['name'], now)

            for code in frames:
                analysis_id = ids.get(code)
                is_outdated = False
                columns = None
                if not analysis_id:
                    msg = f"the {FRAME_NAMES[code]} analysis ID was not on the page"
                    if not args.reversals_only:
                        failed.append(f"{ticker} {code}")
                        log.error(f"Failed: {ticker} - {code} array: {msg}")
                    if args.reversals:
                        rev_failed.append(f"{ticker} {code}")
                        log.error(f"Failed: {ticker} - {code} reversals: {msg}")
                    continue

                if not args.reversals_only:
                    try:
                        stored = db.execute("SELECT array_date FROM arrays WHERE analysis_id = ?",
                                            (analysis_id,)).fetchone()
                        if stored and not args.screenshots:
                            array_day = date.fromisoformat(stored[0])
                        else:
                            data, raw = fetch_array(session, site, market_id, analysis_id, token)
                            columns = parse_columns(data)
                            array_day = assign_dates(columns, code, today)
                            if array_day is None:
                                raise ExtractionError("the array had no date label")
                            store_array(db, analysis_id, market_id, code, array_day, columns, raw, now)
                            if not stored:
                                arrays_stored += 1
                        is_outdated = code in DATED_FRAMES and array_day < expected_date(code, today)
                        if is_outdated:
                            outdated.append(f"{ticker} {code}")
                            log.warning(f"Outdated: {ticker} {code}, {since_text(analysis_id)}")
                        else:
                            log.debug(f"Array: {ticker} {code} {array_day:%Y-%m-%d}"
                                      + ("" if columns else " (already stored)"))
                        if args.screenshots:
                            save_array_image(driver, ticker, ticker_config, code, columns, array_day, is_outdated, analysis_id)
                    except Exception as e:
                        # Quarterly and yearly arrays don't exist for every market; the site answers
                        # HTTP 500 for those. That is "not available here", not a failure.
                        # Its reversals may still exist, so the timeframe goes on to them.
                        if (code in ('Q', 'Y') and isinstance(e, requests.HTTPError)
                                and e.response is not None and e.response.status_code == 500):
                            log.info(f"{ticker} {code}: no {FRAME_NAMES[code].lower()} array for this market")
                        else:
                            failed.append(f"{ticker} {code}")
                            log.error(f"Failed: {ticker} - {code} array: {describe_error(e)}")
                            if isinstance(e, WebDriverException) and browser_is_gone(e):
                                raise BrowserGone("The browser closed unexpectedly, stopping") from None
                            continue

                if args.reversals:
                    if is_outdated:
                        rev_outdated.append(f"{ticker} {code}")
                        log.warning(f"Outdated: {ticker} {code} reversals, {since_text(analysis_id)}; skipped")
                        continue
                    try:
                        with db:
                            record_analysis(db, analysis_id, market_id, code, now)
                        if code in TABLE_REVERSAL_FRAMES:
                            _, reversals = fetch_reversals(session, site, market_id, ids['D'], code, token)
                        else:
                            reversals = fetch_reversal_lines(session, site, market_id, analysis_id, token)
                        added, elected = store_reversals(db, market_id, code, reversals, today, analysis_id)
                        reversals_stored += 1
                        active = sum(r['status'] == 'active' for r in reversals)
                        log.debug(f"Reversals: {ticker} {code}, {active} active and "
                                  f"{len(reversals) - active} elected on the site, {added} new, "
                                  f"{elected} newly elected")
                    except Exception as e:
                        rev_failed.append(f"{ticker} {code}")
                        log.error(f"Failed: {ticker} - {code} reversals: {describe_error(e)}")
    except (ExtractionError, BrowserGone) as e:
        log.error(str(e))
    finally:
        if driver:
            quit_driver(driver)
        db.close()

    level, message, status = run_summary(args, arrays_stored, reversals_stored, failed, outdated,
                                         rev_failed, rev_outdated)
    log.log(level, message)
    return status

def save_array_image(driver, ticker, ticker_config, code, columns, array_day, is_outdated, analysis_id):
    """Draw and save the array PNG for --screenshots, keeping an outdated one that already exists"""
    archive_dir = Path(ticker_config['archivePath'])
    if not archive_dir.is_dir():
        raise ExtractionError(f"archive folder does not exist: {archive_dir}")
    path = archive_dir / array_filename(array_day, code, ticker)
    if is_outdated and path.exists():
        log.warning(f"Outdated: {ticker} {code}; kept {path.name}")
        return
    save_screenshot(driver, ticker, code, columns, array_day, path)
    if is_outdated:
        log.warning(f"Outdated: {ticker} {code}; saved {path.name} (it was missing)")
    else:
        log.debug(f"Saved: {path.name}")

def run_summary(args, arrays_stored, reversals_stored, failed, outdated, rev_failed, rev_outdated):
    """The run's last log line and exit status, shown by the Socrates app as the result"""
    parts = []
    if not args.reversals_only:
        parts.append(f"{arrays_stored} array(s) stored")
    if args.reversals:
        parts.append(f"{reversals_stored} reversal table(s) stored")
    problems = []
    if failed:
        problems.append(f"failed: {', '.join(failed)}")
    if rev_failed:
        problems.append(f"reversals failed: {', '.join(rev_failed)}")
    stale = list(dict.fromkeys([*(outdated if not args.reversals_only else []), *rev_outdated]))
    if stale:
        problems.append(f"outdated: {', '.join(stale)}")
    text = ', '.join(parts + problems)
    if failed or rev_failed:
        return logging.ERROR, f"Extraction finished with errors: {text}", 1
    if stale:
        return logging.WARNING, f"Extraction finished with outdated data: {text}", OUTDATED_EXIT
    return logging.INFO, f"Extraction complete! {text}", 0

def main():
    parser = argparse.ArgumentParser(
        description='Extract Socrates Platform timing arrays and reversals into the Socrates database',
        epilog='Timeframes: -d, -w, -m, -q and -y can be combined (e.g. -dwm); without any, daily is '
               'used. Quarterly and yearly reversals are the active ones only (the site lists no elected ones for them). '
               'Exit status: 0 when everything was stored and current, 1 when anything failed, '
               '2 when nothing failed but some arrays were still the previous period on the site, '
               '130 when interrupted with Ctrl+C.')
    parser.add_argument('-d', '--daily', action='store_true', help='Daily timeframe')
    parser.add_argument('-w', '--weekly', action='store_true', help='Weekly timeframe')
    parser.add_argument('-m', '--monthly', action='store_true', help='Monthly timeframe')
    parser.add_argument('-q', '--quarterly', action='store_true', help='Quarterly timeframe')
    parser.add_argument('-y', '--yearly', action='store_true', help='Yearly timeframe')
    parser.add_argument('--reversals', action='store_true',
                        help='Also store the reversals of the chosen timeframes')
    parser.add_argument('--reversals-only', action='store_true',
                        help='Store only the reversals, without the arrays')
    parser.add_argument('--screenshots', action='store_true',
                        help='Also save each array as a PNG in the ticker\'s archive folder (keeps the browser open)')
    parser.add_argument('--ticker', type=str, help='Comma-separated list of tickers (e.g., TQQQ,UCO)')
    parser.add_argument('--config', default=str(DEFAULT_CONFIG),
                        help='Path to the config file (default: config.json next to this script)')
    parser.add_argument('--log-level', default='info', choices=['debug', 'info', 'warning', 'error'],
                        help='Lowest level of log messages to show (default: info; debug also shows progress)')

    args = parser.parse_args()
    setup_logging(args.log_level)
    args.reversals = args.reversals or args.reversals_only

    if not (args.daily or args.weekly or args.monthly or args.quarterly or args.yearly):
        args.daily = True

    try:
        return extract(args)
    except KeyboardInterrupt:
        log.warning("Interrupted by the user")
        return 130
    except ExtractionError as e:
        log.error(str(e))
        return 1
    except Exception as e:
        log.error(f"Unexpected error: {describe_error(e)}")
        log.debug("Details of the error above:", exc_info=True)
        return 1

if __name__ == '__main__':
    sys.exit(main())
