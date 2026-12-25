"""Refresh Steam's weekly top sellers, retaining first captures and ranking revisions."""
import argparse
import csv
import json
import os
import re
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from ranking_checks import (FIELDS, REGIONS, WEEK, changes, checked, identity,
                            inspect_history, read_charts)

DATA_FILE = Path("steam_top100_all.csv")
RAW_DIR = Path("data/raw/weekly")
MAX_RETRIES = 2


def latest_completed_week_start(now=None):
    pacific = ZoneInfo("America/Los_Angeles")
    now = datetime.now(pacific) if now is None else now.astimezone(pacific)
    # The next chart is published Tuesday at 01:00 PT. A delayed or redirected
    # page is also rejected by the page checks, before any files are written.
    day = (now - timedelta(hours=1)).date()
    return day - timedelta(days=(day.weekday() - 1) % 7) - WEEK


def chart_url(week, region):
    code = "global" if region == "GLOBAL" else region
    return f"https://store.steampowered.com/charts/topsellers/{code}/{week.year}-{week.month}-{week.day}?l=english"


def page_matches(url, text, week, region):
    """Check the visible chart caption, not just the address we requested."""
    actual = urlsplit(url)
    route = re.fullmatch(r"/charts/topsellers/([^/]+)/(\d{4})-(\d{1,2})-(\d{1,2})/?", actual.path)
    if (actual.hostname != "store.steampowered.com" or not route
            or route[1].upper() != region
            or tuple(map(int, route.groups()[1:])) != (week.year, week.month, week.day)):
        return False
    header = " ".join(text.split())
    match = re.search(r"weekly top sellers\s+" + re.escape(REGIONS[region]) +
                      r"\s+top 100 products by revenue", header, re.I)
    if not match:
        return False
    caption = header[match.end():match.end()+200]
    def day_pattern(d):
        month = d.strftime("%b") + r"[a-z]*\.?"
        return rf"\b(?:{month}\s+0?{d.day}|0?{d.day}\s+{month}),?\s+{d.year}\b"
    return bool(re.search(day_pattern(week) + r".{0,32}?" + day_pattern(week + WEEK),
                          caption, re.I))


def full_chart_ready(driver):
    # The first 20 rows and button can appear before Steam attaches its event
    # handlers. A click alone is not success. Retry while the control is visible.
    count = driver.execute_script("""
        const count = document.querySelectorAll("tbody tr").length;
        if (count > 0 && count < 100) {
            const button = [...document.querySelectorAll("button")].find(
                b => /see all 100/i.test(b.innerText) && !b.disabled && b.offsetWidth);
            if (button) {
                button.scrollIntoView({block: "center"});
                button.click();
            }
        }
        return count;
    """)
    if count > 100:
        raise RuntimeError(f"Ambiguous page with {count} rows")
    return count == 100


def fetch_top100(week, region):
    # Import lazily so the full offline validation needs only the standard library.
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.support.ui import WebDriverWait

    options = Options()
    for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                 "--disable-gpu", "--window-size=1920,1080", "--lang=en-US"):
        options.add_argument(flag)
    with webdriver.Chrome(options=options) as driver:
        driver.set_page_load_timeout(60)
        driver.get(chart_url(week, region))
        WebDriverWait(driver, 25, poll_frequency=0.8).until(
            full_chart_ready, "Steam did not expand the full chart")
        # Take the header, links and cells in one read to avoid mixing renders.
        page = driver.execute_script("""
            return {url: location.href, text: document.body.innerText.slice(0, 5000),
                rows: [...document.querySelectorAll("tbody tr")].map(tr => ({
                    cells: [...tr.querySelectorAll("td")].map(td => td.innerText.trim()),
                    link: tr.querySelector("a[href*='/app/']")?.href || ""
                }))};
        """)
    if not page_matches(page["url"], page["text"], week, region):
        start = page["text"].lower().rfind("weekly top sellers")
        raise RuntimeError(f"Wrong chart or unexpected header: {page['url']} "
                           f"{page['text'][max(0, start):max(0, start)+220]!r}")
    rows = []
    for item in page["rows"]:
        cells = item["cells"]
        if len(cells) not in (5, 6):
            raise RuntimeError(f"Unexpected number of cells: {len(cells)}")
        rank, title, price, change, streak = cells[-5:]
        link = item["link"]
        match = re.search(r"/app/(\d+)(?:/|$)", link)
        if not match:
            raise RuntimeError(f"Missing Steam app link at #{rank}")
        rows.append(dict(zip(FIELDS, [week.isoformat(), region, rank, title, match[1],
                                      link, price, change, streak], strict=True)))
    return checked((week, region), rows)


def fetch_with_retry(week, region):
    for attempt in range(MAX_RETRIES + 1):
        try:
            return fetch_top100(week, region)
        except Exception as exc:
            print(f"{week} {region} attempt {attempt + 1}: {exc}", flush=True)
            if attempt == MAX_RETRIES:
                raise
            time.sleep(3 * (attempt + 1))


def implicated(conflicts):
    return {(w - offset, c) for w, c in conflicts for offset in (WEEK, timedelta(0))}


def refresh(existing, through, fetch, extra=()):
    """Stage complete charts, following conflicts beyond the normal three-week window."""
    earliest, latest = min(existing)[0], max(existing)[0]
    if latest > through:
        raise ValueError("Stored dates exceed the latest published week")
    pending = set(extra) | implicated(inspect_history(existing))
    # Include two published weeks before the first new week even after a gap.
    week = max(earliest, min(latest + WEEK, through) - 2 * WEEK)
    while week <= through:
        pending.update((week, c) for c in REGIONS)
        week += WEEK
    current = existing.copy()
    fetched = set()
    revisions = {}
    while pending:
        for key in sorted(pending):
            w, c = key
            if w < earliest or w > through or w.weekday() != 1 or c not in REGIONS:
                raise ValueError(f"Invalid refresh: {key}")
            observed = checked(key, fetch(w, c))
            fetched.add(key)
            old = existing.get(key)
            if old is None:
                current[key] = observed
                print(f"{w} {c}: new", flush=True)
            elif identity(old) != identity(observed):
                # Reuse the original product metadata by AppID only. Do not relabel
                # a current storefront price as the old price of another product.
                prior = {r["appid"]: r for r in old if r["appid"] != "0"}
                merged = []
                for row in observed:
                    new = row.copy()
                    if row["appid"] in prior:
                        for field in ("title", "url", "price_info"):
                            new[field] = prior[row["appid"]][field]
                    merged.append(new)
                current[key] = checked(key, merged)
                count = sum(a["appid"] != b["appid"] for a, b in zip(old, observed))
                revisions[key] = {
                    "captured_at_utc": datetime.now(timezone.utc).isoformat(),
                    "source": chart_url(w, c), "changed_positions": count,
                    "previous": old, "observed": observed,
                }
                print(f"{w} {c}: revised, {count} changed positions", flush=True)
            else:
                print(f"{w} {c}: unchanged", flush=True)
        conflicts = inspect_history(current)
        pending = implicated(conflicts) - fetched
        if conflicts and not pending:
            raise RuntimeError(f"Unresolved Steam chart discrepancies, refusing update: {conflicts}")
    print(f"Rechecked {len(fetched)} charts, {len(revisions)} revisions, "
          f"{sum(r['changed_positions'] for r in revisions.values())} changed positions")
    return current, revisions


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        csv.writer(stream, lineterminator="\n").writerows(rows)


def csv_rows(charts, keys):
    yield FIELDS
    for key in keys:
        for row in charts[key]:
            yield [row[field] for field in FIELDS]


def publish(existing, current, revisions, data_file=DATA_FILE, raw_dir=RAW_DIR):
    """Write only after validation. Original weekly CSV files are immutable."""
    additions = sorted({k[0] for k in current.keys() - existing.keys()})
    if not revisions and not additions:
        print("No ranking changes.")
        return
    raw_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=data_file.parent) as staging:
        stage = Path(staging)
        outputs = []
        for w in additions:
            path = raw_dir / f"steam_top100_{w}.csv"
            temp = stage / path.name
            write_csv(temp, csv_rows(current, [(w, c) for c in REGIONS]))
            outputs.append((temp, path))
        for (w, c), revision in revisions.items():
            stamp = datetime.fromisoformat(revision["captured_at_utc"]).strftime("%Y%m%dT%H%M%S%fZ")
            path = raw_dir / "revisions" / f"{w}_{c}_{stamp}.json"
            temp = stage / path.name
            temp.write_text(json.dumps(revision, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            outputs.append((temp, path))
        for temp, path in outputs:
            if path.exists() and temp.read_bytes() != path.read_bytes():
                raise FileExistsError(f"Refusing to overwrite snapshot {path}")
        master = stage / data_file.name
        write_csv(master, csv_rows(current, sorted(current)))
        for temp, path in outputs:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(temp, path)
        os.replace(master, data_file)
    print(f"Updated {data_file}: {100 * len(current)} rows")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-only", action="store_true", help="validate the master offline")
    mode.add_argument("--refresh", action="append", default=[], metavar="YYYY-MM-DD:REGION",
                      help="also recheck a selected older chart (repeatable)")
    parser.add_argument("--changes-out", type=Path, help="write a new derived movements CSV")
    args = parser.parse_args()
    if args.changes_out and args.changes_out.exists():
        parser.error("Use a new path for --changes-out")
    existing = read_charts(DATA_FILE)
    if args.check_only:
        current = existing
        conflicts = inspect_history(current)
        if conflicts:
            raise SystemExit(f"Inconsistent charts: {conflicts}")
    else:
        extra = [(date.fromisoformat(day), market.upper())
                 for day, market in (item.split(":", 1) for item in args.refresh)]
        current, revisions = refresh(existing, latest_completed_week_start(), fetch_with_retry, extra)
        publish(existing, current, revisions)
    if args.changes_out:
        write_csv(args.changes_out, changes(current))


if __name__ == "__main__":
    main()
