"""HarkPro-grade per-lead website audit, Serper keyword/competitor research,
and single-shot grounded email drafting for OpenGTM.
"""
import datetime
import json
import mimetypes
import os
import re
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path

DB_PATH = os.environ.get("OPENGTM_DB", "data/opengtm.db")
ATTACH_DIR = Path("data/attachments")

SKIP_COMP_DOMAINS = {
    "tripadvisor.com", "viator.com", "getyourguide.com", "expedia.com",
    "booking.com", "airbnb.com", "yelp.com", "facebook.com", "instagram.com",
    "linkedin.com", "twitter.com", "x.com", "youtube.com", "tiktok.com",
    "pinterest.com", "reddit.com", "wikipedia.org", "medium.com", "quora.com",
    "amazon.com", "apple.com", "google.com", "maps.google.com", "gov.gh",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_harkpro_schema():
    ATTACH_DIR.mkdir(parents=True, exist_ok=True)
    with _db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS campaign_vault (
            user_id INTEGER PRIMARY KEY,
            offer_name TEXT DEFAULT '',
            offer_summary TEXT DEFAULT '',
            pricing TEXT DEFAULT '',
            proof_points TEXT DEFAULT '',
            offer_url TEXT DEFAULT '',
            booking_link TEXT DEFAULT '',
            cta_line TEXT DEFAULT 'Either way, happy to send the keyword list on its own.',
            signature TEXT DEFAULT '',
            niche_hint TEXT DEFAULT '',
            gap_mode TEXT DEFAULT 'missing_blog',
            attachments_json TEXT DEFAULT '[]',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS research_drafts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            to_email TEXT NOT NULL,
            company TEXT DEFAULT '',
            domain TEXT DEFAULT '',
            has_blog INTEGER DEFAULT 0,
            blog_evidence TEXT DEFAULT '',
            fit_score INTEGER DEFAULT 0,
            site_summary TEXT DEFAULT '',
            keywords_json TEXT DEFAULT '[]',
            competitors_json TEXT DEFAULT '[]',
            subject TEXT DEFAULT '',
            body TEXT DEFAULT '',
            attachments_json TEXT DEFAULT '[]',
            status TEXT DEFAULT 'pending',
            error_msg TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            sent_at TEXT DEFAULT ''
        )""")


def get_vault(user_id):
    ensure_harkpro_schema()
    with _db() as c:
        r = c.execute("SELECT * FROM campaign_vault WHERE user_id=?", (user_id,)).fetchone()
    if not r:
        return {
            "offer_name": "", "offer_summary": "", "pricing": "",
            "proof_points": "", "offer_url": "", "booking_link": "",
            "cta_line": "Either way, happy to send the keyword list on its own.",
            "signature": "", "niche_hint": "", "gap_mode": "missing_blog",
            "attachments": [],
        }
    out = dict(r)
    try:
        out["attachments"] = json.loads(out.pop("attachments_json") or "[]")
    except Exception:
        out["attachments"] = []
    return out


def save_vault(user_id, data):
    ensure_harkpro_schema()
    atts = data.get("attachments", [])
    if isinstance(atts, str):
        atts = [a.strip() for a in atts.splitlines() if a.strip()]
    atts_json = json.dumps([str(a).strip() for a in atts if str(a).strip()])
    vals = (
        user_id,
        str(data.get("offer_name", "")).strip(),
        str(data.get("offer_summary", "")).strip(),
        str(data.get("pricing", "")).strip(),
        str(data.get("proof_points", "")).strip(),
        str(data.get("offer_url", "")).strip(),
        str(data.get("booking_link", "")).strip(),
        str(data.get("cta_line", "Either way, happy to send the keyword list on its own.")).strip(),
        str(data.get("signature", "")).strip(),
        str(data.get("niche_hint", "")).strip(),
        str(data.get("gap_mode", "missing_blog")).strip(),
        atts_json,
    )
    with _db() as c:
        c.execute("""INSERT INTO campaign_vault (
            user_id, offer_name, offer_summary, pricing, proof_points, offer_url,
            booking_link, cta_line, signature, niche_hint, gap_mode, attachments_json
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
            offer_name=excluded.offer_name,
            offer_summary=excluded.offer_summary,
            pricing=excluded.pricing,
            proof_points=excluded.proof_points,
            offer_url=excluded.offer_url,
            booking_link=excluded.booking_link,
            cta_line=excluded.cta_line,
            signature=excluded.signature,
            niche_hint=excluded.niche_hint,
            gap_mode=excluded.gap_mode,
            attachments_json=excluded.attachments_json,
            updated_at=CURRENT_TIMESTAMP""", vals)
    return get_vault(user_id)


def _fetch_url(url, timeout=10, max_bytes=250_000):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        final_url = resp.geturl()
        raw = resp.read(max_bytes)
    text = raw.decode("utf-8", errors="ignore")
    return final_url, ctype, text


def _clean_html(html):
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html, flags=re.S | re.I)
    title = re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else ""
    desc_m = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
        html, flags=re.S | re.I
    )
    if not desc_m:
        desc_m = re.search(
            r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\'](.*?)["\']',
            html, flags=re.S | re.I
        )
    desc = re.sub(r"\s+", " ", desc_m.group(1)).strip() if desc_m else ""
    headings = re.findall(r"<h[12][^>]*>(.*?)</h[12]>", html, flags=re.S | re.I)
    clean_heads = []
    for h in headings:
        t = re.sub(r"<[^>]+>", " ", h)
        t = re.sub(r"\s+", " ", t).strip()
        if 3 <= len(t) <= 120 and t not in clean_heads:
            clean_heads.append(t)
        if len(clean_heads) >= 8:
            break
    body = re.sub(r"<(script|style|noscript|svg|nav|header|footer)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    body = re.sub(r"&nbsp;", " ", body)
    body = re.sub(r"&amp;", "&", body)
    body = re.sub(r"\s+", " ", body).strip()
    words = body.split()
    trimmed = " ".join(words[:750])
    return title, desc, clean_heads, trimmed


def _bare_domain(url):
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""



def _detect_latest_date(text):
    today = datetime.date.today()
    dates = []
    for m in re.findall(r"(202\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])", text or ""):
        try:
            dt = datetime.date(int(m[0]), int(m[1]), int(m[2]))
            if dt <= today:
                dates.append(dt)
        except Exception:
            continue
    return max(dates) if dates else None


def suggest_icps(vault, llm_fn, extract_json_fn):
    offer_url = (vault.get("offer_url") or "").strip()
    site_snippet = ""
    if offer_url and not (vault.get("offer_summary") and vault.get("proof_points")):
        info = inspect_site(offer_url)
        if info.get("ok"):
            site_snippet = f"SITE TITLE: {info.get('title')}\nSITE DESC: {info.get('description')}\nEXCERPT: {info.get('text_excerpt','')[:900]}"
    prompt = (
        "You are a B2B go-to-market strategist.\n"
        "Based on the sender's offer, proof points, and website below, suggest EXACTLY 4 specific, high-intent buyer ICPs most likely to buy right now.\n"
        "Anchor first to any proof case-study niche, then add 3 adjacent profitable niches.\n"
        "Return STRICT JSON array of 4 objects ONLY with keys: label (the BUYER business type only, e.g. 'Tour Operators Ghana', 2-4 words), query (Google search phrase to find THOSE BUYER businesses directly, e.g. 'Ghana tour operator packages' — NEVER include the sender service words like SEO, blog writing, marketing, or copywriting!), why (1 short sentence).\n\n"
        f"OFFER: {vault.get('offer_name','')}\nSUMMARY: {vault.get('offer_summary','')}\n"
        f"PRICING: {vault.get('pricing','')}\nPROOF: {vault.get('proof_points','')}\n{site_snippet}\n"
    )
    parsed = None
    for _attempt in range(2):
        raw = llm_fn(prompt)
        if not raw:
            continue
        s = re.sub(r"^```(?:json)?\s*", "", raw.strip(), flags=re.I)
        s = re.sub(r"\s*```$", "", s)
        m = re.search(r"\[.*\]", s, flags=re.S)
        if m:
            try:
                parsed = json.loads(m.group(0))
                break
            except Exception:
                pass
        parsed = extract_json_fn(s)
        if isinstance(parsed, dict) and "icps" in parsed:
            parsed = parsed["icps"]
        if isinstance(parsed, list):
            break
    if not isinstance(parsed, list):
        return []
    return [
        {
            "label": str(i.get("label")).strip(),
            "query": str(i.get("query") or i.get("label")).strip(),
            "why": str(i.get("why") or "").strip(),
        }
        for i in parsed[:4] if isinstance(i, dict) and i.get("label")
    ]


def inspect_site(domain):
    """Zero-token deep site inspection + deterministic blog gap check."""
    d = _bare_domain(domain if "://" in domain else f"https://{domain}")
    if not d:
        return {"ok": False, "domain": domain, "error": "invalid_domain"}
    html = ""
    base = ""
    for scheme in ("https", "http"):
        try:
            final_url, ctype, text = _fetch_url(f"{scheme}://{d}/", timeout=10)
            if "html" in ctype or "<html" in text.lower() or "<body" in text.lower():
                html = text
                p = urllib.parse.urlparse(final_url)
                base = f"{p.scheme}://{p.netloc}"
                break
        except Exception:
            continue
    if not html:
        return {"ok": False, "domain": d, "error": "unreachable"}

    title, desc, headings, trimmed = _clean_html(html)
    has_blog = False
    blog_evidence = ""

    # 1) Check links on homepage for blog/journal/articles/news
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', html, flags=re.I)
    for h in hrefs:
        hl = h.lower()
        if any(k in hl for k in ("/blog", "/journal", "/articles", "/news", "/insights")):
            if hl.startswith("/") or d in hl:
                has_blog = True
                blog_evidence = f"homepage_link:{h[:80]}"
                break

    # 2) Probe common blog paths if not obvious from homepage
    if not has_blog:
        for path in ("/blog/", "/articles/", "/journal/", "/news/"):
            try:
                final_url, ctype, text = _fetch_url(base + path, timeout=6, max_bytes=80_000)
                tl = text.lower()
                if "html" in ctype and "404" not in tl[:1500] and "page not found" not in tl[:2000]:
                    if len(text) > 3500:
                        has_blog = True
                        blog_evidence = f"path_ok:{path}"
                        break
            except Exception:
                continue

    # 3) Check sitemap.xml lightly
    if not has_blog:
        try:
            _, _, sm = _fetch_url(base + "/sitemap.xml", timeout=6, max_bytes=120_000)
            if re.search(r"/(blog|articles|journal|posts)/", sm, flags=re.I):
                has_blog = True
                blog_evidence = "sitemap_match"
        except Exception:
            pass

    blog_status = "missing"
    blog_latest = ""
    if has_blog:
        latest_dt = _detect_latest_date(html)
        if not latest_dt:
            try:
                _, _, sm2 = _fetch_url(base + "/sitemap.xml", timeout=6, max_bytes=120_000)
                latest_dt = _detect_latest_date(sm2)
            except Exception:
                pass
        if latest_dt:
            blog_latest = latest_dt.isoformat()
            blog_status = "stale" if (datetime.date.today() - latest_dt).days > 90 else "active"
        else:
            blog_status = "stale"
    return {
        "ok": True,
        "domain": d,
        "url": base,
        "title": title,
        "description": desc,
        "headings": headings,
        "text_excerpt": trimmed,
        "has_blog": has_blog,
        "blog_status": blog_status,
        "blog_latest_date": blog_latest,
        "blog_evidence": blog_evidence,
    }


def serper_search(query, serper_keys, num=8):
    """Single compact Serper call returning organic, relatedSearches, and peopleAlsoAsk."""
    for key in serper_keys:
        if not key:
            continue
        payload = json.dumps({"q": query, "num": num}).encode("utf-8")
        req = urllib.request.Request(
            "https://google.serper.dev/search",
            data=payload,
            headers={"X-API-KEY": key, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                return json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception as e:
            print(f"[harkpro serper] key error: {e}")
            continue
    return {}


def research_keywords_and_competitors(site_info, niche_hint, serper_keys):
    """Run 1 targeted Serper query to find real buyer searches + real ranking competitors."""
    target_dom = site_info.get("domain", "")
    seed = (niche_hint or "").strip()
    if not seed:
        title = site_info.get("title", "")
        seed = re.split(r"[\|\-–—:]", title)[0].strip()
    if not seed:
        seed = target_dom.split(".")[0]

    query = seed[:90]
    data = serper_search(query, serper_keys, num=10)
    competitors = []
    seen = {target_dom}
    for item in data.get("organic", []):
        link = item.get("link", "")
        dom = _bare_domain(link)
        name = (item.get("title") or "").split("|")[0].split(" - ")[0].strip()
        if not dom or dom in seen:
            continue
        if any(dom == sd or dom.endswith("." + sd) for sd in SKIP_COMP_DOMAINS):
            continue
        seen.add(dom)
        competitors.append({"name": name[:50] or dom, "domain": dom})
        if len(competitors) >= 3:
            break

    BAD_KW = (" age", " map", " wikipedia", " pdf", " salary", " job", " career", " weather")
    GOOD_KW = ("tour", "trip", "itinerary", "cost", "price", "festival", "best", "guide", "from ", "travel", "package", "visit", "vacation", "heritage", "cultural", "history")
    candidates = [((rs.get("query") or "").strip()) for rs in data.get("relatedSearches", [])]
    candidates += [((paa.get("question") or "").strip()) for paa in data.get("peopleAlsoAsk", [])]
    # Clean & prefer buyer-intent phrases
    keywords = []
    for q in candidates:
        ql = q.lower()
        if not q or len(q) < 10 or any(b in ql for b in BAD_KW):
            continue
        if q.lower() in [k.lower() for k in keywords]:
            continue
        if any(g in ql for g in GOOD_KW):
            keywords.append(q)
        if len(keywords) >= 3:
            break
    if len(keywords) < 3:
        for q in candidates:
            ql = q.lower()
            if not q or len(q) < 10 or any(b in ql for b in BAD_KW):
                continue
            if q.lower() not in [k.lower() for k in keywords]:
                keywords.append(q)
            if len(keywords) >= 3:
                break
    return {"query_used": query, "keywords": keywords, "competitors": competitors}



BAD_COMPANY_NAMES = {
    "contact us", "contact", "our team", "about us", "about", "home",
    "privacy policy", "terms", "stay connected", "welcome", "support",
}


def clean_company_name(raw_name, domain):
    name = (raw_name or "").strip()
    dom_base = (domain or "").split(".")[0].replace("-", " ").title()
    if not name or name.lower() in BAD_COMPANY_NAMES or len(name) < 2:
        return dom_base or "there"
    return name


def parse_draft_json(raw, fallback_subject="Quick question"):
    """Bulletproof parser that NEVER returns raw JSON braces in email body."""
    s = (raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    # 1) Direct JSON load
    m = re.search(r"\{.*\}", s, flags=re.S)
    if m:
        chunk = m.group(0)
        try:
            obj = json.loads(chunk)
            if isinstance(obj, dict) and obj.get("body"):
                return {
                    "subject": str(obj.get("subject") or fallback_subject).strip(),
                    "body": str(obj.get("body")).replace("\\n", "\n").strip(),
                }
        except Exception:
            pass
        # 2) Regex salvage for subject & body when newlines are unescaped
        sm = re.search(r'"subject"\s*:\s*"((?:[^"\\]|\\.)*)"', chunk, flags=re.S)
        bm = re.search(r'"body"\s*:\s*"((?:[^"\\]|\\.)*)"', chunk, flags=re.S)
        if bm:
            subj = sm.group(1).replace('\\"', '"').replace("\\n", " ").strip() if sm else fallback_subject
            body = bm.group(1).replace('\\"', '"').replace("\\n", "\n").replace("\\t", " ").strip()
            return {"subject": subj, "body": body}
    return None


def build_draft_prompt(company, to_email, vault, site_info, kw_info):
    comp_lines = [f"- {c['name']} ({c['domain']})" for c in kw_info.get("competitors", [])]
    kw_lines = [f"- \"{k}\"" for k in kw_info.get("keywords", [])]
    bstat = site_info.get("blog_status") or ("active" if site_info.get("has_blog") else "missing")
    if bstat == "missing":
        gap_line = "Site check result: NO blog/articles/journal section detected. Angle: highlight that they have no blog to capture these buyer searches."
    elif bstat == "stale":
        ld = site_info.get("blog_latest_date") or "no recent date visible"
        gap_line = f"Site check result: Blog exists ({site_info.get('blog_evidence')}), but appears STALE (latest: {ld}). Do NOT say they have no blog; pitch refreshing & publishing consistently."
    else:
        gap_line = f"Site check result: Active blog detected ({site_info.get('blog_evidence')}, latest: {site_info.get('blog_latest_date')}). Focus on the sender's specific offer gap without claiming they lack a blog."
    headings_txt = "; ".join(site_info.get("headings", [])[:6])
    return (
        "You are writing a high-converting, human, zero-fluff B2B cold email modeled on a proven winner.\n"
        "RULES (STRICT):\n"
        "1. Use ONLY the verified facts below. NEVER invent prices, stats, competitor names, keywords, or blog claims.\n"
        "2. Start the body with \"Hi <Company Name> team,\" and name ONE specific real offering, trip, product, or detail found on their website.\n"
        "3. List up to 3 exact search phrases from REAL KEYWORDS as a short bullet list (prefix each with - ) and mention the REAL COMPETITORS currently ranking (only if provided).\n"
        "3b. Write a natural, calm curiosity subject line (e.g. \"3 searches your April 2027 tours could show up for\") — avoid hype words like Boost, Skyrocket, or Unlock.\n"
        "4. State the verified gap accurately.\n"
        "5. Include the sender's proof points, offer summary, exact pricing, and offer URL ONLY from the Campaign Vault.\n"
        "6. End with the exact low-friction CTA line and sender signature. Keep it concise (160-230 words), warm, direct, zero buzzwords.\n"
        "7. Return STRICT JSON ONLY with keys \"subject\" and \"body\" (plain text with newlines).\n\n"
        f"PROSPECT: {company} ({site_info.get('domain')}) | Email: {to_email}\n"
        f"TITLE: {site_info.get('title')}\n"
        f"DESCRIPTION: {site_info.get('description')}\n"
        f"HEADINGS: {headings_txt}\n"
        f"EXCERPT: {site_info.get('text_excerpt', '')[:1600]}\n"
        f"{gap_line}\n\n"
        "REAL KEYWORDS (from live Google search):\n" + ("\n".join(kw_lines) if kw_lines else "(none found)") + "\n\n"
        "REAL COMPETITORS (currently ranking):\n" + ("\n".join(comp_lines) if comp_lines else "(none found)") + "\n\n"
        "CAMPAIGN VAULT (source of truth):\n"
        f"Offer name: {vault.get('offer_name')}\n"
        f"Offer summary: {vault.get('offer_summary')}\n"
        f"Pricing: {vault.get('pricing')}\n"
        f"Proof points: {vault.get('proof_points')}\n"
        f"Offer URL: {vault.get('offer_url')}\n"
        f"Booking link: {vault.get('booking_link')}\n"
        f"CTA line: {vault.get('cta_line')}\n"
        f"Signature:\n{vault.get('signature')}\n"
    )
