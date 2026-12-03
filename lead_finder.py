#!/usr/bin/env python3
"""Global public-source prospect research. No login scraping, paid APIs, or email sending."""
from __future__ import annotations

import csv
import html
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse, parse_qs, unquote

import feedparser
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LEADS_FILE = DATA_DIR / "leads.csv"
DRAFTS_FILE = DATA_DIR / "email_drafts.csv"
STATE_FILE = DATA_DIR / "search_history.json"
TARGET = max(1, int(os.getenv("MAX_LEADS", "50")))
MAX_RUNTIME_MINUTES = max(5, min(60, int(os.getenv("MAX_RUNTIME_MINUTES", "60"))))
REQUEST_TIMEOUT = 10
PAUSE_SECONDS = float(os.getenv("REQUEST_PAUSE_SECONDS", "1.0"))
USER_AGENT = "Mozilla/5.0 (compatible; PublicProspectResearch/1.0; +https://github.com/)"

# Target mix for a 50-lead run: UK 15, USA 15, India 20.
COUNTRIES = {
    "UK": {"label": "United Kingdom", "query": '("DTC brand" OR ecommerce OR "online store") (UK OR Britain OR "United Kingdom")', "quota": 15},
    "USA": {"label": "United States", "query": '("DTC brand" OR ecommerce OR "online store") (USA OR "United States")', "quota": 15},
    "India": {"label": "India", "query": '(D2C OR ecommerce OR "online store") (India OR Indian brand)', "quota": 20},
}
CATEGORIES = {
    "D2C brand": '(D2C OR "direct to consumer" OR "direct-to-consumer") brand',
    "E-commerce store": '(ecommerce OR Shopify OR "online store") brand products',
    "Fashion & apparel": '(fashion OR apparel OR clothing OR accessories) ecommerce brand',
    "Beauty & personal care": '(beauty OR skincare OR cosmetics OR personal care) ecommerce brand',
    "Home & lifestyle": '("home decor" OR furniture OR homeware OR lifestyle) ecommerce brand',
    "Food & beverage": '(food OR beverage OR snacks OR coffee) ecommerce brand',
}
# Publicly indexed social/advertising pages are used as discovery/evidence only.
PLATFORM_QUERIES = [
    'site:instagram.com (brand OR shop) (D2C OR ecommerce OR Shopify)',
    'site:linkedin.com/company (ecommerce OR D2C OR "online education")',
    'site:facebook.com/ads/library (brand OR shop OR ecommerce)',
    'site:facebook.com ("Shop Now" OR ecommerce brand)',
    'site:producthunt.com (commerce OR shopping OR education)',
]
BLOCKED_DOMAINS = {
    "google.com", "news.google.com", "bing.com", "microsoft.com", "duckduckgo.com",
    "youtube.com", "facebook.com", "instagram.com", "linkedin.com", "tiktok.com",
    "x.com", "twitter.com", "reddit.com", "wikipedia.org", "amazon.com", "ebay.com",
    "techcrunch.com", "businesswire.com", "prnewswire.com", "forbes.com", "reuters.com",
    "bloomberg.com", "theguardian.com", "bbc.com", "cnbc.com", "wsj.com", "nytimes.com",
    "medium.com", "producthunt.com", "crunchbase.com",
}
COMMERCE_TERMS = (
    "shop", "store", "cart", "product", "shipping", "returns", "collection", "checkout",
    "subscribe", "buy now", "add to cart", "ecommerce", "e-commerce", "shopify",
    "direct to consumer", "direct-to-consumer", "d2c", "price", "delivery",
)
CONTACT_PATHS = ("/contact", "/contact-us", "/pages/contact", "/pages/contact-us", "/about", "/about-us", "/pages/about-us")

session = requests.Session()
session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.8"})


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normal_domain(value: str) -> str | None:
    try:
        parsed = urlparse(value if "://" in value else "https://" + value)
        host = (parsed.hostname or "").lower().strip(".")
        if host.startswith("www."):
            host = host[4:]
        if not host or "." not in host or any(host == d or host.endswith("." + d) for d in BLOCKED_DOMAINS):
            return None
        if re.search(r"\.(pdf|jpg|jpeg|png|gif|webp|zip)$", host):
            return None
        return host
    except Exception:
        return None


def fetch(url: str):
    try:
        r = session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        if r.status_code >= 400:
            return None
        ctype = r.headers.get("content-type", "").lower()
        if "html" not in ctype and "xml" not in ctype and "text/plain" not in ctype:
            return None
        return r
    except requests.RequestException:
        return None


def unwrap_search_url(url: str) -> str:
    p = urlparse(url)
    qs = parse_qs(p.query)
    for key in ("uddg", "url", "u"):
        if key in qs and qs[key]:
            candidate = unquote(qs[key][0])
            if candidate.startswith("http"):
                return candidate
    return url


def parse_html_search(query: str) -> list[dict]:
    """DuckDuckGo's public HTML results; may be unavailable or challenge-protected."""
    url = "https://html.duckduckgo.com/html/?q=" + quote_plus(query)
    r = fetch(url)
    if not r:
        return []
    soup = BeautifulSoup(r.text, "html.parser")
    found = []
    for a in soup.select("a.result__a"):
        href = unwrap_search_url(urljoin(r.url, html.unescape(a.get("href", ""))))
        domain = normal_domain(href)
        title = " ".join(a.get_text(" ", strip=True).split())
        parent = a.find_parent(class_=re.compile("result")) or a.parent
        snippet = " ".join(parent.get_text(" ", strip=True).split())[:600] if parent else ""
        if domain and title:
            found.append({"domain": domain, "url": href, "title": title, "snippet": snippet, "source": "DuckDuckGo public search"})
    return found[:20]


def parse_bing_news(query: str) -> list[dict]:
    url = "https://www.bing.com/news/search?q=" + quote_plus(query) + "&format=rss"
    try:
        response = fetch(url)
        feed = feedparser.parse(response.content) if response else None
    except Exception:
        return []
    if feed is None:
        return []
    found = []
    for e in feed.entries[:20]:
        link = e.get("link", "")
        if not link:
            continue
        link = unwrap_search_url(link)
        domain = normal_domain(link)
        # Bing News sometimes wraps the publisher URL behind an apiclick redirect.
        if not domain:
            try:
                resolved = session.get(link, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                domain = normal_domain(resolved.url)
                link = resolved.url
            except requests.RequestException:
                domain = None
        found.append({"domain": domain, "url": link, "title": e.get("title", ""), "snippet": e.get("summary", "")[:600], "source": "Bing News RSS"})
    return [x for x in found if x["domain"]]


def parse_google_news(query: str, country: str) -> list[dict]:
    params = {"UK": ("en-GB", "GB", "GB:en"), "USA": ("en-US", "US", "US:en"), "India": ("en-IN", "IN", "IN:en")}[country]
    hl, gl, ceid = params
    url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl={hl}&gl={gl}&ceid={ceid}"
    try:
        response = fetch(url)
        feed = feedparser.parse(response.content) if response else None
    except Exception:
        return []
    if feed is None:
        return []
    out = []
    for e in feed.entries[:20]:
        link = e.get("link", "")
        if link:
            out.append({"domain": None, "url": link, "title": e.get("title", ""), "snippet": e.get("summary", "")[:600], "source": "Google News RSS"})
    return out


def article_company_domains(article_url: str) -> list[dict]:
    r = fetch(article_url)
    if not r:
        return []
    soup = BeautifulSoup(r.text, "html.parser")
    publisher = normal_domain(r.url)
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = urljoin(r.url, html.unescape(a["href"]))
        domain = normal_domain(href)
        if not domain or domain == publisher or domain in seen:
            continue
        anchor = " ".join(a.get_text(" ", strip=True).lower().split())
        if anchor and any(w in anchor for w in ("official website", "visit website", "brand", "company", "shop", "store", "website", "online")):
            seen.add(domain)
            out.append({"domain": domain, "url": href, "title": anchor[:180], "snippet": "Link found on a public news article", "source": "Company link in news article"})
    return out[:8]


def search_one(query: str, country: str) -> list[dict]:
    results = []
    results.extend(parse_html_search(query))
    results.extend(parse_bing_news(query))
    news = parse_google_news(query, country)
    results.extend(news)
    # Follow public news article links to find official company domains.
    for item in news[:5]:
        results.extend(article_company_domains(item["url"]))
        time.sleep(PAUSE_SECONDS)
    # Deduplicate this query's candidates.
    unique, seen = [], set()
    for item in results:
        domain = item.get("domain") or normal_domain(item.get("url", ""))
        if not domain or domain in seen:
            continue
        seen.add(domain)
        item["domain"] = domain
        unique.append(item)
    return unique


def page_text(url: str):
    r = fetch(url)
    if not r:
        return "", [], "", ""
    soup = BeautifulSoup(r.text, "html.parser")
    raw = r.text[:500000]
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())[:50000]
    emails = sorted(set(re.findall(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", raw, flags=re.I)))
    emails = [e for e in emails if not any(x in e.lower() for x in ("example.com", "domain.com", "wixpress.com", "sentry.io", ".png", ".jpg"))]
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    return text, emails[:15], r.url, (title + " " + raw[:120000])


def choose_public_email(emails: list[str], domain: str) -> str:
    """Prefer business-facing inboxes; avoid support/privacy inboxes as marketing contacts."""
    blocked = ("noreply", "no-reply", "support@", "help@", "privacy@", "legal@", "abuse@", "webmaster@")
    usable = [e.strip() for e in emails if "@" in e and not e.lower().startswith(blocked)]
    for prefix in ("marketing@", "partnerships@", "growth@", "sales@", "hello@", "contact@", "info@"):
        match = next((e for e in usable if e.lower().startswith(prefix)), None)
        if match:
            return match
    return next((e for e in usable if e.lower().endswith("@" + domain.lower())), usable[0] if usable else "")


def extract_public_phone(raw: str) -> str:
    """Extract one plausible publicly displayed phone number from official site HTML."""
    candidates = re.findall(r"(?:tel:)?(\+?\d[\d\s().-]{7,}\d)", raw, flags=re.I)
    for candidate in candidates:
        digits = re.sub(r"\D", "", candidate)
        if 9 <= len(digits) <= 15:
            return candidate.strip()
    return ""


def detect_shopify(raw: str, text: str) -> tuple[bool, str]:
    low = (raw + " " + text).lower()
    indicators = [
        ("cdn.shopify.com" in low, "Shopify CDN reference"),
        ("shopify.theme" in low, "Shopify theme reference"),
        ("myshopify.com" in low, "myshopify domain reference"),
        ("/cart.js" in low or "/products.json" in low, "Shopify storefront endpoint"),
        ("shopify-payment-button" in low or "shopify-section" in low, "Shopify storefront markup"),
    ]
    hits = [label for ok, label in indicators if ok]
    return bool(hits), "; ".join(hits)


def category_for(text: str) -> str:
    low = text.lower()
    if any(x in low for x in ("online course", "online learning", "course platform", "enrol", "enroll", "edtech")):
        return "Online education"
    if any(x in low for x in ("furniture", "home decor", "homeware", "interior", "lighting", "bedding")):
        return "Home & lifestyle"
    if any(x in low for x in ("skincare", "cosmetics", "beauty", "personal care")):
        return "Beauty & personal care"
    if any(x in low for x in ("fashion", "apparel", "clothing", "accessories")):
        return "Fashion & apparel"
    if any(x in low for x in ("food", "beverage", "snacks", "coffee")):
        return "Food & beverage"
    if any(x in low for x in ("direct-to-consumer", "direct to consumer", "d2c")):
        return "D2C brand"
    return "E-commerce store"


def country_evidence(domain: str, text: str, target_country: str) -> tuple[str, str]:
    low = text.lower()
    evidence = []
    if domain.endswith(".uk") or domain.endswith(".co.uk"):
        evidence.append("UK domain")
    if domain.endswith(".in") or domain.endswith(".co.in"):
        evidence.append("India domain")
    if any(x in low for x in ("united kingdom", "registered in england", "registered in scotland", "london, uk", "manchester, uk")):
        evidence.append("UK location text")
    if any(x in low for x in ("united states", "usa", "new york, ny", "california, usa", "delaware, usa")):
        evidence.append("US location text")
    if any(x in low for x in ("india", "gstin", "mumbai, india", "delhi, india", "bengaluru, india")):
        evidence.append("India location text")
    # Search query country is not proof of company location.
    return target_country, "; ".join(evidence) if evidence else "Search-target country only; verify manually"


def marketing_signals(text: str, source_text: str) -> tuple[list[str], int]:
    low = (text + " " + source_text).lower()
    signals, score = [], 0
    rules = [
        (("meta ads library", "facebook.com/ads/library", "instagram.com"), "Public social/advertising reference", 8),
        (("we are hiring", "paid social", "performance marketer", "growth marketer", "media buyer"), "Marketing/growth hiring or role signal", 18),
        (("launching", "new collection", "new product", "now available", "product launch"), "Recent product/launch language", 10),
        (("subscribe", "newsletter", "discount code", "first order"), "Customer acquisition/conversion offer", 7),
        (("free shipping", "bundle", "sale", "limited offer"), "Promotional commerce signal", 5),
    ]
    for terms, label, points in rules:
        if any(t in low for t in terms):
            signals.append(label)
            score += points
    return signals, score


def inspect_company(candidate: dict, target_country: str):
    domain = candidate["domain"]
    text, emails, final_url, raw = page_text("https://" + domain)
    if not final_url:
        text, emails, final_url, raw = page_text("http://" + domain)
    if not final_url:
        return None
    contact_url = ""
    for path in CONTACT_PATHS:
        t, es, resolved, raw_contact = page_text(urljoin(final_url, path))
        if t:
            contact_url = resolved
            text += " " + t
            raw += " " + raw_contact
            emails = sorted(set(emails + es))[:15]
            break
    low = text.lower()
    commerce_hits = sum(1 for term in COMMERCE_TERMS if term in low)
    # Require meaningful commerce evidence, not just an article mention.
    product_schema = any(x in low for x in ("add to cart", "shop now", "buy now", "product details", "collection", "checkout"))
    if commerce_hits < 3 and not product_schema:
        return None
    shopify, shopify_evidence = detect_shopify(raw, text)
    category = category_for(text)
    signals, signal_score = marketing_signals(text, candidate.get("snippet", ""))
    public_email = choose_public_email(emails, domain)
    public_phone = extract_public_phone(raw)
    score = min(100, 25 + min(commerce_hits, 6) * 6 + (15 if public_email else 0) + (6 if public_phone else 0) + (8 if contact_url else 0) + (10 if shopify else 0) + signal_score)
    country, country_proof = country_evidence(domain, text, target_country)
    name = domain.split(".")[0].replace("-", " ").replace("_", " ").title()
    return {
        "business_name": name,
        "website": final_url,
        "country_target": country,
        "country_evidence": country_proof,
        "business_category": category,
        "shopify_detected": "Yes" if shopify else "Not detected",
        "shopify_evidence": shopify_evidence,
        "public_email": public_email,
        "public_phone": public_phone,
        "contact_page": contact_url,
        "commerce_signal_count": commerce_hits,
        "marketing_signals": "; ".join(signals),
        "qualification_score": score,
        "priority": "High" if score >= 75 else "Medium" if score >= 50 else "Low",
        "qualification_note": "Potential prospect based on public website signals; marketing need is not confirmed",
        "discovery_source": candidate.get("source", "Public search"),
        "discovery_url": candidate.get("url", ""),
        "discovered_at_utc": now_iso(),
        "review_status": "Needs manual verification",
    }


def make_email_draft(lead: dict) -> str:
    name = lead["business_name"]
    return (f"Subject: A quick idea for {name}'s customer acquisition\n\n"
            f"Hi {name} team,\n\nI came across your public website and wanted to ask whether "
            "improving customer acquisition or paid campaign performance is currently a priority.\n\n"
            "I can share a few practical observations about your public website and customer journey "
            "if useful. If this is not relevant, no worries—please let me know and I will not follow up.\n\n"
            "Regards,\n[Your name]\n[Your contact / portfolio]\n")


def read_domains() -> set[str]:
    if not LEADS_FILE.exists():
        return set()
    with LEADS_FILE.open(newline="", encoding="utf-8") as f:
        return {normal_domain(row.get("website", "")) for row in csv.DictReader(f) if row.get("website")}


def append_csv(path: Path, rows: list[dict], fields: list[str]):
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        if rows:
            writer.writerows(rows)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {"queries_completed": [], "source_failures": {}, "last_run_utc": None}


def save_state(state: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    deadline = start + MAX_RUNTIME_MINUTES * 60
    existing = read_domains()
    state = load_state()
    all_leads, drafts = [], []
    counts = {k: 0 for k in COUNTRIES}
    # Rotate countries without hard quotas that could block valid prospects.
    quotas = {k: TARGET for k in COUNTRIES}
    lead_fields = ["business_name", "website", "country_target", "country_evidence", "business_category", "shopify_detected", "shopify_evidence", "public_email", "public_phone", "contact_page", "commerce_signal_count", "marketing_signals", "qualification_score", "priority", "qualification_note", "discovery_source", "discovery_url", "discovered_at_utc", "review_status"]
    draft_fields = ["business_name", "email_to_review", "website", "email_draft", "approval"]
    query_cycle = 0
    while len(all_leads) < TARGET and time.monotonic() < deadline:
        made_progress = False
        for country, cdata in COUNTRIES.items():
            if len(all_leads) >= TARGET or time.monotonic() >= deadline:
                break
            if counts[country] >= quotas[country]:
                continue
            cat_names = list(CATEGORIES)
            category_name = cat_names[query_cycle % len(cat_names)]
            category_query = CATEGORIES[category_name]
            query = f'{category_query} {cdata["query"]}'
            if query_cycle % 2:
                query += " official website contact"
            if query_cycle % 3 == 2:
                query += " products shop online"
            key = f"{country}|{category_name}|{query_cycle % 6}"
            # Continue rotating query variants; don't permanently skip a query on a later run.
            candidates = search_one(query, country)
            state["queries_completed"] = (state.get("queries_completed", []) + [{"key": key, "at": now_iso(), "results": len(candidates)}])[-500:]
            state["total_searches"] = int(state.get("total_searches", 0)) + 1
            if not candidates:
                state.setdefault("source_failures", {})["search_cycle"] = state.get("source_failures", {}).get("search_cycle", 0) + 1
            for candidate in candidates:
                if len(all_leads) >= TARGET or counts[country] >= quotas[country] or time.monotonic() >= deadline:
                    break
                domain = candidate["domain"]
                if domain in existing:
                    continue
                existing.add(domain)
                lead = inspect_company(candidate, country)
                time.sleep(PAUSE_SECONDS)
                if not lead:
                    continue
                lead["business_category"] = category_name
                all_leads.append(lead)
                counts[country] += 1
                draft = {"business_name": lead["business_name"], "email_to_review": lead["public_email"], "website": lead["website"], "email_draft": make_email_draft(lead), "approval": "NOT SENT - review and personalize first"}
                drafts.append(draft)
                append_csv(LEADS_FILE, [lead], lead_fields)
                append_csv(DRAFTS_FILE, [draft], draft_fields)
                made_progress = True
            query_cycle += 1
            save_state(state)
            if time.monotonic() >= deadline:
                break
        # Once quotas are met or no progress, rotate broader platform-indexed searches.
        if len(all_leads) < TARGET and time.monotonic() < deadline:
            country = [c for c in COUNTRIES if counts[c] < quotas[c]]
            if country:
                c = country[query_cycle % len(country)]
                pquery = PLATFORM_QUERIES[query_cycle % len(PLATFORM_QUERIES)]
                broad = f'{pquery} {COUNTRIES[c]["query"]}'
                candidates = search_one(broad, c)
                state["queries_completed"] = (state.get("queries_completed", []) + [{"key": f"platform|{c}|{query_cycle}", "at": now_iso(), "results": len(candidates)}])[-500:]
                state["total_searches"] = int(state.get("total_searches", 0)) + 1
                for candidate in candidates:
                    if len(all_leads) >= TARGET or counts[c] >= quotas[c] or time.monotonic() >= deadline:
                        break
                    if candidate["domain"] in existing:
                        continue
                    existing.add(candidate["domain"])
                    lead = inspect_company(candidate, c)
                    time.sleep(PAUSE_SECONDS)
                    if lead:
                        all_leads.append(lead)
                        counts[c] += 1
                        draft = {"business_name": lead["business_name"], "email_to_review": lead["public_email"], "website": lead["website"], "email_draft": make_email_draft(lead), "approval": "NOT SENT - review and personalize first"}
                        drafts.append(draft)
                        append_csv(LEADS_FILE, [lead], lead_fields)
                        append_csv(DRAFTS_FILE, [draft], draft_fields)
                        made_progress = True
                query_cycle += 1
                save_state(state)
        # If no leads are found in a cycle, keep trying fresh query variants until the runtime budget.
        if not made_progress:
            time.sleep(min(5, PAUSE_SECONDS * 2))

    state["last_run_utc"] = now_iso()
    state["last_run_new_leads"] = len(all_leads)
    state["last_run_country_counts"] = counts
    state["last_run_target_quotas"] = quotas
    state["last_run_runtime_minutes"] = round((time.monotonic() - start) / 60, 2)
    save_state(state)
    print(f"New potential prospects found: {len(all_leads)} (target: {TARGET})")
    print("Country counts: " + json.dumps(counts))
    print("Country target quotas: " + json.dumps(quotas))
    print(f"Runtime minutes: {state['last_run_runtime_minutes']}")
    print(f"Saved: {LEADS_FILE}")
    print(f"Saved: {DRAFTS_FILE}")
    print(f"Saved: {STATE_FILE}")
    if len(all_leads) < TARGET:
        print("Target not reached within this run's runtime budget. No fake leads were added; the next scheduled run will continue discovering new prospects.")


if __name__ == "__main__":
    main()
