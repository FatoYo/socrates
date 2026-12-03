"""
Save an array from the database as a PNG, the way the arrays extractor's --screenshots does: the
shared builder (socrates-common/arrayrender) draws the popup, headless Chromium screenshots it,
and the screenshot is cropped. The page carries the popup's styles itself, so no Socrates login.
"""

import os
import tempfile
import threading
import time
from pathlib import Path

import data  # noqa: F401  (puts socrates-common on the path)
import arrayrender

# Disable Selenium Manager's anonymous usage stats (sent to plausible.io)
os.environ.setdefault("SE_AVOID_STATS", "true")

WINDOW = (arrayrender.CANVAS[0], 1000)   # taller than the picture's bottom edge (119 + 566 px)
_lock = threading.Lock()                  # one browser at a time


class ImageError(Exception):
    """The picture could not be made; the message is shown to the user"""


def _driver():
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except ImportError:
        raise ImageError("Saving pictures needs Selenium (pip install selenium) and Chrome.") from None
    options = Options()
    for flag in ('--headless=new', '--disable-gpu', f'--window-size={WINDOW[0]},{WINDOW[1]}', '--hide-scrollbars',
                 '--disable-extensions', '--no-first-run', '--disable-background-networking'):
        options.add_argument(flag)
    # The Socrates Docker image sets these (see the arrays extractor)
    if os.environ.get("CHROME_BIN"):
        options.binary_location = os.environ["CHROME_BIN"]
    if os.environ.get("CHROME_NO_SANDBOX") == "1":
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
    service = Service(executable_path=os.environ["CHROMEDRIVER_PATH"]) if os.environ.get("CHROMEDRIVER_PATH") else Service()
    try:
        return webdriver.Chrome(options=options, service=service)
    except Exception as e:
        lines = (getattr(e, 'msg', None) or str(e)).strip().splitlines()
        raise ImageError(f"Chrome could not be started ({lines[0] if lines else 'unknown error'}).") from None


def save_png(array, ticker, path):
    """Draw `array` (data.array) as the picture and write it to `path`, replacing a file there."""
    year = array["date"][:4]   # the array's own year, as the extractor writes it
    title = f"{ticker} {arrayrender.FRAME_NAMES[array['frame']]} Timing Arrays"
    html = arrayrender.page_html(array["frame"], array["columns"], title, year,
                                 (arrayrender.ASSETS / "Figtree.ttf").as_uri(), cropped=False)
    path = Path(path)
    with _lock, tempfile.TemporaryDirectory(prefix="socrates-array-") as tmp:
        page = Path(tmp) / "array.html"
        page.write_text(html, encoding="utf-8")
        shot = Path(tmp) / "array.png"
        driver = _driver()
        try:
            driver.get(page.as_uri())
            driver.execute_script("return document.fonts.ready.then(() => true)")
            time.sleep(0.2)
            if not driver.save_screenshot(str(shot)):
                raise ImageError("The browser did not take the screenshot.")
            ratio = driver.execute_script("return window.devicePixelRatio") or 1
        finally:
            try:
                driver.quit()
            except Exception:
                pass
        arrayrender.crop_screenshot(shot, ratio)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_target = path.with_name(path.name + ".tmp")
            os.replace(shot, tmp_target) if shot.stat().st_dev == path.parent.stat().st_dev else \
                tmp_target.write_bytes(shot.read_bytes())
            os.replace(tmp_target, path)
        except OSError as e:
            raise ImageError(f"The picture could not be written to {path}: {e.strerror or e}.") from None
    return path
