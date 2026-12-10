# CMIP7 virtualization status

Live page: https://earthstackllc.github.io/cmip7-virtualization-status/
It counts the virtualized CMIP7 datasets (Icechunk stores on OSN with a committed snapshot; a store a run left empty does not count) against those published in the ESGF catalog, and splits the published total into virtualized, failed (by cause, each dataset once, from the `items` counts of the failure summary) and not yet tried.
Two charts show them over time, cumulative, per week or per day. One puts both on the same date axis: published items (latest, not retracted) by their `created` day and stores by the day their first object was written to OSN, with the gap between them (not yet virtualized) shaded. The other shows failed virtualizations by day and failure class.
The failure counts come from `cmip7-virtualization/scratch/status/failures.json` on OSN, which the virtualization run rewrites hourly (days, class names and counts only); if it is missing or malformed the chart says "No data yet" and the rest of the page still builds.
A GitHub Actions job rebuilds and deploys it daily (06:30 UTC), on push and on demand; all data is public and read anonymously.
Build locally: `uv run python -m status_site.build --out _site`. Tests: `uv run --with pytest pytest tests`.
The build fails, and the previous page stays up, if the OSN listing or the catalog crawl comes back empty.
