"""uv run --with pytest pytest tests"""

import json
from collections import Counter
from datetime import UTC, datetime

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


def test_timeline_splits_first_and_later_versions():
    created = {
        "d1": ["2026-01-02", "2026-03-01"],
        "d2": ["2026-03-01"],
        "d3": ["2026-02-01", "2026-01-15"],
    }
    t = build.timeline(created, {A: "2026-11-04", B: "2026-11-04"})
    assert t["pub"] == {
        "d": ["2026-01-02", "2026-01-15", "2026-02-01", "2026-03-01"],
        "new": [1, 1, 0, 1],
        "ver": [0, 0, 1, 1],
    }
    assert t["virt"] == {"d": ["2026-11-04"], "n": [2]}


def test_crawl_collects_created_days_of_every_item():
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
    created: dict = {}
    counts = build.crawl_published("https://x", client, log=lambda *_: None, created=created)
    assert counts == Counter({("CanESM6-0-MR", "historical"): 1})
    assert created == {
        A.rpartition(".")[0]: ["2026-01-02"],
        B.rpartition(".")[0]: ["2026-01-03"],
    }


def test_render_embeds_the_series_and_no_private_names():
    page = build.render(
        {A: "2026-11-04"},
        Counter({("CanESM6-0-MR", "historical"): 2}),
        "east.esgf.io",
        datetime(2026, 12, 8, tzinfo=UTC),
        {A.rpartition(".")[0]: ["2026-01-02"]},
    )
    series = json.loads(page.split('<script id="series" type="application/json">')[1].split("</script>")[0])
    assert series["virt"] == {"d": ["2026-11-04"], "n": [1]}
    assert "__" not in page.replace("__init__", "")
    for word in ("craig", "ubuntu", "s3://", "localhost"):
        assert word not in page
