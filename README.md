# mf-sec-data

Figures from US companies' own SEC filings, kept exactly as filed, for a pre-registered test of Joel Greenblatt's Magic Formula (2012–2023, then 2024 onward).

- Source: SEC Financial Statement Data Sets (public domain), https://www.sec.gov/data-research/sec-markets-data/financial-statement-data-sets
- `scripts/extract.py` keeps only the fields the test needs. Each value stays tied to its filing, so only figures filed before a given date are used.
- `data/` is written by the `fetch-sec` workflow. It needs a repository secret `SEC_UA` ("Name email"), as the SEC asks of automated downloads.

Not investment advice.
