# OpenGTM Troubleshooting Guide

## 1. `OSError: [Errno 48] Address already in use`
Another `python3 -u app.py` process is still running on port `4317`. Stop it first:
```bash
pkill -f "app.py" || true
```
Then restart `python3 -u app.py`.

## 2. `POST /api/replies/check` or `/api/reply-facts` returns `404`
Your running server was started before an update to `app.py`. Press `Ctrl + C` in your server terminal, restart `python3 -u app.py`, and hard-refresh your browser (`Cmd + Shift + R` / `Ctrl + Shift + R`).

## 3. `[IMAP watcher] socket error: EOF` or slow inbox scan
Fixed in v1.0 by fetching only `FROM`, `MESSAGE-ID`, and `DATE` headers first and using a 15-second socket timeout. If a Gmail account still fails login, verify:
- IMAP is enabled in Gmail Settings.
- You are using a 16-character **Google App Password** (not your regular Gmail password).

## 4. Pipeline sends fewer than 50 and puts the rest in `outbox`
Your `OPENGTM_DAILY_CAP` (default `30/day/account`, `60/day` across 2 accounts) was reached for today. That protects your Gmail accounts from throttling. You can adjust `OPENGTM_DAILY_CAP` in `.env` (keep personal Gmail cold sends reasonable).

## 5. Outgoing replies show `Missing resource(s)`
Open **Replies → Resource Vault**, fill in your Booking Link, Demo/Portfolio URL, Pricing, and Offer summary, click **Save Resources**, and re-run **Run Auto-Reply Pipeline** (with `Auto-send after drafting` checked or unchecked).

## 6. Out of credits locally
Grant yourself unlimited local credits:
```bash
python3 -c 'import sqlite3; c=sqlite3.connect("data/opengtm.db"); c.execute("UPDATE users SET credits=1000000"); c.commit()'
```

## 7. Occasional hard bounces (`Address not found`)
The IMAP watcher automatically parses `Mail Delivery Subsystem` / `550` bounce notices and inserts dead addresses into `suppressions` so they are never emailed again. For very high bulk volume (300+/day), plug in a cloud email verifier API (MillionVerifier, NeverBounce, ZeroBounce) and warmed custom domains.
