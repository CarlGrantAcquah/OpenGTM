# Changelog

## v1.2.1 — 2026-12-31
### 2-Stage Visual Review & Animated Send All
- **Human-in-the-Loop Draft Queue:** Research now populates editable cards in **Pending** by default (`Auto-send hands-free` unchecked) so you can inspect and tweak every personalized subject line and body before anything leaves your inbox.
- **Zero Button Clutter + Silent Auto-Save:** Replaced per-card `Save`, `Approve`, `Skip`, and `Send Now` buttons with silent debounced auto-save on edit (`Saved ✓`) and a single `Delete` button per card.
- **One-Click Animated `Send All (X)`:** Replaces the old `Approve All` / `Send All Approved` workflow with one primary button showing a live spinning loader (`Sending 1/X...`), per-email recipient status, and smooth slide/fade removal as each message is confirmed sent over SMTP.
- **Single-Draft Sending & Auth Reliability:** Fixed `data-did` card lookup and auth headers (`Authorization: Bearer` + `credentials: same-origin`) so edits and sequential single-draft sends (`draft_id`) execute reliably against `/api/research/send-approved`.
- **Smart Button State & Clean Status Flow:** `Research & Draft` dims to `↻ Re-Research` when pending drafts are ready to send and resets once the queue clears.
- **Optional Hands-Free Mode:** Re-checking `Auto-send hands-free` still works seamlessly, now pausing briefly so you see the drafted queue before animating each send out into **Sent**.

## v1.2.0 — HarkPro Research Mode, Smart ICP Picker & Unified UI
- **HarkPro Research Engine (`harkpro_engine.py`)**: Zero-token website audit (`missing` / `stale` / `active` blog freshness check), 1-call Serper live buyer-intent keyword + ranking competitor research, and single-shot grounded email drafting (zero hallucinated stats or pricing).
- **Campaign Vault & File Attachments**: Store offer, pricing, proof points, CTA, signature, and attachable PDF/image proof files from `data/attachments/` directly on the home screen.
- **Smart ICP Picker (Multi-Select)**: Suggests 4 buyer-only ICP chips anchored to your offer and proof case study — preventing competitor/agency search pollution.
- **Hands-Free Autopilot + Draft Queue**: Auto-send toggle enabled by default, 1-click **Approve All**, **Clear Pending**, per-draft **Delete**, status filters (`All / Pending / Sent / Skipped`), CSV upload (Excel / Google Sheets exports), and live per-email sending preview modal.
- **Smart Verified-Lead Caching**: Newly discovered, unemailed verified leads stay cached in SQLite for instant reuse on matching runs.
- **Auto-GTM → Draft Queue Handoff**: Clicking **Launch Campaign** automatically hands off the newest fresh verified leads into HarkPro Research Mode.
- **Gemini-Style Collapsible Sticky Sidebar**: Collapses cleanly to an icon rail with hover tooltip and compact settings/profile icons.
