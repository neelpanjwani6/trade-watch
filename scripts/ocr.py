"""Reading scanned (paper) House trade reports.

Some members file on paper: a grid where each row is one trade, buy/sell/
exchange is an X in one of three columns, and the amount is an X in one of
about ten bracket columns. This module:
1. turns each page into an image,
2. finds the table's grid lines,
3. reads the words (names, dates) with Tesseract OCR,
4. decides which boxes are ticked by measuring the ink inside each one.
Companies are written by name, not ticker; tickers.py turns names into tickers.
"""
import os
import re
import subprocess
import tempfile

# One thread per OCR worker. Pages already run in parallel; letting Tesseract and
# OpenCV start their own threads on top makes them fight over the CPU and crawl.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import pytesseract  # noqa: E402

cv2.setNumThreads(1)

DPI = 200
# Search, not match: a grid line next to the text is often read as a stray "1".
DATE = re.compile(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\D*$")
BRACKETS = ["$1,001 - $15,000", "$15,001 - $50,000", "$50,001 - $100,000",
            "$100,001 - $250,000", "$250,001 - $500,000", "$500,001 - $1,000,000",
            "$1,000,001 - $5,000,000", "$5,000,001 - $25,000,000",
            "$25,000,001 - $50,000,000", "Over $50,000,000", "Spouse/DC Over $1,000,000"]
OWNERS = {"SP": "Spouse", "JT": "Joint", "DC": "Child"}


def pages(pdf_bytes):
    """Render every page of a PDF to a grayscale image."""
    with tempfile.TemporaryDirectory() as folder:
        with open(f"{folder}/f.pdf", "wb") as f:
            f.write(pdf_bytes)
        subprocess.run(["pdftoppm", "-r", str(DPI), "-gray", "-png", f"{folder}/f.pdf", f"{folder}/p"],
                       check=True, capture_output=True)
        import glob
        for path in sorted(glob.glob(f"{folder}/p-*.png")):
            yield cv2.imread(path, cv2.IMREAD_GRAYSCALE)


def grid_lines(binary, axis, long=True):
    """x positions of vertical lines (axis=0) or y positions of horizontal lines (axis=1)."""
    h, w = binary.shape
    if axis == 0:
        # long=True skips the edges of printed tick boxes, which are short and broken
        # between rows; long=False keeps column lines that a poor scan has broken up.
        size = max(110, h // 9) if long else max(20, h // 30)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, size))
    else:
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 30), 1))
    lines = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
    profile = lines.sum(axis=axis) / 255
    length = h if axis == 0 else w
    hits = np.where(profile > length * (0.08 if long or axis == 1 else 0.05))[0]
    merged = []
    for p in hits:   # neighbouring pixels belong to one line
        if merged and p - merged[-1][-1] <= 4:
            merged[-1].append(p)
        else:
            merged.append([p])
    return [int(np.mean(m)) for m in merged]


def to_iso(match):
    m, d, y = (int(g) for g in match.groups())
    y = y + 2000 if y < 100 else y
    if not (1 <= m <= 12 and 1 <= d <= 31 and 2000 <= y <= 2100):
        return None
    return f"{y:04d}-{m:02d}-{d:02d}"


def ink(binary, x0, x1, y0, y1):
    """Share of dark pixels inside a cell, ignoring a margin for the grid lines."""
    pad = 4
    cell = binary[y0 + pad:y1 - pad, x0 + pad:x1 - pad]
    return float(cell.mean() / 255) if cell.size else 0.0


def ocr_cell(gray, x0, x1, y0, y1, digits=False, scale=2.5, clean=False):
    """Read one grid cell as a single line of text."""
    pad = 5
    cell = gray[y0 + pad:y1 - pad, x0 + pad:x1 - pad]
    if cell.size == 0:
        return ""
    cell = cv2.resize(cell, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    if clean:
        cell = cv2.threshold(cell, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    cell = cv2.copyMakeBorder(cell, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    config = "--psm 7" + (" -c tessedit_char_whitelist=0123456789/" if digits else "")
    return pytesseract.image_to_string(cell, config=config).strip()


def read_date(gray, x0, x1, y0, y1):
    """Read a date three ways; keep it only if at least two readings agree."""
    votes = []
    for scale, clean in ((2.5, True), (2.5, False), (3.5, True)):
        m = DATE.search(ocr_cell(gray, x0, x1, y0, y1, digits=True, scale=scale, clean=clean))
        votes.append(to_iso(m) if m else None)
        if len(votes) == 2 and votes[0] and votes[0] == votes[1]:
            break   # first two agree: no need for a third reading
    best = max(set(votes), key=votes.count)
    return best if best and votes.count(best) >= 2 else None


def table_part(gray):
    """Crop to the trade table: from its 'FULL ASSET NAME' header down."""
    small = cv2.resize(gray, None, fx=0.5, fy=0.5)
    words = pytesseract.image_to_data(small, config="--psm 11", output_type=pytesseract.Output.DICT)
    tops = [words["top"][i] * 2 for i, t in enumerate(words["text"]) if t.strip().upper() == "ASSET"]
    top = max(0, min(tops) - 90) if tops else 0
    return gray[top:]


# What each box in the "type" group means, by how many boxes the form has.
TYPE_LAYOUTS = {3: ["buy", "sell", "exchange"],               # purchase, sale, exchange
                4: ["buy", "sell", "sell", "exchange"],       # ... plus partial sale
                5: ["buy", "sell", "exchange", None, None]}   # ... plus cap gains, partial


def ticked(values):
    """The one clearly ticked box in a group, or None. Works whether empty boxes are
    blank cells or printed squares: the ticked one must have clearly more ink."""
    order = sorted(values, reverse=True)
    best = values.index(order[0])
    return best if order[0] - order[1] >= 0.015 else None


def read_page(gray):
    gray = table_part(gray)
    binary = cv2.adaptiveThreshold(255 - gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 25, -10)
    ys = grid_lines(binary, 1)
    # Try strict column lines first, then loose ones; keep the first that makes a sensible table.
    for long in (True, False):
        found = read_table(gray, binary, grid_lines(binary, 0, long), ys)
        if found is not None:
            return found
    return None, []


def read_table(gray, binary, xs, ys):
    """Trades from one guess at the grid, or None if the grid doesn't look like the form."""
    if len(xs) < 12 or len(ys) < 3:
        return None
    cols = list(zip(xs, xs[1:]))
    rows = [(a, b) for a, b in zip(ys, ys[1:]) if 18 <= b - a <= 140]
    asset = max(range(len(cols)), key=lambda i: cols[i][1] - cols[i][0])

    def inks(col_ids, y0, y1):
        return [ink(binary, cols[c][0], cols[c][1], y0, y1) for c in col_ids]

    # Find the two date columns by reading cells to the right of the asset name.
    date_cols = None
    for y0, y1 in rows[:12]:
        found = [c for c in range(asset + 2, min(asset + 9, len(cols)))
                 if read_date(gray, *cols[c], y0, y1)]
        if len(found) >= 2 and found[1] == found[0] + 1:
            date_cols = found[:2]
            break
    if not date_cols:
        return None
    traded_col, notified_col = date_cols
    layout = TYPE_LAYOUTS.get(traded_col - asset - 1)
    if not layout:
        return None
    types = [asset + 1 + i for i, kind in enumerate(layout) if kind]
    kinds = [kind for kind in layout if kind]
    amounts = list(range(notified_col + 1, len(cols)))[:len(BRACKETS)]
    # The form has 10 or 11 amount boxes, and no box is a thin sliver.
    if len(amounts) < 10 or min(cols[c][1] - cols[c][0] for c in types + amounts[:10]) < 25:
        return None

    trades = []
    for y0, y1 in rows:
        kind, bracket = ticked(inks(types, y0, y1)), ticked(inks(amounts, y0, y1))
        if kind is None or bracket is None:
            continue   # no single clear mark: skip rather than guess
        traded = read_date(gray, *cols[traded_col], y0, y1)
        name = re.sub(r"\s+", " ", ocr_cell(gray, *cols[asset], y0, y1)).strip(" |_-")
        if not traded or len(name) < 3:
            continue
        owner = ""   # left blank when the owner box can't be read
        if asset > 0 and max(inks([asset - 1], y0, y1)) > 0.02:
            text = re.sub(r"[^A-Z]", "", ocr_cell(gray, *cols[asset - 1], y0, y1).upper())
            owner = next((v for k, v in OWNERS.items() if k in text), "")
        trades.append({"company": name, "type": kinds[kind], "owner": owner,
                       "amount": BRACKETS[bracket], "traded": traded})
    return (len(layout), len(amounts)), trades


def upright(gray):
    """Scanned pages are sometimes sideways or upside down; ask Tesseract which way is up."""
    try:
        angle = int(re.search(r"Rotate: (\d+)", pytesseract.image_to_osd(gray)).group(1))
    except Exception:
        return gray
    turns = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    return cv2.rotate(gray, turns[angle]) if angle in turns else gray


def read_one(gray):
    return read_page(upright(gray))


def parse_scanned(pdf_bytes):
    """All trades in a scanned PDF; pages are read in parallel.

    A filer uses the same form on every page. If a page seems to have a different
    number of columns from most pages, a faint grid line was missed and its X marks
    would land in the wrong columns, so that page is dropped instead of guessed.
    """
    from collections import Counter
    from multiprocessing import Pool
    images = list(pages(pdf_bytes))
    with Pool() as pool:
        results = [r for r in pool.map(read_one, images) if r[0] is not None]
    if not results:
        return []
    usual = Counter(shape for shape, rows in results if rows).most_common(1)
    usual = usual[0][0] if usual else None
    return [t for shape, rows in results if shape == usual for t in rows]
