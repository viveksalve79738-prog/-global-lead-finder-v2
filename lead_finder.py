#!/usr/bin/env python3
"""Global public-source prospect research for UK/USA e-commerce brands.

No paid APIs, login scraping, private data collection, or email sending.
Search results are discovery hints only. A lead is not proof of marketing need.
"""
from __future__ import annotations

import csv
import html
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse, parse_qs, unquote

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LEADS_FILE = DATA_DIR / "leads.csv"
DRAFTS_FILE = DATA_DIR / "email_drafts.csv"
STATE_FILE = DATA_DIR / "search_history.json"

TARGET = max(1, int(os.getenv("MAX_LEADS", "20")))
MAX_RUNTIME_MINUTES = max(5, int(os.getenv("MAX_RUNTIME_MINUTES", "45")))
REQUEST_TIMEOUT = 15
PAUSE_SECONDS = max(0.5, float(os.getenv("REQUEST_PAUSE_SECONDS", "1.5")))
USER_AGENT = os.getenv(
    "USER_AGENT",
    "Mozilla/5.0 (compatible; PublicProspectResearch/2.0; +https://github.com/)"
)

COUNTRIES = {
    "UK": {
        "label": "United Kingdom",
        "query": '("UK" OR "United Kingdom" OR Britain) (ecommerce OR "online store" OR D2C)',
    },
    "USA": {
        "label": "United States",
        "query": '("United States" OR USA OR American) (ecommerce OR "online store" OR DTC)',
    },
}
CATEGORIES = {
    "D2C brand": '("D2C brand" OR "direct to consumer" OR DTC) products shop',
    "E-commerce store": '("online store" OR ecommerce brand) products shop',
    "Home & lifestyle": '("home decor" OR furniture OR homeware) online shop brand',
    "Fashion & accessories": '(fashion OR clothing OR jewellery OR accessories) online store brand',
    "Beauty & personal care": '(skincare OR cosmetics OR beauty OR personal care) online store brand',
    "Food & beverage": '("food brand" OR beverage OR snacks) online shop brand',
}
BLOCKED_DOMAINS = {
    "google.com", "bing.com", "microsoft.com", "duckduckgo.com",
    "youtube.com", "facebook.com", "instagram.com", "linkedin.com",
    "tiktok.com", "x.com", "twitter.com", "reddit.com", "wikipedia.org",
    "amazon.com", "ebay.com", "etsy.com", "pinterest.com",
    "techcrunch.com", "businesswire.com", "prnewswire.com", "forbes.com",
    "reuters.com", "bloomberg.com", "theguardian.com", "bbc.com",
    "cnbc.com", "wsj.com", "nytimes.com", "medium.com",
    "variety.com", "yahoo.com", "pctechmag.com",
}
BAD_PATH_WORDS = (
    "/news/", "/article/", "/press-release/", "/blog/", "/stories/",
    "/2026/", "/2025/", "/2024/",
)
COMMERCE_TERMS = (
    "add to cart", "add-to-cart", "buy now", "shop now", "checkout",
    "product details", "product page", "shopping cart", "cart",
    "shipping", "returns", "collection", "shop all", "our products",
    "price", "£", "$", "£gbp", "usd",
)
PRODUCT_ACTIONS = (
    "add to cart", "buy now", "shop now", "checkout",
    "shopping cart", "product details",
)
CONTACT_PATHS = (
    "/contact", "/contact-us", "/pages/contact", "/pages/contact-us",
    "/about", "/about-us", "/pages/about-us",
)
EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
PHONE_RE = re.compile(r"(?<!\w)(?:\+\d{1,3}[\s().-]?)?(?:\(?\d{2,5}\)?[\s().-]?){2,5}\d{2,5}(?!\w)")

session = requests.Session()
session.headers.update({
    "User-Agent": USER_AGENT,
    "Accept-Language": "en-GB,en-US;q=0.9,en;q=0.8",
})

LEAD_FIELDS = [
    "business_name", "website", "country_target", "country_evidence",
    "business_category", "shopify_detected", "shopify_evidence",
    "public_email", "public_phone", "contact_page", "commerce_signal_count",
    "marketing_signals", "qualification_score", "priority",
    "qualification_note", "discovery_source", "discovery_url",
    "discovered_at_utc", "review_status",
]
DRAFT_FIELDS = [
    "business_name", "email_to_review", "website", "email_draft", "approval"
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normal_domain(value: str) -> str | None:
    try:
        parsed = urlparse(value if "://" in value else "https://" + value)
        host = (parsed.hostname or "").lower().strip(".")
        if host.startswith("www."):
            host = host[4:]
        if not host or "." not in host:
            return None
        if any(host == d or host.endswith("." + d) for d in BLOCKED_DOMAINS):
            return None
        if re.search(r"\.(pdf|jpg|jpeg|png|gif|webp|zip)$", host):
            return None
        return host
    except Exception:
        return None


def fetch(url: str):
    try:
        response = session.get(
            url, timeout=REQUEST_TIMEOUT, allow_redirects=True
        )
        if response.status_code >= 400:
            return None
        content_type = response.headers.get("content-type", "").lower()
        if "html" not in content_type and "text/plain" not in content_type:
            return None
        return response
    except requests.RequestException:
        return None


def unwrap_search_url(url: str) -> str:
    parsed = urlparse(url)
    params = parse_qs(parsed.query)
    for key in ("uddg", "url", "u"):
        if params.get(key):
            candidate = unquote(params[key][0])
            if candidate.startswith("http"):
                return candidate
    return url


def search_web(query: str) -> list[dict]:
    """DuckDuckGo public HTML search only. No news RSS feeds are queried."""
    url = "https://html.duckduckgo.com/html/?q=" + quote_plus(query)
    response = fetch(url)
    if not response:
        return []
    soup = BeautifulSoup(response.text, "html.parser")
    found, seen = [], set()
    for anchor in soup.select("a.result__a"):
        href = unwrap_search_url(urljoin(response.url, html.unescape(anchor.get("href", ""))))
        domain = normal_domain(href)
        title = " ".join(anchor.get_text(" ", strip=True).split())
        parent = anchor.find_parent(class_=re.compile("result")) or anchor.parent
        snippet = " ".join(parent.get_text(" ", strip=True).split())[:700] if parent else ""
        if not domain or not title or domain in seen:
            continue
        path = urlparse(href).path.lower()
        if any(word in path for word in BAD_PATH_WORDS):
            continue
        seen.add(domain)
        found.append({
            "domain": domain,
            "url": href,
            "title": title,
            "snippet": snippet,
            "source": "DuckDuckGo public web search",
        })
    return found[:15]


def page_text(url: str):
    response = fetch(url)
    if not response:
        return "", [], [], "", ""
    soup = BeautifulSoup(response.text, "html.parser")
    raw = response.text[:500000]
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())[:60000]
    emails = sorted(set(EMAIL_RE.findall(raw)))
    emails = [
        e for e in emails
        if not any(x in e.lower() for x in (
            "example.com", "domain.com", "wixpress.com", "sentry.io",
            "cloudflare.com", "schema.org"
        ))
    ][:20]
    phones = sorted(set(PHONE_RE.findall(text)))
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    return text, emails, phones, response.url, title + " " + raw[:150000]


def detect_shopify(raw: str, text: str) -> tuple[bool, str]:
    low = (raw + " " + text).lower()
    indicators = [
        ("cdn.shopify.com" in low, "cdn.shopify.com reference"),
        ("myshopify.com" in low, "myshopify.com reference"),
        ("shopify.theme" in low, "Shopify theme reference"),
        ("/cart.js" in low or "/products.json" in low, "Shopify storefront endpoint"),
        ("shopify-payment-button" in low or "shopify-section" in low,
         "Shopify storefront markup"),
    ]
    hits = [label for matched, label in indicators if matched]
    return bool(hits), "; ".join(hits)


def country_evidence(domain: str, text: str) -> tuple[str, str]:
    low = text.lower()
    uk = []
    usa = []
    if domain.endswith(".co.uk") or domain.endswith(".uk"):
        uk.append("UK domain")
    if domain.endswith(".com") and any(
        x in low for x in ("united kingdom", "registered in england",
                           "registered in scotland", "london, uk", "manchester, uk",
                           "british pounds", "gbp")
    ):
        uk.append("UK business/location text")
    if domain.endswith(".com") and any(
        x in low for x in ("united states", "new york, ny", "california, usa",
                           "delaware, usa", "los angeles, ca", " usd ")
    ):
        usa.append("US business/location text")
    if domain.endswith(".us"):
        usa.append("US domain")
    if uk and not usa:
        return "UK", "; ".join(uk)
    if usa and not uk:
        return "USA", "; ".join(usa)
    if uk and usa:
        return "", "Conflicting UK and USA signals; manual review required"
    return "", "No reliable UK/USA location evidence found"


def infer_category(text: str) -> str:
    low = text.lower()
    if any(x in low for x in ("skincare", "cosmetics", "beauty", "personal care")):
        return "Beauty & personal care"
    if any(x in low for x in ("clothing", "fashion", "jewellery", "jewelry", "apparel")):
        return "Fashion & accessories"
    if any(x in low for x in ("furniture", "home decor", "homeware", "lighting", "bedding")):
        return "Home & lifestyle"
    if any(x in low for x in ("food brand", "snacks", "beverage", "coffee", "tea")):
        return "Food & beverage"
    if any(x in low for x in ("online course", "online learning", "course platform", "edtech")):
        return "Online education"
    return "E-commerce store"


def marketing_signals(text: str, snippet: str) -> tuple[list[str], int]:
    low = (text + " " + snippet).lower()
    signals, points = [], 0
    rules = [
        (("we are hiring", "paid social", "performance marketer",
          "growth marketer", "media buyer"), "Marketing/growth hiring language", 18),
        (("new collection", "new product", "product launch",
          "launching soon"), "Product/collection launch language", 8),
        (("discount code", "first order", "welcome offer",
          "subscribe and save"), "Customer acquisition offer", 7),
        (("free shipping", "bundle offer", "limited-time offer"),
         "Promotional commerce offer", 5),
    ]
    for terms, label, value in rules:
        if any(term in low for term in terms):
            signals.append(label)
            points += value
    return signals, points


def is_likely_store(text: str) -> tuple[bool, int, bool]:
    low = text.lower()
    hits = sum(1 for term in COMMERCE_TERMS if term in low)
    has_action = any(term in low for term in PRODUCT_ACTIONS)
    # A real storefront must show a product-purchase action or multiple
    # independent commerce terms. A generic article mention is insufficient.
    return (has_action or hits >= 5), hits, has_action


def inspect_company(candidate: dict):
    domain = candidate["domain"]
    response = fetch("https://" + domain)
    if not response:
        response = fetch("http://" + domain)
    if not response:
        return None

    text, emails, phones, final_url, raw = page_text(response.url)
    if not final_url or not text:
        return None

    contact_url = ""
    for path in CONTACT_PATHS:
        contact_text, contact_emails, contact_phones, resolved, contact_raw = page_text(
            urljoin(final_url, path)
        )
        if contact_text:
            contact_url = resolved
            text += " " + contact_text
            raw += " " + contact_raw
            emails = sorted(set(emails + contact_emails))[:20]
            phones = sorted(set(phones + contact_phones))[:20]
            break

    store_ok, commerce_hits, has_product_action = is_likely_store(text)
    if not store_ok:
        return None

    country, country_proof = country_evidence(domain, text)
    if country not in ("UK", "USA"):
        return None

    shopify, shopify_proof = detect_shopify(raw, text)
    category = infer_category(text)
    signals, signal_points = marketing_signals(text, candidate.get("snippet", ""))

    public_email = emails[0] if emails else ""
    public_phone = phones[0] if phones else ""

    # Conservative score. Shopify is evidence, not a requirement for every
    # e-commerce prospect. No score can establish that the owner needs an agency.
    score = 20
    score += min(commerce_hits, 8) * 4
    score += 15 if has_product_action else 0
    score += 15 if shopify else 0
    score += 8 if public_email else 0
    score += 5 if contact_url else 0
    score += min(signal_points, 20)
    score = min(100, score)

    # High priority requires strong storefront evidence plus Shopify or
    # multiple independently observable commercial signals.
    if score >= 80 and has_product_action and (shopify or len(signals) >= 2):
        priority = "High"
    elif score >= 55:
        priority = "Medium"
    else:
        priority = "Low"

    name = ""
    try:
        soup_title = BeautifulSoup(raw, "html.parser").title
        name = soup_title.get_text(" ", strip=True) if soup_title else ""
    except Exception:
        pass
    name = re.sub(r"\s+", " ", name).strip()
    if not name:
        name = domain.split(".")[0].replace("-", " ").title()

    return {
        "business_name": name[:120],
        "website": final_url,
        "country_target": country,
        "country_evidence": country_proof,
        "business_category": category,
        "shopify_detected": "Yes" if shopify else "Not detected",
        "shopify_evidence": shopify_proof,
        "public_email": public_email,
        "public_phone": public_phone,
        "contact_page": contact_url,
        "commerce_signal_count": commerce_hits,
        "marketing_signals": "; ".join(signals),
        "qualification_score": score,
        "priority": priority,
        "qualification_note": (
            "Potential public-source prospect only. Marketing need, budget, "
            "decision-maker status, and willingness to hire are not confirmed."
        ),
        "discovery_source": candidate.get("source", "Public web search"),
        "discovery_url": candidate.get("url", ""),
        "discovered_at_utc": now_iso(),
        "review_status": "Needs manual verification",
    }


def make_email_draft(lead: dict) -> str:
    name = lead["business_name"]
    return (
        f"Subject: A quick idea for {name}'s online store\n\n"
        f"Hi {name} team,\n\n"
        "I came across your public online store and wanted to ask whether "
        "improving paid social campaigns or customer acquisition is currently "
        "a priority.\n\n"
        "I can share a few practical observations about your public website "
        "and customer journey if useful. If this is not relevant, no worries.\n\n"
        "Regards,\n[Your name]\n[Your contact / portfolio]\n"
    )


def read_existing_rows(path: Path) -> tuple[list[str], list[dict]]:
    if not path.exists() or path.stat().st_size == 0:
        return [], []
    try:
        with path.open(newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            return list(reader.fieldnames or []), list(reader)
    except (OSError, csv.Error):
        return [], []


def write_merged_csv(path: Path, new_rows: list[dict], fields: list[str],
                     unique_key: str | None = None) -> None:
    """Preserve old rows and migrate old headers when new columns are added."""
    old_fields, old_rows = read_existing_rows(path)
    all_fields = list(dict.fromkeys(old_fields + fields))
    combined = old_rows[:]
    seen = set()
    if unique_key:
        for row in combined:
            value = (row.get(unique_key) or "").strip().lower()
            if value:
                seen.add(value)
    for row in new_rows:
        value = (row.get(unique_key) or "").strip().lower() if unique_key else ""
        if unique_key and value and value in seen:
            continue
        if unique_key and value:
            seen.add(value)
        combined.append(row)

    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=all_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(combined)
    temp.replace(path)


def read_existing_domains() -> set[str]:
    _, rows = read_existing_rows(LEADS_FILE)
    result = set()
    for row in rows:
        domain = normal_domain(row.get("website", ""))
        if domain:
            result.add(domain)
    return result


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(state, dict):
                return state
        except (json.JSONDecodeError, OSError):
            pass
    return {"queries_completed": [], "last_run_utc": None}


def save_state(state: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    deadline = started + MAX_RUNTIME_MINUTES * 60
    existing = read_existing_domains()
    state = load_state()
    new_leads, new_drafts = [], []
    counts = {"UK": 0, "USA": 0}
    country_order = ["UK", "USA"]
    category_names = list(CATEGORIES)
    cycle = 0
    seen_this_run = set()

    while len(new_leads) < TARGET and time.monotonic() < deadline:
        country = country_order[cycle % len(country_order)]
        category = category_names[cycle % len(category_names)]
        query = (
            f'{CATEGORIES[category]} {COUNTRIES[country]["query"]} '
            'official website products contact'
        )
        candidates = search_web(query)
        state.setdefault("queries_completed", []).append({
            "country": country,
            "category": category,
            "at": now_iso(),
            "results": len(candidates),
            "source": "DuckDuckGo public web search",
        })
        state["queries_completed"] = state["queries_completed"][-500:]

        for candidate in candidates:
            if len(new_leads) >= TARGET or time.monotonic() >= deadline:
                break
            domain = candidate["domain"]
            if domain in existing or domain in seen_this_run:
                continue
            seen_this_run.add(domain)
            lead = inspect_company(candidate)
            time.sleep(PAUSE_SECONDS)
            if not lead:
                continue
            new_leads.append(lead)
            counts[lead["country_target"]] += 1
            new_drafts.append({
                "business_name": lead["business_name"],
                "email_to_review": lead["public_email"],
                "website": lead["website"],
                "email_draft": make_email_draft(lead),
                "approval": "NOT SENT - review and personalize first",
            })
            existing.add(domain)

        cycle += 1
        save_state(state)
        # Avoid an infinite tight loop if public search is blocked or empty.
        if not candidates:
            time.sleep(max(3, PAUSE_SECONDS * 2))
        if cycle >= 30 and not new_leads:
            break

    write_merged_csv(LEADS_FILE, new_leads, LEAD_FIELDS, unique_key="website")
    write_merged_csv(DRAFTS_FILE, new_drafts, DRAFT_FIELDS, unique_key="website")

    state["last_run_utc"] = now_iso()
    state["last_run_new_leads"] = len(new_leads)
    state["last_run_country_counts"] = counts
    state["last_run_target"] = TARGET
    state["last_run_runtime_minutes"] = round((time.monotonic() - started) / 60, 2)
    save_state(state)

    print(f"New potential e-commerce prospects: {len(new_leads)} (target: {TARGET})")
    print("Country counts: " + json.dumps(counts))
    print(f"Runtime minutes: {state['last_run_runtime_minutes']}")
    print(f"Saved: {LEADS_FILE}")
    print(f"Saved: {DRAFTS_FILE}")
    print(f"Saved: {STATE_FILE}")
    if len(new_leads) < TARGET:
        print(
            "Target not reached. Public search may be blocked or strict checks "
            "rejected candidates. No fake leads were added; review search_history.json."
        )


if __name__ == "__main__":
    main()
