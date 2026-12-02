"""
Build a Socrates timing-array popup from array data, shared by the arrays extractor and the web app.

The extractor draws this markup on the logged-in Socrates page and screenshots it (--screenshots).
The app shows the same markup on the Arrays page and screenshots it for "Save array", on a page of
its own that carries the popup's styles (assets/array.css, taken from the site) and a free font in
place of the site's. Both use this one builder, so the two pictures are drawn the same way.
"""

from pathlib import Path

FRAME_NAMES = {'D': 'Daily', 'W': 'Weekly', 'M': 'Monthly', 'Q': 'Quarterly', 'Y': 'Yearly'}

# The nine array indicators, in the row order the data returns them (0..8)
INDICATORS = ['aggregate', 'l_wave', 'empirical', 'long_term', 'trading_cycle',
              'direction_change', 'panic_cycle', 'internal_volatility', 'overnight_volatility']

# Per indicator: the site's CSS class, the label shown, the help id, and whether the label carries
# the (cosmetic) tooltipstered class.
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

# The picture: the popup is drawn at POPUP_AT in a page CANVAS wide, and the picture is the
# PICTURE-sized area starting at CROP_AT (in CSS pixels).
CANVAS = (1320, 800)
POPUP_AT = (100, 100)
CROP_AT = (119, 119)
PICTURE = (960, 566)

# How the popup is styled on top of the site's stylesheet (the same in the extractor and the app)
POPUP_STYLE = ('position:absolute;top:{top}px;left:{left}px;width:100%;max-width:1000px;height:auto;'
               'z-index:999999;display:block;visibility:visible;overflow:visible;opacity:1')
BLOCK_STYLE = ('background-color:rgb(43,51,66);border:2px solid #666;border-radius:5px;padding:20px;'
               'width:auto;height:auto;overflow:visible')
TITLE_STYLE = 'display:flex;justify-content:space-between;align-items:center'
YEAR_STYLE = 'color:#fff;font-size:11px;font-family:ProximaNova-Regular'
DATE_STYLE = 'color:#fff;font-size:11px;text-align:center;font-family:ProximaNova-Regular'
LABEL_STYLE = 'color:#fff;font-size:12px;font-family:ProximaNova-Regular'
TABLE_STYLE = 'color:#fff;font-size:12px'
BODY_CLASS = 'premium-mt-page'   # the site's page class the popup's styles hang on

ASSETS = Path(__file__).resolve().parent / 'assets'


def _escape(text):
    return str(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def build_popup_html(timeframe, columns, title=None, year=None, top=POPUP_AT[1], left=POPUP_AT[0]):
    """The styled array popup for one array. `columns` is a list of 12 dicts:
    {'label': str, 'cells': {indicator: {'value', 'above', 'color'}}}. `title` is the text of the
    title bar (default "<Timeframe> Timing Arrays"), `year` the year shown at its right end."""
    title = title or f"{FRAME_NAMES[timeframe]} Timing Arrays"
    year_html = f'<span style="{YEAR_STYLE}">{_escape(year)}</span>' if year else ''
    title_style = f' style="{TITLE_STYLE}"' if year else ''
    out = [f'<div id="move-popup-01" style="{POPUP_STYLE.format(top=top, left=left)}">'
           f'<div class="bl-chart bl-chart-01"><div class="block block-3c" style="{BLOCK_STYLE}">',
           '<div class="title-bl"></div>', f'<div class="title-bl"{title_style}>{_escape(title)}{year_html}</div>',
           f'<table class="table table-rev table-dataArray" style="{TABLE_STYLE}"><tbody>']
    for row, (indicator, label, css, help_id, tip) in enumerate(ARRAY_ROWS):
        position = ' first-child' if row == 0 else ' last-child' if row == len(ARRAY_ROWS) - 1 else ''
        tip_class = ' class="tooltipstered"' if tip else ''
        out.append(f'<tr><td class="td datalabel{position}" style="{LABEL_STYLE}"><div class="arrayLabel">'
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
    out += [f'<td class="td dateRow"><div class="dateRowLabel" style="{DATE_STYLE}">{_escape(c["label"])}</div></td>'
            for c in columns]
    out.append('</tr></tbody></table></div></div></div>')
    return '\n'.join(out)


def page_html(timeframe, columns, title, year, font_url, cropped):
    """A standalone page that shows one array popup with the site's styles (assets/array.css) and
    the free font at `font_url` in place of the site's font. With `cropped`, the page is exactly the
    picture (PICTURE in size, starting at CROP_AT), as shown on the Arrays page; without it, the
    popup sits at POPUP_AT on a CANVAS-sized page, to be screenshotted and cropped like the
    extractor does."""
    css = (ASSETS / 'array.css').read_text(encoding='utf-8')
    fonts = '\n'.join(f'@font-face {{ font-family: {name}; src: url("{font_url}"); font-weight: 100 900; }}'
                      for name in ('ProximaNova-Regular', 'ProximaNova-Light', 'ProximaNova-Semibold'))
    shift_x, shift_y = (CROP_AT if cropped else (0, 0))
    width, height = PICTURE if cropped else CANVAS
    popup = build_popup_html(timeframe, columns, title, year,
                             top=POPUP_AT[1] - shift_y, left=POPUP_AT[0] - shift_x)
    # The popup's width is a share of the page it was drawn on, so it gets a CANVAS-wide holder
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{fonts}\n{css}\n'
            f'html, body {{ margin: 0; width: {width}px; height: {height}px; overflow: hidden; background: rgb(39, 45, 56); }}\n'
            f'#canvas {{ position: absolute; top: 0; left: 0; width: {CANVAS[0]}px; height: {CANVAS[1]}px; }}\n'
            f'</style></head><body class="{BODY_CLASS}"><div id="canvas">{popup}</div></body></html>')


def crop_screenshot(path, pixel_ratio):
    """Crop a page screenshot to the picture, at PICTURE size whatever the screen's pixel ratio"""
    from PIL import Image
    img = Image.open(path)
    left, top = int(CROP_AT[0] * pixel_ratio), int(CROP_AT[1] * pixel_ratio)
    width, height = int(PICTURE[0] * pixel_ratio), int(PICTURE[1] * pixel_ratio)
    cropped = img.crop((left, top, left + width, top + height))
    if pixel_ratio != 1.0:
        cropped = cropped.resize(PICTURE, Image.LANCZOS)
    cropped.save(path)


def file_label(ticker):
    """The ticker as used in archive folder and file names: characters that a file system or a
    network share may refuse (\\ / : * ? " < > |) become "-"."""
    return ''.join('-' if ch in '\\/:*?"<>|' else ch for ch in ticker).strip()


def array_filename(day, frame, ticker):
    """'20261202 D TQQQ.png' for an array dated `day` (a date)."""
    return f"{day:%Y%m%d} {frame} {file_label(ticker)}.png"
