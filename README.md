# OpenGTM

An open-source, local-first B2B outbound and AI reply engine. Paste your domain, discover real operating businesses, extract real same-domain emails, verify DNS MX / SMTP, send round-robin from your own mailboxes, and convert hot replies in one click — **with zero $30 card wall and zero invented leads**.

## Why OpenGTM Exists
When testing paid AI outreach tools like Explee, claiming "free credits" required putting a credit card behind a subscription wall. OpenGTM is an independent, clean-room MIT alternative built for founders, solo builders, and small agencies who want transparent BYO-key outreach running right on their own machine.

## Complete Feature Set (v1.0)
- **Domain Analysis:** Paste your website and OpenGTM generates your ICP, offer, and personalized campaign angles using Groq AI (no invented 14-day trials or fake discounts).
- **Repeat-Until-Target Discovery Loop:** Loops across rotated search queries, pages (1–4), and regions (USA, UK, Canada, Ghana, Kenya, South Africa, Australia, Nigeria, Ireland, New Zealand) until it hits your exact target count of *verified* emails.
- **Real Same-Domain Email Extraction:** Scrapes published emails only (zero `info@`/`sales@` pattern guessing) and skips directories, SaaS giants, and previously emailed domains.
- **DNS MX / SMTP Verification + Duplicate Guard:** Verifies mail exchange records before sending and tracks sent/suppressed addresses in SQLite so nobody gets emailed twice.
- **2-Account Round-Robin Sending:** Splits volume evenly across up to 2 SMTP accounts (e.g., Gmail App Passwords) with configurable `OPENGTM_DAILY_CAP` (default `30/day/account`). Excess leads queue safely in `outbox`.
- **Fast Header-First IMAP Reply Watcher:** Polls both Gmail accounts every 5 minutes (only checking `FROM` / `MESSAGE-ID` headers first for speed, downloading full bodies only for actual leads).
- **AI Sentiment & Auto-Suppression:** Classifies replies (`hot`, `warm`, `question`, `ooo`, `not_interested`, `unsubscribe`) via Groq AI with natural-language fallback. Both natural opt-outs ("please remove me from your list") and hard bounces (`Mail Delivery Subsystem` / `550`) are **automatically suppressed**.
- **Resource Vault & 1-Click Auto-Reply Pipeline:** Save your verified booking link, pricing, demo URL, and offer notes once. OpenGTM drafts grounded replies for hot leads, **flags missing resources instead of inventing them**, and sends threaded `Re:` replies in one click (with optional review-first toggle).
- **Day-5 Follow-Up Runner:** Sends 1 polite nudge to silent leads via `POST /api/followups/run`, skipping anyone who replied or unsubscribed.

## Quick Start (5 Minutes)
```bash
cp .env.example .env
# Add your free GROQ_API_KEY, SERPER_API_KEY, and Gmail App Password(s)
python3 -u app.py
```
Open `http://localhost:4317`, create your local account, and launch your first Auto-GTM pipeline.

## Granting Unlimited Local Credits
For local/self-hosted use, grant yourself any credit balance directly in SQLite:
```bash
python3 -c 'import sqlite3; c=sqlite3.connect("data/opengtm.db"); c.execute("UPDATE users SET credits=1000000"); c.commit()'
```
(Replace `1000000` with `1000000000` or any balance you want.)

## Deliverability Note
Personal `@gmail.com` accounts allow up to 500 emails/day total, but cold outreach should stay around **30–60/day per inbox** while warming up. Keep `OPENGTM_DAILY_CAP=30` initially (you can raise it in `.env` later without touching code). Move to dedicated warmed custom domains (Google Workspace, Resend, SES) when scaling past 100/day.

## Documentation
- `docs/GETTING_STARTED.md` — Full setup guide (Groq, Serper, Apify backup, Gmail App Passwords, local credits).
- `docs/ARCHITECTURE.md` — How the SQLite schema, discovery waves, IMAP watcher, and Resource Vault work together.
- `docs/API.md` — Complete REST endpoint reference for v1.0.
- `docs/TROUBLESHOOTING.md` — Fixes for port 4317 conflicts, IMAP EOF errors, 404 routes, Gmail limits, and bounces.
- `docs/GO_TO_MARKET.md` — Positioning and launch playbook.

## License
MIT License — see `LICENSE`.

## New in v1.2.0 — HarkPro Research Mode
- **Zero-Token Website Audit (`harkpro_engine.py`):** Checks each prospect's site for `missing`, `stale` (>90 days), or `active` blog/content sections before spending an AI call.
- **Live Keyword & Competitor Research:** Uses 1 compact Serper call per qualified lead to pull up to 3 real buyer-intent search queries and 3 real ranking competitors.
- **Campaign Vault & File Attachments:** Drop your PDF one-pager or proof screenshots into `data/attachments/` and toggle them directly from the home screen dropdown.
- **Smart ICP Picker (Multi-Select):** Generates 4 buyer-only ICP chips anchored to your offer and proof case study (never polluted with your own service keywords).
- **Hands-Free Autopilot + Draft Queue:** Auto-send toggle enabled by default, 1-click **Approve All**, **Clear Pending**, per-draft **Delete**, status filters (`All / Pending / Sent / Skipped`), CSV upload (Excel / Google Sheets exports), and live per-email sending preview.
- **Verified-Lead Caching & Unified Sidebar:** Unused verified leads stay cached in SQLite for faster repeat runs, and the sticky sidebar collapses to a compact icon rail.

### How Draft Queue Runs (v1.2.1)
1. **Research & Review:** Run **Auto-GTM** (or paste/upload a CSV in **Draft Queue** and click **Research & Draft**). Qualified leads populate as editable cards under **Pending**.
2. **Edit Silently:** Tweak any subject line or email body inline — edits auto-save automatically (`Saved ✓`), with no extra `Save` or `Approve` buttons per card.
3. **One-Click Animated Send:** Click **`Send All (X)`** once. OpenGTM shows a live spinner and recipient status while sending each email over SMTP with your selected attachments, smoothly fading each card out into **Sent** as it completes.
4. **Optional Hands-Free Mode:** Check **Auto-send hands-free** if you want the queue to auto-send right after research finishes.
