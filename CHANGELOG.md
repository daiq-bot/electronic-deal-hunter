# Changelog

## v0.9.0 - 2026-12-06

- Public self-hosted release of ElectronicDealHunter (zero third-party PyPI dependencies, Python 3.11+/3.12+ standard library only).
- Multi-channel ingestion: authenticated webhook (`POST /api/ingest` with Bearer token and `HMAC-SHA256` replay protection), read-only IMAP-SSL email collector, FreshRSS bridge, RSS/surplus feeds, and HTTP `ETag`/`If-Modified-Since` page monitoring.
- Compiled hardware matching rules (GPUs >=24 GB VRAM, unified-memory systems >=32 GB, U.S. unlocked smartphones, homelab surplus hardware) with defect/empty-box filtering.
- Multi-layer deduplication, landed-cost estimation, four-tier market valuation, SQLite storage, and local Web UI with 90-day SVG price-history curves.
- Includes synthetic offline demo (`demo_v04.py`), Docker deployment configuration, and 168 automated unit tests.
