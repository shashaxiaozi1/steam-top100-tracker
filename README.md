# Steam Top 100 tracker

Weekly Steam revenue rankings for China, Japan, the United States and Global. Dates are the Tuesday **start** of each published chart. The scheduled GitHub Action runs on Wednesdays at 00:00 UTC.

## Which file should I use?

- [Latest verified rankings](steam_top100_all.csv) keep the original nine-column schema. Use this table for retrospective analysis. `rank_change` is Steam's own text and `extra` is the consecutive-week count. AppID 0 is an unavailable product, never a cross-week identifier.
- [First captures](data/raw/weekly/) are immutable. For older imported dates without a weekly CSV, the previous chart is saved with the first revision. Use these records or the corresponding Git commit to reproduce what was available at an earlier date.
- [Revisions](data/raw/weekly/revisions/) are UTC-stamped JSON files. Each records the source URL, the previous chart, the newly observed 100 rows and the number of positions that changed. Only changes to ordered AppIDs, Steam movements or streaks create revisions. When updating the master, original titles, URLs and price text are kept for products matched by AppID. Newly observed products use the metadata seen at recheck time. Store prices are capture-time information and cannot establish historical discounts.
- [Website feed](data/processed/site_rankings.json) and [Power BI trend files](data/processed/trend/) are regenerated from the same master on each successful run. The feed uses the absolute AppID for identity and its sign for the storefront price classification. Use the master or feed to count every slot, including unavailable games. The trend view collapses indistinguishable placeholder titles within a week.

## Update and verify

The updater fetches all missing weeks, revisits the two prior weeks, and checks both sides of any detected historical conflict. Even without a new week, it rechecks the latest three published charts per region. It compares the entire ordered list, including entries that disappeared the following week. It validates the visible chart dates and market, complete ranks 1–100, AppIDs, weekly coverage, duplicate charts, movements, entry labels and streaks. If rechecking a chart reveals a conflict with an older neighbor, the check extends to that neighbor. A remaining conflict or incomplete fetch stops publication.

Run these commands from the repository root. Online refresh needs Chrome and the dependencies in `requirements.txt`. The tests and offline checks use only the Python 3.12 standard library.

```sh
python -m unittest discover -s tests -b
python scripts/update_steam_top100.py --check-only
python scripts/update_steam_top100.py --check-only --changes-out movements.csv
```

The optional export requires a new filename. It keeps the raw movement alongside `previous_rank` and `rank_change_calc` (previous rank minus current rank). Only adjacent weeks in the same market with the same nonzero AppID are comparable. Blank movement indicates entry, missing history or unavailable identity. Zero means unchanged.

```sh
python -m pip install -r requirements.txt
python scripts/update_steam_top100.py
python scripts/build_trend_blank.py
python scripts/build_site_feed.py
```

To include an older chart in a refresh, add a repeatable option such as `--refresh 2026-12-08:GLOBAL` to the updater. Ordinary updates require no date arguments.
