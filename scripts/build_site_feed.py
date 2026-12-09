"""Publish a compact, validated Steam chart feed for the dashboard."""
from collections import defaultdict
import csv
from datetime import date, timedelta
import json
from pathlib import Path
import re

MARKETS = ("GLOBAL", "JP", "US", "CN")
RANKS = set(range(1, 101))
CURRENCY = re.compile(r"[¥$£€₩₽₹]|[0-9][.,][0-9]{2}")
FREE = re.compile(r"free to play|play for free|^free$|無料|免费|demo", re.I)
SOURCE = Path("steam_top100_all.csv")
OUTPUT = Path("data/processed/site_rankings.json")


def export(source=SOURCE, output=OUTPUT):
    charts = defaultdict(dict)
    with source.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            week = date.fromisoformat(row["week_start"])
            market = row["country"]
            rank = int(row["rank"])
            chart = charts[week, market]
            if week.weekday() != 1 or market not in MARKETS or rank not in RANKS or rank in chart:
                raise ValueError(f"Invalid or duplicate chart rank: {week} {market} #{rank}")
            app_id = int(row["appid"] or 0)
            price = row["price_info"].strip()
            paid = bool(CURRENCY.search(price) and not FREE.search(price))
            chart[rank] = app_id if paid else -app_id

    weeks = sorted({week for week, _ in charts})
    if not weeks or any(b - a != timedelta(days=7) for a, b in zip(weeks, weeks[1:])):
        raise ValueError("The weekly chart feed has a date gap")
    entries = []
    for week in weeks:
        row = [week.isoformat()]
        for market in MARKETS:
            chart = charts[week, market]
            if chart.keys() != RANKS:
                raise ValueError(f"Incomplete Top 100 chart: {week} {market}")
            row.append([chart[rank] for rank in range(1, 101)])
        entries.append(row)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"version": 1, "markets": MARKETS, "weeks": entries},
                                 separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"Site feed: {len(weeks)} weeks across {len(MARKETS)} markets, through {weeks[-1]}")


if __name__ == "__main__":
    export()
