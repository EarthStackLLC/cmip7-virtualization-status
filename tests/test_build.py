"""uv run --with pytest pytest tests"""

import json
from collections import Counter
from datetime import UTC, date, datetime

import httpx

from status_site import build

P = build.DRS_PREFIX
A = f"{P}CMIP.CCCma.CanESM6-0-MR.historical.r1i1p1f1.glb.mon.tas.tavg-h2m-hxy-u.g1.v20260101"
B = f"{P}CMIP.CCCma.CanESM6-0-MR.historical.r2i1p1f1.glb.mon.tas.tavg-h2m-hxy-u.g1.v20260101"


def listing(objects):
    body = "".join(f"<Contents><Key>{k}</Key><LastModified>{t}</LastModified></Contents>" for k, t in objects)
    xml = f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{body}<IsTruncated>false</IsTruncated></ListBucketResult>'
    return httpx.Client(
        base_url=build.OSN,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=xml)),
    )


def test_a_store_counts_on_the_day_its_first_object_was_written():
    s = build.STORES
    client = listing(
        [
            (f"{s}{A}/manifests/1", "2026-11-04T23:59:00.000Z"),
            (f"{s}{A}/repo", "2026-11-20T01:00:00.000Z"),  # rewritten by a later commit
            (
                f"{s}{B}/manifests/1",
                "2026-11-05T01:00:00.000Z",
            ),  # no repo object: no store
            (f"{s}CMIP6.x/repo", "2026-11-05T01:00:00.000Z"),
        ]
    )
    assert build.stores_on_osn(client) == {A: "2026-11-04"}


def test_timeline_counts_published_and_virtualized_per_day_on_one_window():
    created = Counter({"2026-01-02": 2, "2026-03-01": 1, "1970-01-01": 1, "2999-01-01": 1, "": 3})
    t = build.timeline(created, {A: "2026-11-04", B: "2026-11-04"}, today=date(2026, 12, 8))
    # a day outside 2025-01-01..tomorrow counts on the first or last plausible day
    assert t["pub"] == {"d": ["2026-01-02", "2026-03-01"], "n": [3, 2]}
    assert t["virt"] == {"d": ["2026-11-04"], "n": [2]}


def test_crawl_counts_published_items_by_created_day():
    page = {
        "features": [
            {
                "id": A,
                "properties": {
                    "latest": True,
                    "retracted": False,
                    "created": "2026-01-02T10:00:00Z",
                },
            },
            {
                "id": B,
                "properties": {
                    "latest": False,
                    "retracted": True,
                    "created": "2026-01-03T10:00:00Z",
                },
            },
        ],
        "links": [],
    }
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=page)))
    created: Counter = Counter()
    counts = build.crawl_published("https://x", client, log=lambda *_: None, created=created)
    assert counts == Counter({("CanESM6-0-MR", "historical"): 1})
    # only the published item; the retracted one is not on the published line
    assert created == Counter({"2026-01-02": 1})


def test_render_embeds_the_series_and_no_private_names():
    page = build.render(
        {A: "2026-11-04"},
        Counter({("CanESM6-0-MR", "historical"): 2}),
        "east.esgf.io",
        datetime(2026, 12, 8, tzinfo=UTC),
        Counter({"2026-01-02": 2}),
    )
    series = json.loads(page.split('<script id="series" type="application/json">')[1].split("</script>")[0])
    assert series["pub"] == {"d": ["2026-01-02"], "n": [2]}
    assert series["virt"] == {"d": ["2026-11-04"], "n": [1]}
    # one combined chart, not one chart per source
    assert 'id="c-both"' in page and 'id="c-pub"' not in page and 'id="c-virt"' not in page
    assert "__" not in page.replace("__init__", "")
    for word in ("craig", "ubuntu", "s3://", "localhost"):
        assert word not in page


def served(body=None, status=200):
    return httpx.Client(
        base_url=build.OSN,
        transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)),
    )


def test_failures_fold_rare_classes_into_other_and_keep_ok_aside():
    body = {
        "generated": "2026-12-09T05:17:00Z",
        "classes": ["ok", "partial-chunks", "mixed-time-types", "other"],
        "d": ["2026-12-08", "2026-12-09"],
        "n": {
            "ok": [10, 20],
            "partial-chunks": [3, 0],
            "mixed-time-types": [1, 0],
            "other": [0, 2],
        },
    }
    f = build.failures(served(body), log=lambda *_: None, today=date(2026, 12, 9))
    assert f == {
        "d": ["2026-12-08", "2026-12-09"],
        "ok": [10, 20],
        "series": [["partial-chunks", [3, 0]], ["other", [1, 2]]],
        "as_of": "2026-12-09 05:17 UTC",
    }


def test_failures_missing_or_odd_summary_gives_an_empty_chart():
    empty = {"d": [], "ok": [], "series": [], "as_of": ""}
    quiet = {"log": lambda *_: None}
    assert build.failures(served(status=404), **quiet) == empty
    bad = [
        {"d": ["2026-12-08"], "n": {"ok": [1, 2]}},  # length mismatch
        {"d": ["/home/x"], "n": {"ok": [1]}},  # not a day
        {"d": ["2026-12-08"], "n": {"<script>": [1]}},  # not a class name
        {"d": ["2026-12-08"], "n": {"ok": ["1"]}},  # not a count
        {"d": ["2026-12-09", "2026-12-08"], "n": {"ok": [1, 1]}},  # not in order
        {"d": ["0001-01-01", "2026-12-08"], "n": {"ok": [1, 1]}},  # before the window
        {"d": ["2026-12-08", "9999-12-31"], "n": {"ok": [1, 1]}},  # after tomorrow
        {"d": ["2026-02-30"], "n": {"ok": [1]}},  # not a date
        ["not", "a", "dict"],
    ]
    for body in bad:
        assert build.failures(served(body), today=date(2026, 12, 9), **quiet) == empty, body


def test_render_embeds_the_failure_series():
    fails = {"d": ["2026-12-08"], "ok": [5], "series": [["http-404", [2]]], "as_of": ""}
    page = build.render({A: "2026-11-04"}, Counter({("CanESM6-0-MR", "historical"): 2}), "east.esgf.io", datetime(2026, 12, 8, tzinfo=UTC), fails=fails)
    series = json.loads(page.split('<script id="series" type="application/json">')[1].split("</script>")[0])
    assert series["fail"] == fails
