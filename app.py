import os
import io
import json
import csv
import re
import time
import threading
import sqlite3
import smtplib
import socket
import struct
import urllib.request
import urllib.parse
import urllib.error

from contextlib import contextmanager

def _load_dotenv():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as ef:
        for line in ef:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v

_load_dotenv()

# ── Configuration ─────────────────────────────────────────────────────────────

PORT = int(os.environ.get("OPENGTM_PORT", "4317"))
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "opengtm.db")

SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_USER_2 = os.environ.get("SMTP_USER_2", "")
SMTP_PASS_2 = os.environ.get("SMTP_PASS_2", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "OpenGTM <outreach@localhost>")

GROQ_KEY = os.environ.get("GROQ_API_KEY", "")
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "")
PAYSTACK_SECRET = os.environ.get("PAYSTACK_SECRET_KEY", "")
OPENGTM_SECRET = os.environ.get("OPENGTM_SECRET", "dev-secret-change-me")

COST_PER_EMAIL = 1
COST_PER_EMAIL_VERIFICATION = 1
FREE_CREDITS = 750

# ── LLM throttling (Groq free tier = 10 RPM) ─────────────────────────────────

_llm_lock = threading.RLock()
_last_llm_ts = 0.0
LLM_MIN_GAP = 7.0
LLM_RETRY_WAIT = 8.0
LLM_MAX_RETRIES = 2

_lock = threading.Lock()

# ── Database ──────────────────────────────────────────────────────────────────

def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with sqlite3.connect(DB_PATH) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            name TEXT,
            credits INTEGER DEFAULT 0,
            created_at REAL DEFAULT (strftime('%s','now'))
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            domain TEXT NOT NULL,
            name TEXT,
            icp TEXT,
            offer TEXT,
            angles_json TEXT,
            created_at REAL DEFAULT (strftime('%s','now')),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            company_id INTEGER,
            name TEXT,
            email TEXT,
            title TEXT,
            company TEXT,
            linkedin TEXT,
            notes TEXT,
            source TEXT,
            email_verified INTEGER DEFAULT 0,
            verify_reason TEXT DEFAULT NULL,
            created_at REAL DEFAULT (strftime('%s','now')),
            FOREIGN KEY(user_id) REFERENCES users(id),
            FOREIGN KEY(company_id) REFERENCES companies(id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS campaigns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            company_id INTEGER,
            name TEXT,
            angle TEXT,
            subject_tmpl TEXT,
            body_tmpl TEXT,
            status TEXT DEFAULT 'draft',
            sent INTEGER DEFAULT 0,
            created_at REAL DEFAULT (strftime('%s','now')),
            FOREIGN KEY(user_id) REFERENCES users(id),
            FOREIGN KEY(company_id) REFERENCES companies(id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS sends (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER,
            lead_id INTEGER,
            user_id INTEGER,
            to_email TEXT,
            subject TEXT,
            body TEXT,
            channel TEXT,
            status TEXT,
            created_at REAL DEFAULT (strftime('%s','now')),
            FOREIGN KEY(campaign_id) REFERENCES campaigns(id),
            FOREIGN KEY(lead_id) REFERENCES leads(id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS smtp_daily (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_email TEXT NOT NULL,
            date TEXT NOT NULL,
            count INTEGER DEFAULT 0,
            UNIQUE(account_email, date)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            kind TEXT,
            amount_usd REAL,
            credits INTEGER,
            status TEXT,
            created_at REAL DEFAULT (strftime('%s','now')),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            body TEXT,
            classification TEXT,
            created_at REAL DEFAULT (strftime('%s','now')),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            campaign_id INTEGER,
            lead_id INTEGER,
            to_email TEXT,
            subject TEXT,
            body TEXT,
            account_email TEXT,
            status TEXT DEFAULT 'queued',
            attempts INTEGER DEFAULT 0,
            last_error TEXT,
            created_at REAL DEFAULT (strftime('%s','now')),
            FOREIGN KEY(user_id) REFERENCES users(id),
            FOREIGN KEY(campaign_id) REFERENCES campaigns(id),
            FOREIGN KEY(lead_id) REFERENCES leads(id)
        )""")
        c.commit()

@contextmanager
def db():
    """Context manager returning a sqlite3 cursor."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn.cursor()
    finally:
        conn.commit()
        conn.close()

# ── Auth ──────────────────────────────────────────────────────────────────────

import hashlib
import hmac
import base64

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100000)
    return base64.b64encode(salt + dk).decode()

def verify_password(stored: str, password: str) -> bool:
    raw = base64.b64decode(stored)
    salt, dk = raw[:16], raw[16:]
    expected = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100000)
    return hmac.compare_digest(dk, expected)

def make_session_token(user_id: int) -> str:
    payload = f"{user_id}:{int(time.time())}"
    sig = hmac.new(OPENGTM_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.b64encode(f"{payload}:{sig}".encode()).decode()

def parse_session_token(token: str):
    try:
        raw = base64.b64decode(token).decode()
        parts = raw.split(":")
        if len(parts) != 3:
            return None
        user_id, ts, sig = parts
        expected = hmac.new(OPENGTM_SECRET.encode(), f"{user_id}:{ts}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        return int(user_id)
    except Exception:
        return None

# ── Helpers ───────────────────────────────────────────────────────────────────

def scrape_text(domain):
    """Fetch page text + title for a bare domain OR full URL. Returns (domain, title, text)."""
    try:
        raw = domain.strip()
        url = raw.rstrip("/") if raw.startswith(("http://", "https://")) else f"https://{raw.rstrip("/")}/"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"})
        html = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "ignore")
        import html as _html_mod
        title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        title = _html_mod.unescape(re.sub(r"\s+", " ", title_m.group(1)).strip()) if title_m else domain
        cleaned = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
        cleaned = re.sub(r"<(script|style|noscript|svg|head|nav|header|footer)[^>]*>.*?</\1>", " ", cleaned, flags=re.I | re.S)
        meta_m = re.search(r'<meta[^>]+(?:name=["\']description["\']|property=["\']og:description["\'])[^>]+content=["\']([^"\']+)["\']', html, re.I)
        if not meta_m:
            meta_m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:name=["\']description["\']|property=["\']og:description["\'])', html, re.I)
        body_txt = re.sub(r"<[^>]+>", " ", cleaned)
        text = (meta_m.group(1).strip() + " " + body_txt) if meta_m else body_txt
        text = _html_mod.unescape(text)
        text = re.sub(r"\s+", " ", text).strip()
        return domain, title, text
    except Exception as e:
        print("scrape_text err:", e)
        return domain, domain, ""

def extract_json(raw):
    """Best-effort JSON extraction from LLM output."""
    try:
        return json.loads(raw)
    except Exception:
        pass
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    return None

def personalize(tmpl, lead):
    if not tmpl:
        return ""
    name = (lead.get("name") or "there").strip()
    first = name.split()[0] if name else "there"
    raw_co = (lead.get("company") or "your team").strip()
    co = raw_co.split(" - ")[0].split(" | ")[0].strip()[:40]
    title = (lead.get("title") or "").strip()
    out = tmpl
    sender_n = SMTP_FROM.split("<")[0].strip() if (SMTP_FROM and "<" in SMTP_FROM and "opengtm" not in SMTP_FROM.lower()) else "Team"
    for k, v in (("first_name", first), ("name", name), ("company", co), ("title", title), ("sender_name", sender_n)):
        out = out.replace("{{" + k + "}}", v).replace("{" + k + "}", v)
    if first.lower() in ("team", "there"):
        out = re.sub(r"\b(Hi|Hey|Hello)\s+(Team|there)\s*,", f"\\1 {co} team,", out, flags=re.I)
    return out

# ── LLM ───────────────────────────────────────────────────────────────────────

def _wait_429(body, e):
    wait = LLM_RETRY_WAIT
    m = re.search(r"try again in (\d+)s", body or "")
    if m:
        wait = float(m.group(1)) + 1.5
    print(f"Rate limited ({e}); waiting {wait:.1f}s before retry")
    time.sleep(wait)
    return True

def llm_text(prompt):
    """Try Anthropic → OpenAI → Groq → template fallback. Throttled, retries on 429."""
    global _last_llm_ts
    with _llm_lock:
        gap = _last_llm_ts + LLM_MIN_GAP - time.time()
        if gap > 0:
            time.sleep(gap)
        _last_llm_ts = time.time()
    ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

    if ANTHROPIC_KEY:
        for attempt in range(LLM_MAX_RETRIES + 1):
            try:
                req = urllib.request.Request("https://api.anthropic.com/v1/messages",
                    data=json.dumps({"model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
                                     "max_tokens": 800,
                                     "messages": [{"role": "user", "content": prompt}]}).encode(),
                    headers={"x-api-key": ANTHROPIC_KEY,
                             "anthropic-version": "2023-06-01",
                             "content-type": "application/json",
                             "User-Agent": ua})
                with urllib.request.urlopen(req, timeout=10) as r:
                    return "".join(b.get("text", "") for b in json.load(r)["content"])
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "ignore") if e.code == 429 else ""
                if e.code == 429 and attempt < LLM_MAX_RETRIES:
                    _wait_429(body, e)
                    continue
                print("Anthropic err", e)
                break
            except Exception as e:
                print("Anthropic err", e)
                break

    if OPENAI_KEY:
        for attempt in range(LLM_MAX_RETRIES + 1):
            try:
                req = urllib.request.Request("https://api.openai.com/v1/chat/completions",
                    data=json.dumps({"model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                                     "messages": [{"role": "user", "content": prompt}]}).encode(),
                    headers={"Authorization": f"Bearer {OPENAI_KEY}",
                             "content-type": "application/json",
                             "User-Agent": ua})
                with urllib.request.urlopen(req, timeout=10) as r:
                    return json.load(r)["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "ignore") if e.code == 429 else ""
                if e.code == 429 and attempt < LLM_MAX_RETRIES:
                    _wait_429(body, e)
                    continue
                print("OpenAI err", e)
                break
            except Exception as e:
                print("OpenAI err", e)
                break

    if GROQ_KEY:
        models = [os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"),
                  "openai/gpt-oss-120b", "openai/gpt-oss-20b",
                  "qwen/qwen3-8b", "allam-2-7b"]
        seen = set()
        candidate_models = [m for m in models if not (m in seen or seen.add(m))]
        for model in candidate_models:
            for attempt in range(LLM_MAX_RETRIES + 1):
                try:
                    req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions",
                        data=json.dumps({"model": model,
                                         "messages": [{"role": "user", "content": prompt}],
                                         "max_tokens": 800,
                                         "temperature": 0.7}).encode(),
                        headers={"Authorization": f"Bearer {GROQ_KEY}",
                                 "content-type": "application/json",
                                 "User-Agent": ua})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return json.load(r)["choices"][0]["message"]["content"]
                except urllib.error.HTTPError as e:
                    body = e.read().decode("utf-8", "ignore") if e.code == 429 else ""
                    if e.code == 429 and attempt < LLM_MAX_RETRIES:
                        _wait_429(body, e)
                        continue
                    print(f"Groq err ({model})", e)
                    break
                except Exception as e:
                    print(f"Groq err ({model})", e)
                    break

    # Template fallback — never fails the flow
    return None

def _llm_json(prompt, fallback):
    raw = llm_text(prompt)
    if raw:
        res = extract_json(raw)
        if res is not None:
            return res
    return fallback

# ── DNS / Email verification ─────────────────────────────────────────────────

def dns_mx(domain):
    """Query MX records via stdlib UDP socket to 8.8.8.8:53."""
    try:
        # Build DNS query
        msg_id = 0x1234
        flags = 0x0100  # standard query, recursion desired
        qdcount = 1
        ancount = 0
        nscount = 0
        arcount = 0
        header = struct.pack("!HHHHHH", msg_id, flags, qdcount, ancount, nscount, arcount)

        qname = b""
        for label in domain.split("."):
            qname += bytes([len(label)]) + label.encode()
        qname += b"\x00"
        qtype = struct.pack("!H", 15)   # MX
        qclass = struct.pack("!H", 1)   # IN

        query = header + qname + qtype + qclass

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(5)
        sock.sendto(query, ("8.8.8.8", 53))
        data, _ = sock.recvfrom(4096)
        sock.close()

        # Parse answer section
        ptr = 12  # skip header
        # skip question section
        while data[ptr] != 0:
            ptr += data[ptr] + 1
        ptr += 5  # null byte + qtype + qclass

        ancount = struct.unpack("!H", data[6:8])[0]
        mx_records = []
        for _ in range(ancount):
            # skip name (2 bytes if pointer, else variable)
            if data[ptr] & 0xC0:
                ptr += 2
            else:
                while data[ptr] != 0:
                    ptr += data[ptr] + 1
                ptr += 1
            rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", data[ptr:ptr + 10])
            ptr += 10
            if rtype == 15 and rclass == 1:
                pref = struct.unpack("!H", data[ptr:ptr + 2])[0]
                ptr += 2
                # parse MX domain name
                labels = []
                while True:
                    if data[ptr] & 0xC0:
                        ptr += 2
                        break
                    length = data[ptr]
                    if length == 0:
                        ptr += 1
                        break
                    labels.append(data[ptr + 1:ptr + 1 + length].decode())
                    ptr += 1 + length
                mx_domain = ".".join(labels)
                mx_records.append((pref, mx_domain))
            else:
                ptr += rdlen
        mx_records.sort(key=lambda x: x[0])
        return mx_records
    except Exception as e:
        print("DNS MX err:", e)
        return []

def verify_email_smtp(email):
    """Verify email via DNS MX + SMTP RCPT probe.
    Hard-fails only on missing MX or explicit 550/551/553 rejection.
    Transient 4xx/421 throttles and ISP port-25 blocks fall back to MX-valid."""
    domain = email.split("@")[-1].strip().lower()
    mx = dns_mx(domain)
    if not mx:
        return False, "no_mx"
    mx_host = mx[0][1]
    try:
        with smtplib.SMTP(mx_host, 25, timeout=10) as s:
            s.ehlo_or_helo_if_needed()
            s.mail("verify@opengtm.local")
            code, msg = s.rcpt(email)
        reason = msg.decode("utf-8", "ignore") if isinstance(msg, bytes) else str(msg)
        if code in (250, 251):
            return True, f"smtp_ok ({code})"
        if code in (550, 551, 553, 554):
            return False, f"smtp_reject ({code}): {reason[:80]}"
        return True, f"mx_valid_smtp_deferred ({code})"
    except Exception as e:
        return True, f"mx_valid_port25_blocked ({str(e)[:60]})"

# ── Company / person search ──────────────────────────────────────────────────

def analyze_company(domain, icp_hint="", offer_hint="", proof_hint="", sample_email=""):
    d, title, text = scrape_text(domain)
    prompt = f"""You are an expert GTM strategist. Company domain: {d}. Page title: {title}. Site text: {text[:3000]}
ICP hint: {icp_hint or 'infer it'} Offer hint: {offer_hint or 'infer it'}\nProof / free trial hook: {proof_hint or 'none'}\nWinning example email to mimic in tone/structure (do NOT copy names/links): {sample_email[:900] or 'none'}\nSTRICT: Do NOT invent free trials (e.g. '14-day trial'), discounts, or guarantees unless explicitly stated above. Always start the email body with 'Hi {{{{company}}}} team,' (never 'Hi Team' or 'Hi {{{{first_name}}}}'). Always sign off with {{{{sender_name}}}} — never {{{{title}}}}.
Return ONLY JSON: {{"name": str, "icp": str, "offer": str, "angles": [{{"name": str, "subject": str, "body": str}}]}} with 3 angles. Use {{{{first_name}}}} {{{{company}}}} {{{{title}}}} placeholders in body."""
    raw = llm_text(prompt)
    if raw:
        data = extract_json(raw)
        if data and isinstance(data, dict):
            return {"domain": d, "name": data.get("name", title), "icp": data.get("icp", icp_hint or "Decision Makers"), "offer": data.get("offer", offer_hint or title), "angles": data.get("angles", [])[:3]}
    clean_host = _extract_domain(d if "://" in d else f"https://{d}") or d
    raw_brand = re.split(r"\s+[\|\-\u2013\u2014]+\s+", title)[0].strip() if (title and title != d and "http" not in title.lower()) else ""
    name = raw_brand if (raw_brand and len(raw_brand.split()) <= 4) else clean_host.split(".")[0].replace("-", " ").title()
    short_title = title.strip() if (title and title != d and "http" not in title.lower()) else name
    offer = offer_hint.strip() if offer_hint else short_title
    clean_url = d if d.startswith(("http://", "https://")) else f"https://{d}"
    summary = text.strip()[:160].rsplit(" ", 1)[0] + "." if (text and len(text.strip()) > 35) else f"We help teams with {offer}."
    icp = icp_hint or "Decision Makers / Founders"
    angles = [
        {"name": "Value proposition", "subject": "Quick question for {{company}}", "body": f"Hi {{{{company}}}} team,\n\nI'm reaching out from {name} ({clean_url}). {summary}\n\nIf this is relevant to what you're working on, happy to share a quick walkthrough.\n\nBest,\n{{{{sender_name}}}}"},
        {"name": "Growth angle", "subject": "Idea for {{company}}", "body": f"Hi {{{{company}}}} team,\n\nNoticed {{{{company}}}} and thought {name} might be useful. {summary}\n\nOpen to a quick look this week?\n\nBest,\n{{{{sender_name}}}}"},
        {"name": "Direct offer", "subject": f"Quick note — {name}", "body": f"Hi {{{{company}}}} team,\n\nSharing {name} ({clean_url}) — {offer}.\n\nWorth a quick chat, or should I skip following up?\n\nBest,\n{{{{sender_name}}}}"},
    ]
    return {"domain": d, "name": name, "icp": icp, "offer": offer, "angles": angles}

def normalize_target_url(raw):
    raw = (raw or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        p = urllib.parse.urlparse(raw)
        return urllib.parse.urlunparse((p.scheme.lower(), p.netloc.lower(), p.path, p.params, p.query, p.fragment))
    if "/" in raw:
        host, rest = raw.split("/", 1)
        return f"{host.lower()}/{rest}"
    return raw.lower()

def _extract_domain(url):
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""

_SKIP_DOMAINS = (
    "facebook.com", "instagram.com", "twitter.com", "x.com", "linkedin.com",
    "youtube.com", "tiktok.com", "pinterest.com", "reddit.com", "wikipedia.org",
    "yelp.com", "tourradar.com", "wordpress.com", "shopify.com", "mailchimp.com", "hubspot.com", "moz.com", "ahrefs.com", "openai.com", "chatgpt.com", "bbc.com", "nytimes.com", "forbes.com", "oracle.com", "ibm.com", "adobe.com", "apple.com", "microsoft.com", "ac.uk", "spotify.com", "aws.com", "crunchbase.com", "apollo.io", "zoominfo.com", "maven.com", "zeliq.com", "researchgate.net", "goodfirms.co", "sortlist.com", "upcity.com", "designrush.com", "g2.com", "clutch.co", "semrush.com", "ycombinator.com", "tripadvisor.com", "yellowpages.com", "trustpilot.com",
    "glassdoor.com", "indeed.com", "amazon.com", "google.com", "bing.com",
    "duckduckgo.com", "medium.com", "github.com", "gov", "edu"
)

def _collect_keys(single_prefix, csv_name):
    keys = [k.strip() for k in os.environ.get(csv_name, "").split(",") if k.strip()]
    for name in (single_prefix, f"{single_prefix}_2", f"{single_prefix}_3", f"{single_prefix}_4"):
        val = os.environ.get(name, "").strip()
        if val and val not in keys:
            keys.append(val)
    return keys

def _search_web_real(query, limit=8, page=1):
    """Discover real business websites: Serper first (fast ~0.5s), then Apify backup.
    Supports multi-key failover for both providers via *_API_KEY/_2 or *_KEYS CSV."""
    results = []
    seen = set()

    def add_item(title, url, desc, source):
        dom = _extract_domain(url)
        if not dom or "." not in dom or dom in seen:
            return
        if any(dom == s or dom.endswith("." + s) for s in _SKIP_DOMAINS):
            return
        seen.add(dom)
        results.append({
            "name": (re.sub(r"[-_]+", " ", dom.split(".")[0]).strip().title() if len(title or "") > 38 or " - " in (title or "") or " | " in (title or "") else re.sub(r"\s+", " ", (title or dom)).strip())[:40],
            "website": f"https://{dom}",
            "domain": dom,
            "description": re.sub(r"\s+", " ", (desc or "")).strip()[:220],
            "source": source,
        })

    # Tier 1: Serper.dev (instant ~0.5s Google JSON, multi-key failover)
    for idx, serper_key in enumerate(_collect_keys("SERPER_API_KEY", "SERPER_API_KEYS"), 1):
        if len(results) >= limit:
            break
        try:
            req = urllib.request.Request(
                "https://google.serper.dev/search",
                data=json.dumps({"q": query, "num": 10, "page": page}).encode(),
                headers={"X-API-KEY": serper_key, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
            for org in data.get("organic", []):
                add_item(org.get("title", ""), org.get("link", ""), org.get("snippet", ""), f"serper_{idx}")
            if results:
                return results[:limit]
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:180]
            print(f"Serper key #{idx} HTTP {e.code}: {body}")
            continue
        except Exception as e:
            print(f"Serper key #{idx} err:", e)
            continue

    # Tier 2: Apify Google Search Scraper (backup, multi-token failover)
    for idx, apify_token in enumerate(_collect_keys("APIFY_TOKEN", "APIFY_TOKENS"), 1):
        if len(results) >= limit:
            break
        try:
            endpoint = f"https://api.apify.com/v2/acts/apify~google-search-scraper/run-sync-get-dataset-items?token={urllib.parse.quote(apify_token)}"
            payload = json.dumps({"queries": query, "resultsPerPage": max(limit * 2, 10), "maxPagesPerQuery": 1}).encode()
            req = urllib.request.Request(endpoint, data=payload, headers={"Content-Type": "application/json", "User-Agent": "OpenGTM/1.0"})
            with urllib.request.urlopen(req, timeout=45) as r:
                items = json.load(r)
            for page in (items if isinstance(items, list) else []):
                for org in page.get("organicResults", []):
                    add_item(org.get("title", ""), org.get("url", ""), org.get("description", ""), f"apify_{idx}")
            if results:
                return results[:limit]
            print(f"Apify token #{idx} returned 0 organicResults (items={len(items) if isinstance(items, list) else type(items).__name__})")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:180]
            print(f"Apify token #{idx} HTTP {e.code}: {body}")
            continue
        except Exception as e:
            print(f"Apify token #{idx} err:", e)
            continue

    return results[:limit]

def search_companies(domain, icp, offer, location="", limit=10, exclude_domains=None, wave=0):
    """Find REAL customer companies across locations, pages, and rotated query waves."""
    user_dom = _extract_domain(domain if "://" in domain else f"https://{domain}") or domain.lower()
    limit = max(1, min(int(limit or 10), 1000))

    locations = [l.strip() for l in (location or "").split(",") if l.strip()]
    if not locations:
        locations = ["USA", "UK", "Canada", "Ghana", "Kenya", "South Africa", "Australia", "Nigeria", "Ireland", "New Zealand"] if limit > 12 else [""]

    q_hint = llm_text(f'Convert this B2B buyer ICP into ONE short 2-4 word Google search query to find real business websites that match it (no quotes, no explanation). ICP: {icp}.')
    short_icp = " ".join(re.findall(r"[A-Za-z0-9&+-]+", (q_hint or icp))[:4])
    wave_mods = ["", "company", "services", "agency", "contact", "team", "group", "solutions"]
    mod = wave_mods[int(wave or 0) % len(wave_mods)]

    found = []
    seen_dom = {user_dom}
    if exclude_domains:
        for ed in exclude_domains:
            if ed:
                seen_dom.add(str(ed).lower().strip())

    # Rotate location order per wave so repeat passes hit fresh markets
    if wave and len(locations) > 1:
        shift = int(wave) % len(locations)
        locations = locations[shift:] + locations[:shift]

    for loc in locations:
        if len(found) >= limit:
            break
        loc_part = f" {loc}" if loc else ""
        mod_part = f" {mod}" if mod else ""
        query = f"{short_icp}{mod_part}{loc_part} -best -top -list -guide -wikipedia".strip()
        for pg in (1, 2, 3, 4):
            if len(found) >= limit:
                break
            batch = _search_web_real(query, limit=10, page=pg)
            if not batch:
                break
            for r in batch:
                dom_parts = r["domain"].split(".")
                if len(dom_parts) > 2 and dom_parts[-2] not in ("co", "com", "org", "net"):
                    continue
                if r["domain"] in seen_dom:
                    continue
                seen_dom.add(r["domain"])
                r["location"] = loc or "Global"
                found.append(r)
                if len(found) >= limit:
                    break

    if not found:
        return [{"name": f"No live results for '{short_icp}'", "description": "Check SERPER_API_KEY / APIFY_TOKEN in .env or refine ICP/locations.", "location": location or "Unknown", "size": "unknown", "monthly_traffic": "unknown", "website": None, "why_fit": "Search returned empty — no fake companies invented", "source": "no_results"}]

    # One single LLM call to score real companies (saves Groq RPM!)
    brief = "\n".join([f"- {c['name']} ({c['domain']}): {c['description']}" for c in found[:25]])
    prompt = f"""You are a B2B sales strategist. We sell: {offer} (ICP: {icp}).
Score these REAL businesses for fit. Do NOT invent new companies or URLs.
{brief}
Return ONLY a JSON array matching each input domain: [{{"domain": str, "why_fit": str, "size": str}}]"""
    fit_map = {}
    scored = _llm_json(prompt, [])
    if isinstance(scored, list):
        for s in scored:
            if isinstance(s, dict) and s.get("domain"):
                fit_map[_extract_domain("https://" + s["domain"].replace("https://", ""))] = s

    out = []
    for c in found:
        meta = fit_map.get(c["domain"], {})
        out.append({
            "name": c["name"],
            "description": c["description"] or f"Website: {c['website']}",
            "location": c.get("location", location or "Global"),
            "size": meta.get("size", "unknown"),
            "monthly_traffic": "unknown",
            "website": c["website"],
            "why_fit": meta.get("why_fit", f"Live match for {icp}"),
            "source": c["source"],
        })
    return out

def scrape_emails(domain):
    """Extract REAL emails from a company's website FIRST (ordered), then fill remaining slots
    with common role patterns only if fewer than 5 real emails are found."""
    dom = _extract_domain(domain if "://" in domain else f"https://{domain}") or domain.lower().strip()
    bad_markers = ("example.com", "test.com", "domain.com", "yourdomain", "sentry", "wixpress", "noreply", "no-reply", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", "@.")
    real_emails = []
    seen = set()

    def add_real(e):
        e = e.strip().lower().rstrip(".,;:")
        if not e or e in seen or "@" not in e:
            return
        if any(bad in e for bad in bad_markers):
            return
        edom = e.split("@")[-1]
        if dom and edom != dom and not edom.endswith("." + dom):
            return
        seen.add(e)
        real_emails.append(e)

    for path in ("/", "/contact", "/contact-us", "/about", "/team"):
        try:
            url = f"https://{dom}{path}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"})
            html = urllib.request.urlopen(req, timeout=8).read().decode("utf-8", "ignore")
            for m in re.finditer(r"mailto:([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})", html):
                add_real(m.group(1))
            for m in re.finditer(r"([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})", html):
                add_real(m.group(1))
            if len(real_emails) >= 5:
                break
        except Exception:
            continue

    return real_emails[:5]

def search_people(company_name, company_description, limit=3):
    """Find decision makers at a company. Returns roles only (no invented emails)."""
    prompt = f"""You are a lead researcher. For the company: {company_name} — {company_description}. Return JSON array of {limit} likely decision-maker roles with fields: role, title, reason_to_contact, source. Do not invent real names, emails, or phones. Label as 'ai_estimate'."""
    fallback = [
        {"role": "Head of Sales / Founder", "title": "Decision maker", "reason_to_contact": "Owns outbound and pipeline budget", "source": "ai_estimate"},
        {"role": "Marketing Director", "title": "Influencer", "reason_to_contact": "Runs campaigns and vendor eval", "source": "ai_estimate"},
        {"role": "Operations Manager", "title": "User", "reason_to_contact": "Runs day-to-day tooling", "source": "ai_estimate"},
    ][:limit]
    return _llm_json(prompt, fallback)

# ── SMTP sending (multi-account round-robin) ─────────────────────────────────

_smtp_accounts = []
if SMTP_USER and SMTP_PASS:
    _smtp_accounts.append((SMTP_USER, SMTP_PASS))
for _i in range(2, 21):
    _u = os.environ.get(f"SMTP_USER_{_i}", "").strip()
    _p = os.environ.get(f"SMTP_PASS_{_i}", "").strip()
    if _u and _p and "second_gmail" not in _u and "second_app_password" not in _p and "your_" not in _p.lower():
        _smtp_accounts.append((_u, _p))

_smtp_idx = 0
_smtp_idx_lock = threading.Lock()

def get_daily_count(account_email):
    today = time.strftime("%Y-%m-%d")
    with _lock, db() as c:
        row = c.execute("SELECT count FROM smtp_daily WHERE account_email=? AND date=?", (account_email, today)).fetchone()
        return row["count"] if row else 0

def increment_daily_count(account_email):
    today = time.strftime("%Y-%m-%d")
    with _lock, db() as c:
        c.execute("""INSERT INTO smtp_daily(account_email, date, count) VALUES(?,?,1)
                     ON CONFLICT(account_email, date) DO UPDATE SET count=count+1""",
                  (account_email, today))

def next_smtp_account():
    global _smtp_idx
    with _smtp_idx_lock:
        if not _smtp_accounts:
            return None
        # Find account under 300/day limit
        for _ in range(len(_smtp_accounts)):
            acct = _smtp_accounts[_smtp_idx]
            _smtp_idx = (_smtp_idx + 1) % len(_smtp_accounts)
            if get_daily_count(acct[0]) < int(os.environ.get('OPENGTM_DAILY_CAP', '30')):
                return acct
        return None  # all accounts at limit

from email.message import EmailMessage

import harkpro_engine as _hp

def send_email(to_email, subject, body, uid, attachments=None):
    """Send UTF-8 email via SMTP with multi-account round-robin. Falls back to outbox."""
    acct = next_smtp_account()
    if not acct:
        with _lock, db() as c:
            c.execute("INSERT INTO outbox(user_id, to_email, subject, body, status) VALUES(?,?,?,?,?)",
                      (uid, to_email, subject, body, "queued"))
        return "outbox_queued"
    user, pwd = acct
    try:
        msg = EmailMessage()
        msg["From"] = SMTP_FROM if SMTP_FROM and "@" in SMTP_FROM else user
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(body, charset="utf-8")
        if attachments:
            import mimetypes
            for fpath in attachments:
                if fpath and os.path.isfile(fpath):
                    ctype, _ = mimetypes.guess_type(fpath)
                    maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
                    with open(fpath, "rb") as af:
                        msg.add_attachment(af.read(), maintype=maintype, subtype=subtype, filename=os.path.basename(fpath))
        with smtplib.SMTP(SMTP_HOST or "smtp.gmail.com", int(SMTP_PORT or 587), timeout=60) as s:
            s.ehlo()
            s.starttls()
            s.ehlo()
            s.login(user, pwd)
            s.send_message(msg)
        increment_daily_count(user)
        return "smtp"
    except Exception as e:
        print("SMTP send err:", e)
        with _lock, db() as c:
            c.execute("INSERT INTO outbox(user_id, to_email, subject, body, status) VALUES(?,?,?,?,?)",
                      (uid, to_email, subject, body, "queued"))
        return "outbox_queued"

# ── HTTP Handler ─────────────────────────────────────────────────────────────

from http.server import BaseHTTPRequestHandler

class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[{time.strftime('%H:%M:%S')}] {fmt % args}")

    def need_user(self):
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        token = auth[7:]
        return parse_session_token(token)

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw)
        except Exception:
            return {}

    # ── GET ──
    def do_GET(self):
        p = self.path
        if p in ("/", "/index.html") or p.startswith("/?"):
            idx_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html")
            if os.path.exists(idx_path):
                with open(idx_path, "rb") as hf:
                    data = hf.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        if p == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if p == "/api/health":
            return self.send_json(200, {"status": "ok", "port": PORT})
        if p == "/api/me":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            with db() as c:
                u = c.execute("SELECT id,email,name,credits FROM users WHERE id=?", (uid,)).fetchone()
                leads = c.execute("SELECT COUNT(*) as cnt FROM leads WHERE user_id=? AND email_verified=1", (uid,)).fetchone()
                sent = c.execute("SELECT COUNT(*) as cnt FROM sends WHERE user_id=? AND status='sent'", (uid,)).fetchone()
                hot = c.execute("SELECT COUNT(*) as cnt FROM replies WHERE user_id=? AND classification='hot'", (uid,)).fetchone()
            if not u:
                return self.send_json(404, {"error": "user not found"})
            return self.send_json(200, {
                "user": {"id": u["id"], "email": u["email"], "name": u["name"], "credits": u["credits"]},
                "stats": {"leads": leads["cnt"] if leads else 0, "sent": sent["cnt"] if sent else 0, "hot_replies": hot["cnt"] if hot else 0}
            })
        if p == "/api/sends":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            with db() as c:
                sends = [dict(r) for r in c.execute("SELECT to_email, subject, channel, status, created_at FROM sends WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()]
            return self.send_json(200, {"sends": sends})
        if p == "/api/research/vault":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            files = []
            if _hp.ATTACH_DIR.exists():
                files = sorted([f.name for f in _hp.ATTACH_DIR.iterdir() if f.is_file() and not f.name.startswith(".")])
            return self.send_json(200, {"vault": _hp.get_vault(uid), "available_files": files})
        if p == "/api/research/drafts":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            _hp.ensure_harkpro_schema()
            with db() as c:
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM research_drafts WHERE user_id=? ORDER BY id DESC LIMIT 200", (uid,)
                ).fetchall()]
            return self.send_json(200, {"drafts": rows})
        if p == "/api/reply-facts":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            return self.send_json(200, {"facts": get_reply_facts(uid)})
        if p == "/api/replies":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            ensure_reply_composer_schema()
            with db() as c:
                replies = [dict(r) for r in c.execute("SELECT * FROM replies WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()]
            return self.send_json(200, {"replies": replies})
        if p == "/api/leads":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            with db() as c:
                leads = [dict(r) for r in c.execute("SELECT id, name, email, title, company, email_verified, verify_reason, created_at FROM leads WHERE user_id=? ORDER BY created_at DESC", (uid,)).fetchall()]
            return self.send_json(200, {"leads": leads})
        self.send_json(404, {"error": "Not found"})

    # ── POST ──
    def do_POST(self):
        p = self.path
        d = self.read_body()

        if p == "/api/research/vault":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            saved = _hp.save_vault(uid, d)
            return self.send_json(200, {"vault": saved})
        if p == "/api/research/suggest-icps":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            vault = _hp.get_vault(uid)
            for k in ("offer_name", "offer_summary", "pricing", "proof_points", "offer_url"):
                if d.get(k):
                    vault[k] = str(d.get(k)).strip()
            icps = _hp.suggest_icps(vault, llm_text, extract_json)
            return self.send_json(200, {"icps": icps})
        if p == "/api/research/generate":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            _hp.ensure_harkpro_schema()
            vault = _hp.get_vault(uid)
            limit = max(1, min(100, int(d.get("limit") or 10)))
            niche = (d.get("niche_hint") or vault.get("niche_hint") or "").strip()
            gap_mode = (d.get("gap_mode") or vault.get("gap_mode") or "missing_or_stale").strip()
            if gap_mode == "missing_blog":
                gap_mode = "missing_or_stale"
            serper_keys = _collect_keys("SERPER_API_KEY", "SERPER_API_KEYS")
            targets = []
            manual_raw = (d.get("manual_targets") or "").strip()
            if manual_raw:
                for line in manual_raw.splitlines():
                    parts = [x.strip() for x in line.split(",")]
                    if len(parts) >= 3:
                        targets.append({"email": parts[0], "company": parts[1], "domain": parts[2]})
                    elif len(parts) == 2:
                        targets.append({"email": parts[0], "company": parts[1].split(".")[0].title(), "domain": parts[1]})
            else:
                with db() as c:
                    already = {r["to_email"].lower() for r in c.execute(
                        "SELECT to_email FROM research_drafts WHERE user_id=?", (uid,)
                    ).fetchall()}
                    already |= {r["to_email"].lower() for r in c.execute(
                        "SELECT to_email FROM sends WHERE user_id=?", (uid,)
                    ).fetchall()}
                    cols = {r[1] for r in c.execute("PRAGMA table_info(leads)").fetchall()}
                    sel_cols = ["email"] + [k for k in ("company", "domain") if k in cols]
                    qrows = [dict(r) for r in c.execute(
                        f"SELECT {', '.join(sel_cols)} FROM leads WHERE user_id=? AND email_verified=1 ORDER BY id DESC LIMIT 400",
                        (uid,)
                    ).fetchall()]
                for r in qrows:
                    em = (r["email"] or "").strip()
                    if not em or em.lower() in already:
                        continue
                    dom = ((r.get("domain") if isinstance(r, dict) else "") or (em.split("@")[1] if "@" in em else "")).strip()
                    if not dom:
                        continue
                    comp = _hp.clean_company_name((r.get("company") if isinstance(r, dict) else r["company"]), dom)
                    targets.append({"email": em, "company": comp, "domain": dom})
                    if len(targets) >= limit * 5:
                        break
            def _norm_dom(val):
                s = (val or "").strip().lower()
                if "@" in s:
                    s = s.split("@", 1)[1]
                for pref in ("https://", "http://"):
                    if s.startswith(pref):
                        s = s[len(pref):]
                s = s.split("/", 1)[0].split("?", 1)[0].strip()
                return s[4:] if s.startswith("www.") else s

            with db() as c:
                _seen_domains = set()
                for _r in c.execute("SELECT domain, to_email FROM research_drafts WHERE user_id=? AND status IN ('pending','approved','sent')", (uid,)).fetchall():
                    _d = _norm_dom(_r["domain"] or _r["to_email"])
                    if _d:
                        _seen_domains.add(_d)
                for _r in c.execute("SELECT to_email FROM sends WHERE user_id=?", (uid,)).fetchall():
                    _d = _norm_dom(_r["to_email"])
                    if _d:
                        _seen_domains.add(_d)

            created = []
            skipped = []
            for t in targets:
                if len(created) >= limit:
                    break
                _td = _norm_dom(t.get("domain") or t.get("email"))
                if _td and _td in _seen_domains:
                    skipped.append({"domain": t["domain"], "reason": "already_contacted_domain"})
                    continue
                site = _hp.inspect_site(t["domain"])
                if not site.get("ok"):
                    skipped.append({"domain": t["domain"], "reason": site.get("error", "unreachable")})
                    continue
                bstat = site.get("blog_status", "active" if site.get("has_blog") else "missing")
                if gap_mode == "missing_blog" and site.get("has_blog"):
                    skipped.append({"domain": t["domain"], "reason": f"has_blog ({bstat}: {site.get('blog_evidence')})"})
                    continue
                if gap_mode == "missing_or_stale" and bstat == "active":
                    skipped.append({"domain": t["domain"], "reason": f"active_blog ({site.get('blog_latest_date')})"})
                    continue
                kw = _hp.research_keywords_and_competitors(site, niche, serper_keys)
                prompt = _hp.build_draft_prompt(t["company"], t["email"], vault, site, kw)
                parsed = None
                for _attempt in range(4):
                    raw = llm_text(prompt)
                    if raw:
                        parsed = _hp.parse_draft_json(raw, f"Quick idea for {t['company']}")
                        if parsed and parsed.get("body"):
                            break
                    time.sleep(10 * (_attempt + 1))
                if not parsed:
                    skipped.append({"domain": t["domain"], "reason": "llm_timeout"})
                    continue
                atts = [str(_hp.ATTACH_DIR / os.path.basename(a)) for a in vault.get("attachments", []) if os.path.isfile(_hp.ATTACH_DIR / os.path.basename(a))]
                with _lock, db() as c:
                    cur = c.execute("""INSERT INTO research_drafts(
                        user_id, to_email, company, domain, has_blog, blog_evidence, fit_score,
                        site_summary, keywords_json, competitors_json, subject, body, attachments_json, status
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                        uid, t["email"], t["company"], site.get("domain", t["domain"]),
                        1 if site.get("has_blog") else 0, site.get("blog_evidence", ""),
                        90 if not site.get("has_blog") else 60,
                        site.get("title", "")[:200],
                        json.dumps(kw.get("keywords", [])),
                        json.dumps(kw.get("competitors", [])),
                        (parsed.get("subject") or "").strip(),
                        (parsed.get("body") or "").strip(),
                        json.dumps(atts),
                        "sent" if d.get("auto_send") else "pending",
                    ))
                    new_id = cur.lastrowid
                if d.get("auto_send"):
                    ch = send_email(t["email"], (parsed.get("subject") or "").strip(), (parsed.get("body") or "").strip(), uid, attachments=atts)
                    with _lock, db() as c:
                        c.execute("INSERT INTO sends(user_id, to_email, subject, channel, status) VALUES(?,?,?,?,?)",
                                  (uid, t["email"], (parsed.get("subject") or "").strip(), ch, "sent" if ch == "smtp" else "queued"))
                        c.execute("UPDATE research_drafts SET sent_at=CURRENT_TIMESTAMP WHERE id=?", (new_id,))
                if _td:
                    _seen_domains.add(_td)
                created.append({"id": new_id, "email": t["email"], "domain": site.get("domain", t["domain"]), "subject": (parsed.get("subject") or "").strip(), "auto_sent": bool(d.get("auto_send"))})
                time.sleep(8.0)
            return self.send_json(200, {"created": len(created), "skipped": len(skipped), "created_items": created, "skipped_items": skipped})
        if p == "/api/research/draft/delete":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            with _lock, db() as c:
                if d.get("clear_pending"):
                    cur = c.execute("DELETE FROM research_drafts WHERE user_id=? AND status IN ('pending','skipped')", (uid,))
                    return self.send_json(200, {"deleted": cur.rowcount})
                did = int(d.get("id") or 0)
                cur = c.execute("DELETE FROM research_drafts WHERE user_id=? AND id=?", (uid, did))
                return self.send_json(200, {"deleted": cur.rowcount})
        if p == "/api/research/draft/update":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            did = int(d.get("id") or 0)
            status = (d.get("status") or "").strip()
            with _lock, db() as c:
                if "subject" in d or "body" in d:
                    c.execute("UPDATE research_drafts SET subject=?, body=? WHERE id=? AND user_id=?",
                              (str(d.get("subject") or ""), str(d.get("body") or ""), did, uid))
                if status in ("pending", "approved", "skipped"):
                    c.execute("UPDATE research_drafts SET status=? WHERE id=? AND user_id=?", (status, did, uid))
            return self.send_json(200, {"ok": True})
        if p == "/api/research/send-approved":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            did = d.get("draft_id")
            with db() as c:
                if did:
                    rows = [dict(r) for r in c.execute(
                        "SELECT * FROM research_drafts WHERE user_id=? AND id=? AND status IN ('approved','pending')", (uid, int(did))
                    ).fetchall()]
                else:
                    rows = [dict(r) for r in c.execute(
                        "SELECT * FROM research_drafts WHERE user_id=? AND status='approved' ORDER BY id ASC LIMIT 100", (uid,)
                    ).fetchall()]
            sent_cnt = 0
            queued_cnt = 0
            for r in rows:
                try:
                    atts = json.loads(r.get("attachments_json") or "[]")
                except Exception:
                    atts = []
                ch = send_email(r["to_email"], r["subject"], r["body"], uid, attachments=atts)
                with _lock, db() as c:
                    c.execute("INSERT INTO sends(user_id, to_email, subject, channel, status) VALUES(?,?,?,?,?)",
                              (uid, r["to_email"], r["subject"], ch, "sent" if ch == "smtp" else "queued"))
                    c.execute("UPDATE research_drafts SET status='sent', sent_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?", (r["id"], uid))
                if ch == "smtp":
                    sent_cnt += 1
                else:
                    queued_cnt += 1
            return self.send_json(200, {"sent": sent_cnt, "queued": queued_cnt, "total": len(rows)})
        if p == "/api/auth/signup":
            email = (d.get("email") or "").strip().lower()
            password = d.get("password") or ""
            name = (d.get("name") or "").strip()
            if not email or not password:
                return self.send_json(400, {"error": "email and password required"})
            with _lock, db() as c:
                existing = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
                if existing:
                    return self.send_json(400, {"error": "email already registered"})
                c.execute("INSERT INTO users(email, password_hash, name, credits) VALUES(?,?,?,?)",
                          (email, hash_password(password), name, FREE_CREDITS))
                uid = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]
            token = make_session_token(uid)
            return self.send_json(200, {"token": token, "free_credits": FREE_CREDITS})

        if p == "/api/auth/login":
            email = (d.get("email") or "").strip().lower()
            password = d.get("password") or ""
            with db() as c:
                u = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if not u or not verify_password(u["password_hash"], password):
                return self.send_json(401, {"error": "invalid credentials"})
            token = make_session_token(u["id"])
            return self.send_json(200, {"token": token})

        if p == "/api/analyze":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            domain = normalize_target_url(d.get("domain") or "")
            if not domain:
                return self.send_json(400, {"error": "domain required"})
            result = analyze_company(domain, d.get("icp", ""), d.get("offer", ""), d.get("proof", ""), d.get("sample_email", ""))
            with db() as c:
                cur = c.execute("INSERT INTO companies(user_id,domain,name,icp,offer,angles_json) VALUES(?,?,?,?,?,?)",
                                (uid, result["domain"], result["name"], result["icp"], result["offer"], json.dumps(result["angles"])))
                result["company_id"] = cur.lastrowid
            return self.send_json(200, result)

        if p == "/api/search/companies":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            domain = normalize_target_url(d.get("domain") or "")
            result = search_companies(domain, d.get("icp", ""), d.get("offer", ""), d.get("location", ""), d.get("limit", 10))
            companies = result if isinstance(result, list) else result.get("companies", [])
            return self.send_json(200, {"companies": companies})

        if p == "/api/search/people":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            result = search_people(d.get("company_name", ""), d.get("company_description", ""), d.get("limit", 3))
            people = result if isinstance(result, list) else result.get("people", [])
            return self.send_json(200, {"people": people})

        if p == "/api/scrape/emails":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            domain = normalize_target_url(d.get("domain") or "")
            if not domain:
                return self.send_json(400, {"error": "domain required"})
            emails = scrape_emails(domain)
            return self.send_json(200, {"domain": domain, "emails": emails})

        if p == "/api/leads/import":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            csv_text = d.get("csv") or ""
            added = 0
            lead_ids = []
            try:
                rdr = csv.DictReader(io.StringIO(csv_text))
                with _lock, db() as c:
                    for row in rdr:
                        low = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
                        email = low.get("email") or low.get("email_address") or ""
                        if "@" not in email:
                            continue
                        cur = c.execute("INSERT INTO leads(user_id,company_id,name,email,title,company,linkedin,notes,source) VALUES(?,?,?,?,?,?,?,?,?)",
                            (uid, d.get("company_id"), low.get("name") or low.get("full_name") or email.split("@")[0],
                             email, low.get("title") or low.get("job_title") or "", low.get("company") or "",
                             low.get("linkedin") or "", low.get("notes") or "", "csv import"))
                        added += 1
                        lead_ids.append(cur.lastrowid)
            except Exception as e:
                return self.send_json(400, {"error": str(e)})
            return self.send_json(200, {"added": added, "lead_ids": lead_ids})

        if p == "/api/leads/verify":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            lead_ids = d.get("lead_ids", [])
            if not lead_ids:
                return self.send_json(400, {"error": "lead_ids array required"})
            results = []
            with _lock, db() as c:
                for lid in lead_ids:
                    lead = c.execute("SELECT email FROM leads WHERE id=? AND user_id=?", (lid, uid)).fetchone()
                    if not lead:
                        results.append({"lead_id": lid, "verified": False, "reason": "not_found"})
                        continue
                    email = lead["email"]
                    ok, reason = verify_email_smtp(email)
                    c.execute("UPDATE leads SET email_verified=?, verify_reason=? WHERE id=?", (1 if ok else 0, reason, lid))
                    results.append({"lead_id": lid, "email": email, "verified": ok, "reason": reason})
            return self.send_json(200, {"results": results})

        if p == "/api/campaigns":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            with _lock, db() as c:
                cur = c.execute("INSERT INTO campaigns(user_id,company_id,name,angle,subject_tmpl,body_tmpl,status) VALUES(?,?,?,?,?,?,?)",
                    (uid, d.get("company_id"), d.get("name") or "Untitled campaign", d.get("angle") or "",
                     d.get("subject") or "Hi {{first_name}}", d.get("body") or "", "draft"))
            return self.send_json(200, {"id": cur.lastrowid})

        if p == "/api/campaigns/launch":
            return self.launch(self.need_user(), d)
        if p == "/api/campaigns/send-one":
            return self.send_one(self.need_user(), d)

        if p == "/api/reply-facts":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            return self.send_json(200, {"ok": True, "facts": save_reply_facts(uid, d)})
        if p == "/api/followups/run":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            return self.send_json(200, run_day5_followups(uid, int(d.get("days", 5)), int(d.get("limit", 25))))
        if p == "/api/replies/check":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            return self.send_json(200, {"ok": True, **poll_imap_replies(uid)})
        if p == "/api/replies/draft":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            if d.get("all"):
                return self.send_json(200, {"ok": True, **draft_all_hot_replies(uid)})
            res = generate_reply_draft(int(d.get("reply_id", 0)), uid)
            if not res:
                return self.send_json(404, {"error": "Reply not found"})
            return self.send_json(200, {"ok": True, **res})
        if p == "/api/replies/send":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            if d.get("send_all_ready"):
                ensure_reply_composer_schema()
                with db() as c:
                    rows = c.execute(
                        "SELECT id FROM replies WHERE user_id=? AND classification IN ('hot','warm','question') AND draft_reply != '' AND (replied_at IS NULL OR replied_at='')",
                        (uid,)
                    ).fetchall()
                sent, failed = [], []
                for rr in rows:
                    out = send_reply_email(rr["id"], uid)
                    (sent if out.get("ok") else failed).append(out)
                return self.send_json(200, {"ok": True, "sent": len(sent), "failed": len(failed), "details": sent + failed})
            out = send_reply_email(int(d.get("reply_id", 0)), uid, d.get("body"))
            return self.send_json(200 if out.get("ok") else 400, out)
        if p == "/api/replies":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            body = d.get("body", "")
            from_name = d.get("from_name", "Prospect")
            # Classify with LLM
            prompt = f"""Classify this prospect reply. Return ONLY JSON: {{"classification": "hot|question|ooo|not_interested", "reason": "one line"}}
Reply from {from_name}: {body}"""
            classification = "received"
            raw = llm_text(prompt)
            if raw:
                res = extract_json(raw)
                if res and res.get("classification") in ("hot", "question", "ooo", "not_interested"):
                    classification = res["classification"]
            with _lock, db() as c:
                c.execute("INSERT INTO replies(user_id,body,classification) VALUES(?,?,?)",
                          (uid, body, classification))
            return self.send_json(200, {"classification": classification})

        if p == "/api/paystack/initialize":
            uid = self.need_user()
            if not uid:
                return self.send_json(401, {"error": "not authenticated"})
            plan = d.get("plan", "")
            if not PAYSTACK_SECRET:
                return self.send_json(200, {"message": "Paystack not configured (demo mode)", "credits_added": 0})
            return self.send_json(200, {"authorization_url": "", "message": "Paystack configured but requires live key", "credits_added": 0})

        self.send_json(404, {"error": "Not found"})

    def send_one(self, uid, d):
        if not uid:
            return self.send_json(401, {"error": "not authenticated"})
        cid = d.get("campaign_id")
        lid = d.get("lead_id")
        with _lock, db() as c:
            camp = c.execute("SELECT * FROM campaigns WHERE id=? AND user_id=?", (cid, uid)).fetchone()
            lead = c.execute("SELECT * FROM leads WHERE id=? AND user_id=?", (lid, uid)).fetchone()
            u = c.execute("SELECT credits FROM users WHERE id=?", (uid,)).fetchone()
        if not camp or not lead:
            return self.send_json(404, {"error": "Campaign or lead not found"})
        if not u or u["credits"] < COST_PER_EMAIL:
            return self.send_json(402, {"error": "Not enough credits", "status": "skipped_no_credits"})
        with _lock, db() as c:
            dup = c.execute("SELECT 1 FROM sends WHERE user_id=? AND LOWER(to_email)=LOWER(?) AND status='sent' LIMIT 1", (uid, lead["email"])).fetchone()
        if dup:
            return self.send_json(200, {"lead_id": lid, "email": lead["email"], "channel": "skip_duplicate", "status": "skipped_duplicate"})

        camp = dict(camp)
        lead = dict(lead)
        subj = personalize(camp["subject_tmpl"], lead)
        body = personalize(camp["body_tmpl"], lead) + f"\n\n—\nUnsubscribe: reply 'unsubscribe' and I won't follow up again."

        # Send SMTP OUTSIDE any SQLite connection / transaction!
        channel = send_email(lead["email"], subj, body, uid)
        status = "sent" if channel == "smtp" else "queued_outbox"

        with _lock, db() as c:
            c.execute("INSERT INTO sends(campaign_id,lead_id,user_id,to_email,subject,body,channel,status) VALUES(?,?,?,?,?,?,?,?)",
                      (cid, lead["id"], uid, lead["email"], subj, body, channel, status))
            c.execute("UPDATE users SET credits=credits-? WHERE id=?", (COST_PER_EMAIL, uid))
            c.execute("UPDATE campaigns SET status='launched', sent=sent+1 WHERE id=?", (cid,))
            c.execute("INSERT INTO transactions(user_id,kind,amount_usd,credits,status) VALUES(?,?,?,?,?)",
                      (uid, "email_spend", 0, -COST_PER_EMAIL, "success"))
        return self.send_json(200, {"lead_id": lid, "email": lead["email"], "channel": channel, "status": status})

    def launch(self, uid, d):
        if not uid:
            return self.send_json(401, {"error": "not authenticated"})
        cid = d.get("campaign_id")
        with _lock, db() as c:
            camp = c.execute("SELECT * FROM campaigns WHERE id=? AND user_id=?", (cid, uid)).fetchone()
            if not camp:
                return self.send_json(404, {"error": "Campaign not found"})
            camp = dict(camp)
            leads = [dict(r) for r in c.execute("SELECT * FROM leads WHERE user_id=? AND email_verified=1", (uid,))]
            u = c.execute("SELECT credits FROM users WHERE id=?", (uid,)).fetchone()
        if not leads:
            return self.send_json(400, {"error": "No verified leads found. Run pipeline to find and verify emails first."})

        credits = u["credits"]
        sent = 0
        skipped = 0
        for lead in leads:
            if credits < COST_PER_EMAIL:
                skipped += 1
                continue
            subj = personalize(camp["subject_tmpl"], lead)
            body = personalize(camp["body_tmpl"], lead) + f"\n\n—\nUnsubscribe: reply 'unsubscribe' and I won't follow up again."
            # Send OUTSIDE any SQLite connection!
            channel = send_email(lead["email"], subj, body, uid)
            status = "sent" if channel == "smtp" else "queued_outbox"
            with _lock, db() as c:
                c.execute("INSERT INTO sends(campaign_id,lead_id,user_id,to_email,subject,body,channel,status) VALUES(?,?,?,?,?,?,?,?)",
                          (cid, lead["id"], uid, lead["email"], subj, body, channel, status))
                c.execute("UPDATE users SET credits=credits-? WHERE id=?", (COST_PER_EMAIL, uid))
                c.execute("UPDATE campaigns SET status='launched', sent=sent+1 WHERE id=?", (cid,))
                c.execute("INSERT INTO transactions(user_id,kind,amount_usd,credits,status) VALUES(?,?,?,?,?)",
                          (uid, "email_spend", 0, -COST_PER_EMAIL, "success"))
            credits -= COST_PER_EMAIL
            sent += 1
        return self.send_json(200, {"sent": sent, "skipped_no_credits": skipped, "remaining_credits": credits,
                                    "channel": "smtp (multi-account)" if _smtp_accounts else "outbox"})

# ── Main ──────────────────────────────────────────────────────────────────────



# --- Replies, AI Sentiment Analysis & Auto-Suppression ---
def ensure_reply_schema():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS suppressions (
            email TEXT PRIMARY KEY,
            reason TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        for col, ctype in (
            ("from_email", "TEXT DEFAULT ''"),
            ("subject", "TEXT DEFAULT ''"),
            ("msg_id", "TEXT DEFAULT ''"),
            ("sentiment", "TEXT DEFAULT ''"),
            ("reason", "TEXT DEFAULT ''"),
        ):
            try:
                c.execute(f"ALTER TABLE replies ADD COLUMN {col} {ctype}")
            except Exception:
                pass

def _strip_quoted_reply(text):
    lines = []
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith(">"):
            continue
        if re.match(r"^On .+ wrote:$", s) or (s.startswith("On ") and ("@" in s or "202" in s)):
            break
        if s in ("--", "—") and lines:
            break
        lines.append(line)
    out = "\n".join(lines).strip()
    return out if out else (text or "").strip()

def classify_reply_ai(text):
    clean = _strip_quoted_reply(text)[:1200]
    low = clean.lower()
    if not clean:
        return {"classification": "warm", "sentiment": "neutral", "reason": "Empty reply"}

    # Fast LLM sentiment + intent analysis via existing Groq helper
    try:
        prompt = (
            "Classify this cold-email prospect reply for sales intent.\n"
            "Return ONLY valid JSON with keys:\n"
            '{"classification": one of ["hot","warm","question","ooo","not_interested","unsubscribe"], '
            '"sentiment": one of ["positive","neutral","negative"], '
            '"reason": "short 3-8 word explanation"}\n'
            "Rules:\n"
            "- unsubscribe: any opt-out request like remove me, take me off, stop emailing, do not contact, unsubscribe.\n"
            "- hot: wants to talk, interested, asks to book a call, asks for pricing/details positively.\n"
            "- not_interested: polite decline without asking to be removed from list.\n"
            "- ooo: out of office / vacation auto-reply.\n"
            "- question: neutral question seeking info.\n"
            "- warm: polite/neutral acknowledgment.\n\n"
            f"Reply:\n{clean}"
        )
        raw = (llm_text(prompt) or "").strip()
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            parsed = json.loads(m.group(0))
            cls = str(parsed.get("classification", "")).lower().strip()
            sent = str(parsed.get("sentiment", "neutral")).lower().strip()
            reason = str(parsed.get("reason", "")).strip()[:80]
            if cls in ("hot", "warm", "question", "ooo", "not_interested", "unsubscribe"):
                if sent not in ("positive", "neutral", "negative"):
                    sent = "positive" if cls == "hot" else ("negative" if cls in ("unsubscribe", "not_interested") else "neutral")
                return {"classification": cls, "sentiment": sent, "reason": reason or "AI classified"}
    except Exception:
        pass

    # Smart natural-language fallback (if LLM unavailable)
    unsub_pats = [
        r"\bunsubscrib", r"\bremove me\b", r"\bremove my\b", r"\btake me off\b",
        r"\bstop emailing\b", r"\bstop messaging\b", r"\bstop contacting\b",
        r"\bdon'?t email\b", r"\bdo not email\b", r"\bdo not contact\b",
        r"\bdon'?t contact\b", r"\bopt[- ]?out\b", r"\bleave me alone\b",
        r"\bplease remove\b", r"\bdelete my email\b", r"\bno more emails\b",
    ]
    if any(re.search(p, low) for p in unsub_pats):
        return {"classification": "unsubscribe", "sentiment": "negative", "reason": "Opt-out / removal request"}
    if any(re.search(p, low) for p in [r"\bout of office\b", r"\bon vacation\b", r"\bauto[- ]?reply\b", r"\baway until\b"]):
        return {"classification": "ooo", "sentiment": "neutral", "reason": "Out of office auto-reply"}
    if any(re.search(p, low) for p in [r"\bnot interested\b", r"\bno thanks\b", r"\bno thank you\b", r"\bnot a fit\b", r"\bwe'?re good\b", r"\ball set\b", r"\balready have\b", r"\bpass for now\b"]):
        return {"classification": "not_interested", "sentiment": "negative", "reason": "Declined offer"}
    if any(re.search(p, low) for p in [r"\byes\b", r"\binterested\b", r"\blet'?s (chat|talk|connect|meet)\b", r"\bbook a call\b", r"\bsounds good\b", r"\bsounds great\b", r"\btell me more\b", r"\bsend (me )?(more )?(info|details|pricing)\b", r"\bhow much\b"]):
        return {"classification": "hot", "sentiment": "positive", "reason": "Positive interest"}
    if "?" in clean:
        return {"classification": "question", "sentiment": "neutral", "reason": "Prospect asked a question"}
    return {"classification": "warm", "sentiment": "neutral", "reason": "General reply"}

def _extract_email_body(msg):
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if ctype == "text/plain" and "attachment" not in disp:
                try:
                    return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace")
                except Exception:
                    pass
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                try:
                    html = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace")
                    return re.sub(r"<[^>]+>", " ", html)
                except Exception:
                    pass
    else:
        try:
            payload = msg.get_payload(decode=True)
            if payload:
                return payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
        except Exception:
            pass
    return ""

def poll_imap_replies(default_user_id=None):
    import imaplib, email as _email
    from email.utils import parseaddr
    from datetime import datetime, timedelta
    ensure_reply_composer_schema()

    with db() as c:
        rows = c.execute("SELECT lower(email) AS em, user_id FROM leads WHERE email IS NOT NULL AND email != ''").fetchall()
        lead_map = {r["em"]: r["user_id"] for r in rows}
        existing_ids = {r["msg_id"] for r in c.execute("SELECT msg_id FROM replies WHERE msg_id != ''").fetchall()}

    if not lead_map:
        return {"checked": 0, "added": 0, "suppressed": 0, "results": []}

    accounts = []
    for u_k, p_k in (("SMTP_USER", "SMTP_PASS"), ("SMTP_USER_2", "SMTP_PASS_2")):
        u = os.environ.get(u_k, "").strip()
        p = os.environ.get(p_k, "").strip()
        if u and p and "second_" not in u:
            accounts.append((u, p))

    since_str = (datetime.now() - timedelta(days=7)).strftime("%d-%b-%Y")
    checked = 0
    added = 0
    suppressed = 0
    results = []

    for u, p in accounts:
        M = None
        try:
            M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=15)
            M.login(u, p)
            M.select("INBOX")
            typ, data = M.search(None, f'(SINCE "{since_str}")')
            ids = (data[0].split() if (typ == "OK" and data and data[0]) else [])[-80:]
            for mid in reversed(ids):
                checked += 1
                th, hdr_data = M.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID DATE)])")
                if th != "OK" or not hdr_data or not hdr_data[0] or not isinstance(hdr_data[0], tuple):
                    continue
                hmsg = _email.message_from_bytes(hdr_data[0][1])
                from_addr = parseaddr(hmsg.get("From", ""))[1].lower().strip()
                is_bounce_sender = any(b in from_addr for b in ("mailer-daemon", "postmaster", "mail-daemon"))
                if (from_addr not in lead_map) and (not is_bounce_sender):
                    continue
                msg_id = (hmsg.get("Message-ID") or f"{from_addr}:{hmsg.get('Date','')}").strip()
                if msg_id in existing_ids:
                    continue
                t2, msg_data = M.fetch(mid, "(RFC822)")
                if t2 != "OK" or not msg_data or not msg_data[0] or not isinstance(msg_data[0], tuple):
                    continue
                msg = _email.message_from_bytes(msg_data[0][1])

                subject = str(msg.get("Subject", "")).strip()
                raw_body = _extract_email_body(msg)
                # Auto-bounce detector: suppress dead/unreachable addresses automatically
                if any(b in from_addr for b in ("mailer-daemon", "postmaster", "mail-daemon")) or any(
                    k in (subject + " " + raw_body[:300]).lower()
                    for k in ("address not found", "delivery status notification", "undeliverable", "user unknown", "recipient rejected", "mailbox unavailable", "550 ")
                ):
                    bounced = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_body)
                    b_added = 0
                    with db() as _bc:
                        for be in bounced:
                            bel = be.lower()
                            if bel in lead_map:
                                _bc.execute("INSERT OR IGNORE INTO suppressions (email, reason) VALUES (?,?)", (bel, "hard_bounce"))
                                b_added += 1
                    suppressed += b_added
                    existing_ids.add(msg_id)
                    continue
                body = _strip_quoted_reply(raw_body)
                ai = classify_reply_ai(body)
                uid = lead_map.get(from_addr) or default_user_id or 1

                with db() as c:
                    c.execute(
                        "INSERT INTO replies (user_id, body, classification, from_email, subject, msg_id, sentiment, reason) VALUES (?,?,?,?,?,?,?,?)",
                        (uid, body[:2000], ai["classification"], from_addr, subject[:200], msg_id, ai["sentiment"], ai["reason"])
                    )
                    if ai["classification"] == "unsubscribe":
                        c.execute("INSERT OR IGNORE INTO suppressions (email, reason) VALUES (?,?)", (from_addr, ai["reason"]))
                        suppressed += 1
                try:
                    if ai["classification"] in ("hot", "warm", "question"):
                        with db() as _c:
                            _rr = _c.execute("SELECT id FROM replies WHERE msg_id=? LIMIT 1", (msg_id,)).fetchone()
                        if _rr:
                            generate_reply_draft(_rr["id"], uid)
                except Exception:
                    pass
                existing_ids.add(msg_id)
                added += 1
                results.append({"from": from_addr, "body": body[:160], **ai})
        except Exception as e:
            print(f"[IMAP watcher] {u}: {e}")
        finally:
            if M is not None:
                try:
                    M.logout()
                except Exception:
                    pass
    return {"checked": checked, "added": added, "suppressed": suppressed, "results": results}

def _reply_watcher_loop():
    time.sleep(10)
    while True:
        try:
            poll_imap_replies()
        except Exception as e:
            print("[IMAP watcher loop err]", e)
        time.sleep(300)



# --- Resource Vault & AI Reply Composer ---
def ensure_reply_composer_schema():
    ensure_reply_schema()
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS reply_facts (
            user_id INTEGER PRIMARY KEY,
            offer_summary TEXT DEFAULT '',
            pricing TEXT DEFAULT '',
            booking_link TEXT DEFAULT '',
            demo_url TEXT DEFAULT '',
            extra_notes TEXT DEFAULT '',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        for col, ctype in (
            ("draft_reply", "TEXT DEFAULT ''"),
            ("missing_resources", "TEXT DEFAULT '[]'"),
            ("replied_at", "TEXT DEFAULT ''"),
            ("reply_sent_body", "TEXT DEFAULT ''"),
        ):
            try:
                c.execute(f"ALTER TABLE replies ADD COLUMN {col} {ctype}")
            except Exception:
                pass

def get_reply_facts(user_id):
    ensure_reply_composer_schema()
    with db() as c:
        r = c.execute("SELECT * FROM reply_facts WHERE user_id=?", (user_id,)).fetchone()
    if not r:
        return {"offer_summary": "", "pricing": "", "booking_link": "", "demo_url": "", "extra_notes": ""}
    return {k: (r[k] or "") for k in ("offer_summary", "pricing", "booking_link", "demo_url", "extra_notes")}

def save_reply_facts(user_id, data):
    ensure_reply_composer_schema()
    vals = (
        user_id,
        str(data.get("offer_summary", "")).strip(),
        str(data.get("pricing", "")).strip(),
        str(data.get("booking_link", "")).strip(),
        str(data.get("demo_url", "")).strip(),
        str(data.get("extra_notes", "")).strip(),
    )
    with db() as c:
        c.execute("""INSERT INTO reply_facts (user_id, offer_summary, pricing, booking_link, demo_url, extra_notes)
                     VALUES (?,?,?,?,?,?)
                     ON CONFLICT(user_id) DO UPDATE SET
                       offer_summary=excluded.offer_summary,
                       pricing=excluded.pricing,
                       booking_link=excluded.booking_link,
                       demo_url=excluded.demo_url,
                       extra_notes=excluded.extra_notes,
                       updated_at=CURRENT_TIMESTAMP""", vals)
    return get_reply_facts(user_id)

def generate_reply_draft(reply_id, user_id):
    ensure_reply_composer_schema()
    with db() as c:
        r = c.execute("SELECT * FROM replies WHERE id=? AND user_id=?", (reply_id, user_id)).fetchone()
    if not r:
        return None
    facts = get_reply_facts(user_id)
    prospect_msg = _strip_quoted_reply(r["body"] or "")
    sender_from = os.environ.get("SMTP_FROM", "")
    sender_name = sender_from.split("<")[0].strip() if "<" in sender_from else "Team"
    if not sender_name or "opengtm" in sender_name.lower():
        sender_name = "Carl Grant"

    vault_block = (
        f"Offer summary: {facts['offer_summary'] or '(NOT PROVIDED)'}\n"
        f"Pricing: {facts['pricing'] or '(NOT PROVIDED)'}\n"
        f"Booking / calendar link: {facts['booking_link'] or '(NOT PROVIDED)'}\n"
        f"Demo / portfolio URL: {facts['demo_url'] or '(NOT PROVIDED)'}\n"
        f"Extra notes / FAQs: {facts['extra_notes'] or '(NOT PROVIDED)'}\n"
    )

    missing = []
    draft = ""
    try:
        prompt = (
            "You are writing a concise, warm, human follow-up email to a B2B prospect who replied to our cold email.\n"
            "STRICT RULES:\n"
            "- NEVER invent pricing, URLs, calendar links, discounts, trials, or case studies not listed in the Resource Vault below.\n"
            "- If the prospect reply should include a booking link, pricing, or demo/portfolio link that is marked (NOT PROVIDED), list it in missing_resources.\n"
            "- Keep the draft under 85 words, conversational, zero hype, signed with the sender name.\n"
            'Return ONLY valid JSON: {"draft": "...", "missing_resources": ["Booking link", ...]}\n\n'
            f"Sender name: {sender_name}\n"
            f"Prospect email: {r['from_email'] or ''}\n"
            f"Classification: {r['classification'] or 'hot'}\n"
            f"Prospect reply:\n{prospect_msg}\n\n"
            f"Resource Vault:\n{vault_block}"
        )
        raw = (llm_text(prompt) or "").strip()
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            parsed = json.loads(m.group(0))
            draft = str(parsed.get("draft", "")).strip()
            mr = parsed.get("missing_resources", [])
            if isinstance(mr, list):
                missing = [str(x).strip() for x in mr if str(x).strip()][:5]
    except Exception:
        pass

    if not draft:
        parts = ["Hi there,", "", "Thanks so much for getting back to me!"]
        if facts["offer_summary"]:
            parts.append(facts["offer_summary"])
        if facts["demo_url"]:
            parts.append(f"You can take a quick look here: {facts['demo_url']}")
        if facts["pricing"]:
            parts.append(f"Pricing: {facts['pricing']}")
        if facts["booking_link"]:
            parts.append(f"Feel free to grab a quick time here: {facts['booking_link']}")
        else:
            parts.append("Would you like me to share a few times for a quick 15-minute chat?")
        parts.extend(["", "Best,", sender_name])
        draft = "\n".join(parts)

    if not facts["booking_link"] and "booking" not in " ".join(missing).lower() and "calendar" not in " ".join(missing).lower():
        if (r["classification"] or "") == "hot":
            missing.append("Booking link")
    if not facts["demo_url"] and "demo" not in " ".join(missing).lower() and "portfolio" not in " ".join(missing).lower():
        if (r["classification"] or "") in ("hot", "question"):
            missing.append("Demo / portfolio link")

    with db() as c:
        c.execute(
            "UPDATE replies SET draft_reply=?, missing_resources=? WHERE id=? AND user_id=?",
            (draft, json.dumps(missing), reply_id, user_id)
        )
    return {"id": reply_id, "draft_reply": draft, "missing_resources": missing}

def draft_all_hot_replies(user_id):
    ensure_reply_composer_schema()
    with db() as c:
        rows = c.execute(
            "SELECT id FROM replies WHERE user_id=? AND classification IN ('hot','warm','question') AND (replied_at IS NULL OR replied_at='')",
            (user_id,)
        ).fetchall()
    out = []
    for r in rows:
        res = generate_reply_draft(r["id"], user_id)
        if res:
            out.append(res)
    return {"drafted": len(out), "results": out}

def send_reply_email(reply_id, user_id, body_override=None):
    import smtplib
    from email.message import EmailMessage
    from datetime import datetime, timezone
    ensure_reply_composer_schema()

    with db() as c:
        r = c.execute("SELECT * FROM replies WHERE id=? AND user_id=?", (reply_id, user_id)).fetchone()
        if not r:
            return {"ok": False, "error": "Reply not found"}
        to_email = (r["from_email"] or "").strip().lower()
        if not to_email:
            return {"ok": False, "error": "Missing recipient email"}
        sup = c.execute("SELECT 1 FROM suppressions WHERE lower(email)=?", (to_email,)).fetchone()
        if sup or (r["classification"] or "") == "unsubscribe":
            return {"ok": False, "error": f"Skipped suppressed email: {to_email}"}
        if r["replied_at"]:
            return {"ok": False, "error": "Already replied"}

    body = (body_override if body_override is not None else (r["draft_reply"] or "")).strip()
    if not body:
        return {"ok": False, "error": "Draft reply is empty"}

    subj = (r["subject"] or "Following up").strip()
    if not subj.lower().startswith("re:"):
        subj = f"Re: {subj}"

    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = os.environ.get("SMTP_USER", "").strip()
    pw = os.environ.get("SMTP_PASS", "").strip()
    sender = os.environ.get("SMTP_FROM", user)

    if not user or not pw:
        return {"ok": False, "error": "SMTP credentials missing in .env"}

    msg = EmailMessage()
    msg["Subject"] = subj
    msg["From"] = sender
    msg["To"] = to_email
    msg_id = (r["msg_id"] or "").strip()
    if msg_id.startswith("<"):
        msg["In-Reply-To"] = msg_id
        msg["References"] = msg_id
    msg.set_content(body)

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=60) as s:
            s.login(user, pw)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=60) as s:
            s.starttls()
            s.login(user, pw)
            s.send_message(msg)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with db() as c:
        c.execute(
            "UPDATE replies SET replied_at=?, reply_sent_body=?, draft_reply=? WHERE id=? AND user_id=?",
            (now, body, body, reply_id, user_id)
        )
    return {"ok": True, "id": reply_id, "to": to_email, "subject": subj, "replied_at": now}



def run_day5_followups(user_id, days=5, limit=25):
    """Send 1 friendly Day-5 nudge to silent leads not in replies or suppressions."""
    import smtplib
    from email.message import EmailMessage
    from datetime import datetime, timedelta, timezone
    ensure_reply_composer_schema()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with db() as c:
        rows = c.execute(
            """SELECT DISTINCT to_email, subject FROM sends
               WHERE user_id=? AND status='sent' AND created_at <= ?
               LIMIT ?""",
            (user_id, cutoff, limit)
        ).fetchall()
        suppressed_set = {r["email"].lower() for r in c.execute("SELECT email FROM suppressions").fetchall()}
        replied_set = {(r["from_email"] or "").lower() for r in c.execute("SELECT from_email FROM replies WHERE user_id=?", (user_id,)).fetchall()}
        nudged_set = {r["to_email"].lower() for r in c.execute("SELECT to_email FROM sends WHERE user_id=? AND channel='followup'", (user_id,)).fetchall()}

    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = os.environ.get("SMTP_USER", "").strip()
    pw = os.environ.get("SMTP_PASS", "").strip()
    sender = os.environ.get("SMTP_FROM", user)
    sender_name = sender.split("<")[0].strip() if "<" in sender else "Team"
    if not user or not pw:
        return {"ok": False, "error": "SMTP credentials missing", "sent": 0}

    sent = 0
    for r in rows:
        to_em = (r["to_email"] or "").lower().strip()
        if not to_em or to_em in suppressed_set or to_em in replied_set or to_em in nudged_set:
            continue
        subj = r["subject"] or "Quick follow-up"
        if not subj.lower().startswith("re:"):
            subj = f"Re: {subj}"
        body = (
            f"Hi there,\n\n"
            f"Just bumping this to the top of your inbox in case my last note got buried.\n"
            f"Happy to share a quick sample or answer any questions — no pressure either way.\n\n"
            f"Best,\n{sender_name}\n\n—\n"
            f"Unsubscribe: reply 'unsubscribe' and I won't follow up again."
        )
        try:
            msg = EmailMessage()
            msg["Subject"] = subj
            msg["From"] = sender
            msg["To"] = to_em
            msg.set_content(body)
            if port == 465:
                with smtplib.SMTP_SSL(host, port, timeout=60) as s:
                    s.login(user, pw)
                    s.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=60) as s:
                    s.starttls()
                    s.login(user, pw)
                    s.send_message(msg)
            with db() as c:
                c.execute(
                    "INSERT INTO sends (user_id, to_email, subject, body, channel, status) VALUES (?,?,?,?,?,?)",
                    (user_id, to_em, subj, body, "followup", "sent")
                )
            sent += 1
        except Exception:
            pass
    return {"ok": True, "sent": sent, "eligible_checked": len(rows)}

if __name__ == "__main__":
    ensure_reply_schema()
    threading.Thread(target=_reply_watcher_loop, daemon=True).start()
    init_db()
    print(f"OpenGTM running at http://localhost:{PORT}  (free credits/user={FREE_CREDITS}, paystack={'set' if PAYSTACK_SECRET else 'demo'})"
          f"\nSMTP accounts configured: {len(_smtp_accounts)}")
    from http.server import ThreadingHTTPServer
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()