# OpenGTM Architecture

Single-file Python 3 stdlib backend (app.py) + vanilla JS SPA (static/index.html) + SQLite (data/opengtm.db).

Flow:
1. /api/analyze -> Fetches URL and infers ICP, offer, and 3 value-first email angles.
2. /api/search/companies -> Multi-country Google discovery (Serper primary -> Apify backup, multi-key failover).
3. /api/scrape/emails -> Ordered same-domain email extraction (mailto & visible page emails first).
4. /api/leads/verify -> Stdlib UDP DNS MX + SMTP RCPT probe (ISP port-25 safe fallback).
5. /api/campaigns/send-one -> Lock-free UTF-8 EmailMessage round-robin SMTP with duplicate & suppression guards.
6. Background thread -> IMAP reply polling every 5 minutes (imap.gmail.com:993).

Tables: users, companies, leads, campaigns, sends, smtp_daily, transactions, replies, outbox, suppressions.
