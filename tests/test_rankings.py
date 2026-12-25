"""Network-free regression tests. Run with python -m unittest discover -s tests."""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from ranking_checks import (FIELDS, REGIONS, WEEK, changes, checked, compare,
                            inspect_history, movement, read_charts)
from update_steam_top100 import (chart_url, csv_rows, full_chart_ready, latest_completed_week_start,
                                 page_matches, publish, refresh, write_csv)

START = date(2026, 12, 1)


def make_chart(w, c, ids, prev):
    old = {int(r["appid"]): r for r in prev}
    result = []
    for i, app in enumerate(ids, start=1):
        if app in old:
            change = int(old[app]["rank"]) - i
            label = f"▲ {change}" if change > 0 else f"▼ {-change}" if change < 0 else "0"
            weeks = int(old[app]["extra"]) + 1
        else:
            label, weeks = "NEW", 1
        result.append(dict(zip(FIELDS, [str(w), c, str(i), f"Game {app}\nextra", str(app),
                           f"https://store.steampowered.com/app/{app}/", "$20\n$10", label, str(weeks)])))
    return result


def sample(n=5):
    charts = {}
    for c in REGIONS:
        previous = []
        for k in range(n):
            w = START + k * WEEK
            previous = make_chart(w, c, range(k + 1, k + 101), previous)
            charts[w, c] = previous
    return charts


class RankingTests(unittest.TestCase):
    def test_wait_for_expansion_after_inactive_button(self):
        class Page:
            counts = iter([0, 20, 20, 100, 101])
            def execute_script(self, script):
                return next(self.counts)
        page = Page()
        self.assertEqual([full_chart_ready(page) for _ in range(4)], [False, False, False, True])
        with self.assertRaises(RuntimeError):
            full_chart_ready(page)

    def test_caption_date_country_and_redirect(self):
        url = chart_url(START, "GLOBAL")
        text = ("WEEKLY TOP SELLERS\nGlobal\nTop 100 products by revenue published Tuesday 1AM, "
                "Pacific Time\nFor Tue, December 1, 2026 - Tue, December 8, 2026")
        self.assertTrue(page_matches(url, text, START, "GLOBAL"))
        self.assertTrue(page_matches(url, text.replace("December 1,", "1 December")
                                    .replace("December 8,", "8 December"), START, "GLOBAL"))
        self.assertFalse(page_matches(url, text.replace("Global", "United States"), START, "GLOBAL"))
        self.assertFalse(page_matches(url, text.replace("December 8", "December 15"), START, "GLOBAL"))
        self.assertFalse(page_matches(url.replace("global", "US"), text, START, "GLOBAL"))
        self.assertEqual(latest_completed_week_start(datetime(2026, 12, 8, 8, 59, tzinfo=timezone.utc)), START-WEEK)
        self.assertEqual(latest_completed_week_start(datetime(2026, 12, 8, 9, tzinfo=timezone.utc)), START)

    def test_changes_and_labels(self):
        self.assertEqual([movement(s) for s in ("0","▲ 13","▼ 9","新登場","カムバック")],
                         [0,13,-9,"NEW","RETURNING"])
        with self.assertRaises(ValueError):
            movement("–")
        before = make_chart(START, "US", [4,5,6], [])
        current = make_chart(START+WEEK, "US", [6,5,4,7], before)
        pairs = list(compare(before, current))
        self.assertEqual([p[2] for p in pairs], [2,0,-2,None])
        current[1]["extra"] = "9"
        current[2]["rank_change"] = "RETURNING"
        current[3]["rank_change"] = "▲ 3"
        self.assertEqual([p[-1] for p in compare(before,current)],
                         [None,"streak","entry_label","missing_previous"])

    def test_invalid_and_unknown_ids(self):
        key = (START, "JP")
        chart = sample()[key]
        for bad in (chart[:20], chart[:-1]+chart[:1],
                    [dict(chart[1], rank="1")]+chart[1:], [dict(chart[0],country="US")]+chart[1:]):
            with self.assertRaises(ValueError):
                checked(key,bad)
        for i in (0,1):
            chart[i].update(appid="0", url="https://store.steampowered.com/app/0/")
        checked(key, chart)
        self.assertTrue(all(r[1] is None and r[2] is None for r in list(compare(chart,chart))[:2]))

    def test_complete_coverage(self):
        data = sample()
        del data[START,"CN"]
        with self.assertRaises(ValueError):
            inspect_history(data)
        with self.assertRaises(ValueError):
            inspect_history({k:v for k,v in sample().items() if k[0] != START+WEEK})

    def test_rolling_window_even_when_current_and_no_price_churn(self):
        data = sample()
        seen = []
        def fetch(w,c):
            seen.append((w,c))
            return [dict(r,price_info="$5",title="renamed") for r in data[w,c]]
        new, revisions = refresh(data, START+4*WEEK, fetch)
        self.assertEqual(set(seen), {k for k in data if k[0]>=START+2*WEEK})
        self.assertEqual((new,revisions), (data,{}))

    def test_stale_prior_archive_and_backfill(self):
        source = sample(7)
        data = {k:v for k,v in source.items() if k[0] <= START+4*WEEK}
        bad = (START+WEEK, "CN")
        data[bad] = [dict(r,week_start=str(bad[0])) for r in data[START,"CN"]]
        self.assertIn("repeated_chart", inspect_history(data)[bad])
        fixed, log = refresh(data, START+6*WEEK, lambda w,c: source[w,c])
        self.assertEqual(fixed, source)
        self.assertEqual(list(log), [bad])
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp)/"weekly"
            raw.mkdir()
            path = Path(tmp)/"master.csv"
            first = raw/f"steam_top100_{bad[0]}.csv"
            first.write_bytes(b"original")
            publish(data, fixed, log, path, raw)
            self.assertEqual(read_charts(path), source)
            self.assertEqual(first.read_bytes(),b"original")
            image = json.loads(next((raw/"revisions").glob("*.json")).read_text())
            self.assertEqual(image["previous"], data[bad])
            self.assertEqual(image["observed"], source[bad])
            self.assertEqual(len(list(raw.glob("*.csv"))),3)
            again, revisions = refresh(fixed, START+6*WEEK, lambda w,c: source[w,c])
            publish(fixed, again, revisions, path, raw)
            self.assertFalse(revisions)
            self.assertEqual(len(list((raw/"revisions").glob("*.json"))),1)

    def test_reject_still_inconsistent_before_publish(self):
        data = sample()
        data[START+4*WEEK,"GLOBAL"][3]["rank_change"]="▼ 15"
        with self.assertRaisesRegex(RuntimeError, "refusing update"):
            refresh(data, START+4*WEEK, lambda w,c: data[w,c])

    def test_ranking_view_and_entry_status(self):
        data = sample(2)
        result = list(changes(data))
        self.assertEqual(len(result),801)
        self.assertEqual(result[1][-1], "no_previous_chart")
        self.assertEqual(result[-1][-2:], [None,"entry"])
        self.assertEqual(result[-2][-2:], [1,"continuing"])

    def test_boundary_revision_extends_lookback(self):
        base = sample(6)
        other = {}
        for j in range(6):
            w = START + j*WEEK
            for c in REGIONS:
                ids = list(range(j+1,j+101))
                if j in (1,2,3) and c=="JP":
                    ids[0], ids[1] = ids[1], ids[0]
                other[w,c] = make_chart(w,c,ids,other.get((w-WEEK,c),[]))
        self.assertFalse(inspect_history(other))
        new, revisions = refresh(base,START+5*WEEK,lambda w,c: other[w,c])
        self.assertEqual(new, other)
        self.assertIn((START+WEEK,"JP"), revisions)

    def test_snapshot_collision_refuses_publication(self):
        source = sample(2)
        base = {k:v for k,v in source.items() if k[0] == START}
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp)
            master = raw/"master.csv"
            write_csv(master,csv_rows(base,sorted(base)))
            snapshot = raw/f"steam_top100_{START+WEEK}.csv"
            snapshot.write_bytes(b"another capture")
            with self.assertRaises(FileExistsError):
                publish(base,source,{},master,raw)
            self.assertEqual(read_charts(master),base)
            self.assertEqual(snapshot.read_bytes(), b"another capture")


if __name__ == "__main__":
    unittest.main()
