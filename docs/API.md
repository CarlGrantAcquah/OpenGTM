# OpenGTM API Reference (v1.0)

All authenticated endpoints require the session cookie returned by `/api/auth/login` or `/api/auth/register`.

## Auth & Status
- `POST /api/auth/register` — Create a local user account.
- `POST /api/auth/login` — Sign in and receive session cookie.
- `GET /api/me` — Returns current user, credit balance, and live stats (`leads`, `sent`, `hot_replies`).

## Auto-GTM Discovery & Sending
- `POST /api/analyze` — Analyze user domain, return ICP, offer, and campaign angles.
- `POST /api/search/companies` — Real web discovery via Serper (primary) / Apify (backup). Params: `domain`, `icp`, `offer`, `location`, `limit`, `exclude_domains`, `wave`.
- `POST /api/scrape/emails` — Extract real same-domain published emails from a website URL.
- `POST /api/leads/import` — Import CSV (`name,email,company,title,source`).
- `POST /api/leads/verify` — Verify leads via DNS MX / SMTP probe.
- `GET /api/leads` — List imported leads.
- `POST /api/campaigns` — Save a campaign draft.
- `POST /api/campaigns/send-one` — Send 1 personalized email with round-robin SMTP, duplicate-send guard, suppression check, and `OPENGTM_DAILY_CAP` enforcement (queues excess to `outbox`).
- `GET /api/sends` — List sent/queued messages.

## Replies, Sentiment, Resource Vault & Follow-Ups
- `GET /api/replies` — List replies with `from_email`, `subject`, `classification`, `sentiment`, `reason`, `draft_reply`, `missing_resources`, and `replied_at`.
- `POST /api/replies` — Manually classify a pasted reply.
- `POST /api/replies/check` — Fast header-first IMAP scan + Groq sentiment classification + auto-unsubscribe + hard-bounce suppression.
- `GET /api/reply-facts` / `POST /api/reply-facts` — Read or save Resource Vault (`offer_summary`, `pricing`, `booking_link`, `demo_url`, `extra_notes`).
- `POST /api/replies/draft` — Draft custom grounded reply for `{reply_id}` or `{all: true}`; returns `missing_resources`.
- `POST /api/replies/send` — Send `{reply_id, body?}` or `{send_all_ready: true}` as threaded `Re:` email via SMTP.
- `POST /api/followups/run` — Send 1 Day-5 nudge to silent leads not in `replies` or `suppressions`.
