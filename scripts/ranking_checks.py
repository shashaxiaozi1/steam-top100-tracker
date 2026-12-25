"""Validation shared by the live updater and offline checks. Rows stay in Steam order."""
import csv
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from urllib.parse import urlsplit

WEEK = timedelta(days=7)
REGIONS = {"CN": "China", "JP": "Japan", "US": "United States", "GLOBAL": "Global"}
FIELDS = ["week_start", "country", "rank", "title", "appid", "url", "price_info",
          "rank_change", "extra"]
LABELS = {"NEW": "NEW", "RETURNING": "RETURNING", "新登場": "NEW", "カムバック": "RETURNING"}


def movement(value):
    """Positive = moved up. Never interpret a new/returning label as zero."""
    s = "".join(value.split()).upper()
    if s in LABELS:
        return LABELS[s]
    if s == "0":
        return 0
    if re.fullmatch(r"[▲▼][1-9][0-9]?", s):
        return int(s[1:]) * (1 if s[0] == "▲" else -1)
    raise ValueError(f"Unexpected Steam change: {value!r}")


def identity(rows):
    # Language, name, store URL and price can change without a ranking revision.
    return [(r["appid"], movement(r["rank_change"]), int(r["extra"])) for r in rows]


def checked(key, rows):
    week, region = key
    if region not in REGIONS or week.weekday() != 1:
        raise ValueError(f"Unexpected date or market: {key}")
    if len(rows) != 100 or {r["rank"] for r in rows} != {str(i) for i in range(1, 101)}:
        raise ValueError(f"{key}: expected exactly one row for each rank 1..100")
    seen = set()
    for r in rows:
        app = r["appid"]
        if (r["week_start"], r["country"]) != (week.isoformat(), region):
            raise ValueError(f"Mixed chart: {key}")
        if not app or not re.fullmatch(r"0|[1-9]\d*", app) or app in seen:
            raise ValueError(f"{key}: invalid or repeated AppID {app!r}")
        if app != "0":
            seen.add(app)
        url = urlsplit(r["url"])
        if url.hostname != "store.steampowered.com" or not re.match(rf"^/app/{app}(/|$)", url.path):
            raise ValueError(f"{key}: AppID/URL mismatch at {r['rank']}")
        if not r["title"].strip() or not r["extra"].isdigit() or int(r["extra"]) < 1:
            raise ValueError(f"{key}: invalid title or streak for {app}")
        movement(r["rank_change"])
    if not seen:
        raise ValueError(f"{key}: no identifiable products")
    return sorted(rows, key=lambda r: int(r["rank"]))


def check_coverage(charts):
    if not charts:
        raise ValueError("Empty ranking archive")
    dates = sorted({w for w, _ in charts})
    if any(b - a != WEEK for a, b in zip(dates, dates[1:])):
        raise ValueError("Missing chart week")
    for w in dates:
        for region in REGIONS:
            if (w, region) not in charts:
                raise ValueError(f"{w}: missing {region}")


def read_charts(path):
    groups = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as f:
        src = csv.DictReader(f)
        if src.fieldnames != FIELDS:
            raise ValueError(f"Unexpected columns in {path}: {src.fieldnames}")
        for r in src:
            if None in r or None in r.values():
                raise ValueError(f"Malformed CSV line {src.line_num}")
            groups[date.fromisoformat(r["week_start"]), r["country"]].append(r)
    check_coverage(groups)
    return {k: checked(k, rows) for k, rows in groups.items()}


def compare(previous, current):
    """Yield the previous rank, computed change and any error for each current row."""
    by_app = {r["appid"]: r for r in previous if r["appid"] != "0"}
    for row in current:
        app = row["appid"]
        before = by_app.get(app)
        rank = delta = error = None
        if previous and app != "0":
            raw = movement(row["rank_change"])
            if before:
                rank = int(before["rank"])
                delta = rank - int(row["rank"])
                if raw != delta:
                    error = "delta" if isinstance(raw, int) else "entry_label"
                elif int(row["extra"]) != int(before["extra"]) + 1:
                    error = "streak"
            elif isinstance(raw, int):
                error = "missing_previous"
            elif int(row["extra"]) != 1:
                error = "entry_streak"
        yield row, rank, delta, error


def inspect_history(charts):
    """A conflict implicates both endpoints until both are checked against Steam."""
    check_coverage(charts)
    conflicts = {}
    comparable = 0
    for (week, region), current in sorted(charts.items()):
        previous = charts.get((week - WEEK, region))
        if not previous:
            continue
        problems = Counter()
        if [r["appid"] for r in previous] == [r["appid"] for r in current]:
            problems["repeated_chart"] += 1
        for row, _, delta, error in compare(previous, current):
            if delta is not None and isinstance(movement(row["rank_change"]), int):
                comparable += 1
            if error:
                problems[error] += 1
        if problems:
            conflicts[week, region] = dict(problems)
    print(f"Checks: {len(charts)} charts, {comparable} comparable rows, "
          f"{len(conflicts)} conflicting chart pairs")
    return conflicts


def changes(charts):
    """Optional analysis view. The original nine-column file stays unchanged."""
    yield ["week_start", "country", "rank", "appid", "rank_change", "previous_rank",
           "rank_change_calc", "status"]
    for (week, region), rows in sorted(charts.items()):
        previous = charts.get((week - WEEK, region), [])
        for row, rank, delta, error in compare(previous, rows):
            if error:
                raise ValueError(f"{week} {region} {row['appid']}: {error}")
            if row["appid"] == "0":
                status = "unknown_app"
            elif not previous:
                status = "no_previous_chart"
            elif delta is None:
                status = "entry"
            else:
                status = "continuing"
            yield [week, region, row["rank"], row["appid"], row["rank_change"], rank, delta, status]
