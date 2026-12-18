# OpenGTM — Complete Local Setup & Origin Guide

OpenGTM is a zero-dependency, local-first AI outbound engine built in pure Python 3 stdlib + vanilla HTML/JS. No pip install, no Docker, no hidden $30 card wall.

## Why OpenGTM Exists
OpenGTM was built after hitting a mandatory card/subscription wall on a "free $30 credits" outbound tool. Using a clean-room approach inspired by REA, it delivers a transparent bring-your-own-key alternative anyone can run locally or self-host.

## 1. How to Start OpenGTM (Every Time)
Run this in Terminal:

    cd /Users/user/CarlClaudeCode/OpenGTM && python3 -u app.py

Open http://localhost:4317 in your browser. Press Ctrl+C in Terminal to stop.

## 2. Configure Free API Keys (.env)
Copy .env.example to .env (never commit .env to GitHub):

    cp .env.example .env

- Search Discovery (Primary, ~0.5s): https://serper.dev/ (2,500 free searches) -> SERPER_API_KEY and optional SERPER_API_KEY_2
- Search Discovery (Backup): https://apify.com/ ($5/mo free credits) -> APIFY_TOKEN and optional APIFY_TOKEN_2
- LLM Provider: GROQ_API_KEY (free tier), or OPENAI_API_KEY / ANTHROPIC_API_KEY
- Email Sending & Reply Watching (Gmail App Password):
  1. Turn on 2-Step Verification in your Google Account.
  2. Create a 16-character App Password.
  3. Set SMTP_HOST=smtp.gmail.com, SMTP_PORT=587, SMTP_USER, SMTP_PASS, SMTP_FROM.
  4. Optional 2nd inbox: SMTP_USER_2, SMTP_PASS_2, SMTP_FROM_2.
- Safety Cap: Keep OPENGTM_DAILY_CAP=30 while warming up before ramping higher.

## 3. Running Your First Campaign
1. Sign up locally at http://localhost:4317 (instant 750 free credits).
2. Paste your website URL (domain-only works).
3. Expand "Refine targeting" to optionally set comma-separated countries, lead quantity (10/20/50/100), proof/free-trial hook, and a sample winning email.
4. Click "Run Auto-GTM Pipeline" (watch Steps 1-5 progress bar).
5. Click "Launch Campaign", edit/review in the modal, and click "Confirm & Launch".

## 4. Automatic Replies, Unsubscribes & Follow-Ups
While python3 -u app.py is running, a background IMAP watcher checks Gmail every 5 minutes:
- Replies from emailed leads appear in the Replies tab classified as hot, question, ooo, not_interested, or unsubscribe.
- Unsubscribes are added permanently to the suppressions table.
- Use "Send Due Day-5 Follow-Ups" in Replies to nudge silent leads once.

## 5. Security Checklist Before Going Public on GitHub
- Confirm .gitignore ignores .env, data/, and *.log.
- Rotate any API keys ever pasted into chats or logs.

## 6. Granting Local Credits (Unlimited Local / Open-Source Mode)
Local and self-hosted users can set any credit balance directly in SQLite:

    python3 -c "import sqlite3; c=sqlite3.connect('data/opengtm.db'); c.execute('UPDATE users SET credits=1000000'); c.commit(); print('Done')"

Replace 1000000 with 1000000000 (or any number) whenever you want to top up locally.
