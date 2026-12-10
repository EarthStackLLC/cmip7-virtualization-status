"""Build the status page from live public data: the OSN bucket listing and the ESGF catalog.

uv run python -m status_site.build --out _site

Exits non-zero when the OSN listing or the catalog crawl is empty, so a broken run publishes nothing.
"""

import argparse
import html
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

OSN = "https://nyu1.osn.mghpcc.org"
BUCKET = "leap-pangeo-pipeline"
STORES = "cmip7-virtualization/icechunk-v2/"
# East first; West is the fallback (it ignores `fields`, so its pages are much larger)
CATALOGS = ("https://discovery.east.esgf.io", "https://discovery.west.esgf.io")
DRS_PREFIX = "MIP-DRS7.CMIP7."
# the snapshot Icechunk writes when it creates a repository; a store whose only snapshot
# is this one was never committed (its run died or is still going) and opens empty
FIRST_SNAPSHOT = "1CECHNKREP0F1RSTCMT0"
# versions the open snippet was tested with (2-step slice of a store on OSN)
PINS = "icechunk==2.4.1 xarray==2026.9.0 zarr==3.4.2 cftime==1.6.6.1 numpy==2.5.5"
# keys of an item id after DRS_PREFIX
FIELDS = (
    "activity",
    "institution",
    "source",
    "experiment",
    "variant",
    "region",
    "frequency",
    "variable",
    "branding",
    "grid",
    "version",
)
# per-day outcome counts of the virtualization runs, written by the runner (cmip7-internal
# scripts/publish_failures.py) under scratch/, which is never counted as a store
FAILURES = "cmip7-virtualization/scratch/status/failures.json"
# failure classes charted on their own, in color order; any other failure is "other"
FAIL_CLASSES = (
    "partial-chunks",
    "http-404",
    "mixed-encodings",
    "served-size-mismatch",
    "inconsistent-chunk-shapes",
    "timeout",
    "memory",
)
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLASS = re.compile(r"^[a-z0-9-]{1,40}$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
# a summary with a day before FIRST_DAY or after tomorrow, more than MAX_DAYS days, or
# more than MAX_BYTES is refused: one bad clock must not stretch the chart over centuries
FIRST_DAY, MAX_DAYS, MAX_BYTES = "2025-01-01", 1000, 1_000_000
KEEP_FIELDS = "id,properties.latest,properties.retracted,properties.created"
_NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}


def list_objects(client: httpx.Client, bucket: str, prefix: str) -> Iterator[tuple[str, str]]:
    """(key, LastModified) of every object under `prefix` (anonymous ListObjectsV2, all pages)."""
    params = {"list-type": "2", "prefix": prefix}
    while True:
        r = client.get(f"/{bucket}", params=params)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for c in root.findall("s3:Contents", _NS):
            if k := c.findtext("s3:Key", namespaces=_NS):
                yield k, c.findtext("s3:LastModified", default="", namespaces=_NS)
        token = root.findtext("s3:NextContinuationToken", namespaces=_NS)
        if root.findtext("s3:IsTruncated", namespaces=_NS) != "true" or not token:
            return
        params["continuation-token"] = token


def stores_on_osn(client: httpx.Client | None = None, log=print) -> dict[str, str]:
    """Item id -> day its store was first written (earliest LastModified of its objects),
    for the CMIP7 stores that work: a `repo` object and a committed snapshot (one other
    than FIRST_SNAPSHOT). Streams the listing."""
    client = client or httpx.Client(base_url=OSN, timeout=60)
    first: dict[str, str] = {}
    repos: set[str] = set()
    committed: set[str] = set()
    for key, modified in list_objects(client, BUCKET, STORES):
        item_id, _, rest = key.removeprefix(STORES).partition("/")
        if not item_id.startswith(DRS_PREFIX):
            continue
        if rest == "repo":
            repos.add(item_id)
        elif rest.startswith("snapshots/") and rest != f"snapshots/{FIRST_SNAPSHOT}":
            committed.add(item_id)
        day = modified[:10]
        if day and (item_id not in first or day < first[item_id]):
            first[item_id] = day
    if empty := len(repos - committed):
        log(f"{empty} stores were never committed; not counted as virtualized")
    return {i: first.get(i, "") for i in repos & committed}


def failures(client: httpx.Client | None = None, log=print, today: date | None = None) -> dict:
    """Per-day failed attempts by class, from the runner's summary on OSN:
    {"d": [day], "ok": [count], "series": [[class, [count per day]]], "as_of": str,
    "items": [[class, datasets]] or None}. `items` counts each dataset tried once, over
    all days: the datasets with no working attempt, by their last failure class; None if
    the summary has no such counts.
    The summary is checked strictly (days, class names, counts); anything unexpected or
    unreachable gives an empty series and the chart says so, the build goes on."""
    empty = {"d": [], "ok": [], "series": [], "as_of": "", "items": None}
    latest = ((today or datetime.now(UTC).date()) + timedelta(days=1)).isoformat()
    client = client or httpx.Client(base_url=OSN, timeout=60)
    try:
        r = client.get(f"/{BUCKET}/{FAILURES}")
        r.raise_for_status()
        if len(r.content) > MAX_BYTES:
            raise ValueError("summary too large")
        raw = r.json()
        days, n = raw["d"], raw["n"]
        if not (
            isinstance(days, list)
            and len(days) <= MAX_DAYS
            and all(isinstance(d, str) and _DAY.match(d) and FIRST_DAY <= d <= latest and date.fromisoformat(d) for d in days)
            and days == sorted(set(days))
            and isinstance(n, dict)
            and all(
                isinstance(k, str)
                and _CLASS.match(k)
                and isinstance(v, list)
                and len(v) == len(days)
                and all(type(x) is int and x >= 0 for x in v)
                for k, v in n.items()
            )
        ):
            raise ValueError("unexpected shape")
        items = raw.get("items")
        if not (
            items is None
            or isinstance(items, dict)
            and all(isinstance(k, str) and _CLASS.match(k) and type(v) is int and v >= 0 for k, v in items.items())
        ):
            raise ValueError("unexpected items")
        gen = raw.get("generated")
        as_of = gen[:16].replace("T", " ") + " UTC" if isinstance(gen, str) and _STAMP.match(gen) else ""
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log(f"failure summary unavailable: {e!r}")
        return empty
    other = [sum(v[i] for k, v in n.items() if k != "ok" and k not in FAIL_CLASSES) for i in range(len(days))]
    series = [[k, n[k]] for k in FAIL_CLASSES if any(n.get(k, []))]
    if any(other):
        series.append(["other", other])
    if items is None:
        return {"d": days, "ok": n.get("ok", [0] * len(days)), "series": series, "as_of": as_of, "items": None}
    failed = sorted(([k, items[k]] for k in FAIL_CLASSES if items.get(k)), key=lambda kv: -kv[1])
    if rest := sum(v for k, v in items.items() if k != "ok" and k not in FAIL_CLASSES):
        failed.append(["other", rest])
    return {"d": days, "ok": n.get("ok", [0] * len(days)), "series": series, "as_of": as_of, "items": failed}


def parse(item_id: str) -> dict[str, str]:
    return dict(zip(FIELDS, item_id.removeprefix(DRS_PREFIX).split("."), strict=True))


def crawl_published(
    base: str,
    client: httpx.Client,
    limit: int = 1000,
    log=print,
    created: Counter | None = None,
) -> Counter:
    """Published (latest, not retracted) CMIP7 items per (model, experiment); streamed page by page.
    `created`, if given, counts the same items by the day they were created on the catalog."""
    url = f"{base}/search?collections=CMIP7&limit={limit}&fields={KEEP_FIELDS}"
    counts: Counter = Counter()
    seen = 0
    while url:
        for attempt in range(5):
            try:
                r = client.get(url)
                r.raise_for_status()
                break
            except httpx.HTTPError:
                if attempt == 4:
                    raise
                time.sleep(2**attempt)
        page = r.json()
        feats = page.get("features", [])
        for f in feats:
            p = f.get("properties", {})
            if not p.get("latest") or p.get("retracted"):
                continue
            try:
                d = parse(f["id"])
            except ValueError:
                continue
            counts[(d["source"], d["experiment"])] += 1
            if created is not None and (day := (p.get("created") or "")[:10]):
                created[day] += 1
        seen += len(feats)
        if seen % 20000 < limit:
            log(f"{base}: {seen} items")
        url = next(
            (lk["href"] for lk in page.get("links", []) if lk.get("rel") == "next"),
            None,
        )
        if not feats:
            break
    return counts


def published_cells(client: httpx.Client | None = None, log=print) -> tuple[Counter, str, Counter]:
    """Crawl the first catalog that returns items; raise if none does. Also returns the
    published items per creation day (see crawl_published)."""
    client = client or httpx.Client(timeout=60)
    for base in CATALOGS:
        created: Counter = Counter()
        try:
            counts = crawl_published(base, client, log=log, created=created)
        except httpx.HTTPError as e:
            log(f"{base} failed: {e!r}")
            continue
        if counts:
            return counts, base.removeprefix("https://discovery."), created
        log(f"{base} returned no published items")
    raise SystemExit("no published items from any catalog")


def build_data(ids: set[str], published: Counter) -> dict:
    """Compact JSON for the page: strings are interned in `s`, a dataset is a list of
    indexes, and a cell holds the datasets of one (model, experiment), its number of
    distinct variables and ensemble members, and the number published. A published cell
    with no virtualized dataset has no rows."""
    strings: dict[str, int] = {}

    def ix(v: str) -> int:
        return strings.setdefault(v, len(strings))

    fields = [k for k in FIELDS if k not in ("source", "experiment")]
    cells: dict[tuple[str, str], list] = {}
    for item_id in sorted(ids):
        try:
            f = parse(item_id)
        except ValueError:
            continue
        cells.setdefault((f["source"], f["experiment"]), []).append([ix(f[k]) for k in fields])
    var, variant = fields.index("variable"), fields.index("variant")
    for cell in published:
        cells.setdefault(cell, [])
    models = sorted({m for m, _ in cells})
    exps = sorted({e for _, e in cells})
    return {
        "fields": fields,
        "s": list(strings),
        "models": models,
        "exps": exps,
        "cells": [
            [
                models.index(m),
                exps.index(e),
                rows,
                len({r[var] for r in rows}),
                len({r[variant] for r in rows}),
                max(published.get((m, e), 0), len(rows)),
            ]
            for (m, e), rows in cells.items()
        ],
    }


def timeline(created: Counter, stores: dict[str, str], today: date | None = None) -> dict:
    """Daily counts for the published-vs-virtualized chart, days with no count left out.
    `pub`: published (latest, not retracted) items by the day they were created on the catalog.
    `virt`: stores by the day they were first written on OSN. A day before FIRST_DAY or
    after tomorrow (a bad clock) counts on the first or last plausible day, so the totals
    still match and one bad clock does not stretch the axis."""
    hi = ((today or datetime.now(UTC).date()) + timedelta(days=1)).isoformat()

    def daily(c: Counter) -> dict:
        ok = [d for d, n in c.items() if n and _DAY.match(d)]
        lo = min((d for d in ok if FIRST_DAY <= d <= hi), default=FIRST_DAY)
        top = max((d for d in ok if FIRST_DAY <= d <= hi), default=hi)
        out: Counter = Counter()
        for d in ok:
            out[min(max(d, lo), top)] += c[d]
        days = sorted(out)
        return {"d": days, "n": [out[d] for d in days]}

    return {"pub": daily(created), "virt": daily(Counter(d for d in stores.values() if d))}


def render(
    ids: set[str] | dict[str, str],
    published: Counter,
    catalog: str,
    now: datetime,
    created: Counter | None = None,
    fails: dict | None = None,
) -> str:
    data = build_data(set(ids), published)
    stores = ids if isinstance(ids, dict) else {}
    series = timeline(created or Counter(), stores, now.date())
    fails = fails or {"d": [], "ok": [], "series": [], "as_of": "", "items": None}
    series["fail"] = {k: v for k, v in fails.items() if k != "items"}
    n = sum(len(c[2]) for c in data["cells"])
    m = sum(c[5] for c in data["cells"])
    as_of = f"{now:%Y-%m-%d %H:%M} UTC · published: ESGF {catalog}"
    if fails.get("items") is not None and fails.get("as_of"):
        as_of += f" · failed: run log of {fails['as_of']}"
    return (
        TEMPLATE.replace("__DATA__", json.dumps(data, separators=(",", ":")).replace("</", "<\\/"))
        .replace(
            "__SERIES__",
            json.dumps(series, separators=(",", ":")).replace("</", "<\\/"),
        )
        .replace("__CATALOG__", html.escape(catalog))
        .replace("__N__", f"{n:,}")
        .replace("__OF__", f"virtualized of {m:,} published ({100 * n / m:.1f} %)")
        .replace("__SPLIT__", split(n, m, fails.get("items")))
        .replace("__ASOF__", html.escape(as_of))
        .replace("__PINS__", html.escape(PINS))
        .replace("__ENDPOINT__", OSN)
        .replace("__BUCKET__", BUCKET)
        .replace("__STORES__", STORES)
    )


def split(n: int, m: int, failed: list | None) -> str:
    """The headline as rows that add up to the total (m >= n by build_data): virtualized,
    failed (by class) and not yet tried. Without the runner's per-dataset counts, or when
    they exceed what is not virtualized (they would not add up), failed and not yet tried
    are one row."""

    def row(label: str, value: int, what: str) -> str:
        return f'<tr><th scope="row">{label}</th><td>{value:,}</td><td>{what}</td></tr>'

    rows = [row("Virtualized", n, "A working store opens on OSN.")]
    f = sum(v for _, v in failed) if failed is not None else None
    if f is not None and n + f <= m:
        by = " · ".join(f'<span class="nw">{html.escape(k)} {v:,}</span>' for k, v in failed)
        cause = f" By cause: {by}." if by else ""
        rows.append(row("Failed", f, f"Tried, no working store; each dataset counts once.{cause}"))
        rows.append(row("Not yet tried", m - n - f, "Published, no attempt yet."))
    else:
        rows.append(row("Not virtualized", m - n, "Failed or not yet tried."))
    rows.append(row("Total", m, "Published on ESGF (latest version, not retracted). Stores of older versions count as virtualized."))
    cap = '<caption class="sr">Datasets by state; the rows above the total add up to it</caption>'
    return f'<table class="split">{cap}<tbody>{"".join(rows)}</tbody></table>'


TEMPLATE = (Path(__file__).with_name("page.html")).read_text()


def main(argv=None) -> Path:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="_site", help="output directory")
    a = p.parse_args(argv)
    ids = stores_on_osn()
    if not ids:
        raise SystemExit("OSN listing returned no CMIP7 stores")
    published, catalog, created = published_cells()
    fails = failures()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    page = out / "index.html"
    page.write_text(render(ids, published, catalog, datetime.now(UTC), created, fails))
    (out / ".nojekyll").touch()
    print(
        f"{len(ids)} stores, {sum(published.values())} published -> {page} ({page.stat().st_size / 1e3:.0f} kB)"
    )
    return page


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
