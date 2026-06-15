#!/usr/bin/env python3
"""
Weekly tech & entertainment news fetcher.

Behavior:
- Try NewsAPI if NEWSAPI_KEY is provided (recommended) and use category filtering (technology, entertainment).
- Otherwise fall back to Google News RSS search for "technology" and "entertainment" across a set of countries.
- Deduplicate and limit to a target count (default 20) across all sources/countries.
- Save output JSON to outputs/ and optionally send an email summary.

Configure via environment variables or CLI args.
"""
import os
import sys
import json
import time
import hashlib
import argparse
from datetime import datetime
from urllib.parse import quote_plus

import requests
import feedparser

# Representative country list for global coverage — adjust as needed
DEFAULT_COUNTRIES = [
    "us", "gb", "de", "fr", "cn", "jp", "in", "br", "ru", "za", "au", "ca",
]


def dedupe_articles(articles):
    seen = set()
    out = []
    for a in articles:
        key = (a.get("url") or (a.get("title", "") + (a.get("source") or ""))).strip()
        h = hashlib.sha256(key.encode("utf-8", errors="ignore")).hexdigest()
        if h in seen:
            continue
        seen.add(h)
        out.append(a)
    return out


def fetch_newsapi_categories(api_key, countries=None, categories=("technology", "entertainment"), page_size=20):
    """Fetch top-headlines using NewsAPI for provided categories and countries.
    Requires NEWSAPI_KEY. Returns deduped list.
    """
    if not api_key:
        raise ValueError("NEWSAPI key required for NewsAPI source.")
    if not countries:
        countries = DEFAULT_COUNTRIES

    url = "https://newsapi.org/v2/top-headlines"
    headers = {"Authorization": api_key}
    all_articles = []

    for c in countries:
        for cat in categories:
            params = {"country": c, "category": cat, "pageSize": page_size}
            try:
                r = requests.get(url, params=params, timeout=15, headers=headers)
                r.raise_for_status()
                j = r.json()
                for it in j.get("articles", []):
                    article = {
                        "title": it.get("title"),
                        "description": it.get("description"),
                        "url": it.get("url"),
                        "source": it.get("source", {}).get("name"),
                        "publishedAt": it.get("publishedAt"),
                        "country": c,
                        "category": cat,
                    }
                    all_articles.append(article)
                time.sleep(0.15)
            except Exception as e:
                print(f"[newsapi] error fetching {c}/{cat}: {e}", file=sys.stderr)
    return dedupe_articles(all_articles)


def fetch_google_rss_search(countries_langs=None, queries=("technology", "entertainment")):
    """Fallback: use Google News RSS search for queries across countries.
    Example RSS: https://news.google.com/rss/search?q=technology&hl=en&gl=US&ceid=US:en
    """
    if not countries_langs:
        countries_langs = [(c, "en") for c in DEFAULT_COUNTRIES]
    all_articles = []

    for country, lang in countries_langs:
        for q in queries:
            qs = quote_plus(q)
            # Restricting to recent results via 'when:7d' works with search; include it to bias toward recent items
            url = f"https://news.google.com/rss/search?q={qs}+when:7d&hl={lang}&gl={country}&ceid={country.upper()}:{lang}"
            try:
                feed = feedparser.parse(url)
                for e in feed.entries:
                    article = {
                        "title": e.get("title"),
                        "description": e.get("summary"),
                        "url": e.get("link"),
                        "source": feed.feed.get("title"),
                        "publishedAt": e.get("published"),
                        "country": country,
                        "query": q,
                    }
                    all_articles.append(article)
                time.sleep(0.12)
            except Exception as e:
                print(f"[google_rss] error fetching {country}/{lang} query={q}: {e}", file=sys.stderr)
    return dedupe_articles(all_articles)


def save_articles(articles, out_dir="outputs"):
    os.makedirs(out_dir, exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(out_dir, f"articles-{ts}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"generated_at": datetime.utcnow().isoformat() + "Z", "count": len(articles), "articles": articles}, f, ensure_ascii=False, indent=2)
    return path


def optionally_send_email(smtp_host, smtp_port, smtp_user, smtp_pass, recipient, subject, body):
    import smtplib
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["From"] = smtp_user
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(smtp_host, int(smtp_port), timeout=20) as s:
            s.starttls()
            s.login(smtp_user, smtp_pass)
            s.send_message(msg)
        return True
    except Exception as e:
        print(f"[email] send error: {e}", file=sys.stderr)
        return False


def pick_top_n(articles, n=20):
    # Simple heuristic: prefer items with publishedAt, otherwise preserve order
    with_date = [a for a in articles if a.get("publishedAt")]
    without = [a for a in articles if not a.get("publishedAt")]
    # sort with_date by publishedAt descending when possible
    try:
        with_date_sorted = sorted(with_date, key=lambda x: x.get("publishedAt"), reverse=True)
    except Exception:
        with_date_sorted = with_date
    combined = with_date_sorted + without
    return combined[:n]


def main():
    parser = argparse.ArgumentParser(description="Weekly tech & entertainment news fetcher")
    parser.add_argument("--source", choices=["auto", "newsapi", "google_rss"], default=os.getenv("SOURCE", "auto"), help="data source (auto: use NewsAPI if key present, otherwise Google RSS)")
    parser.add_argument("--countries", help="comma-separated country codes (default a representative global set)")
    parser.add_argument("--lang", help="language code for Google RSS entries (default en)")
    parser.add_argument("--out", default=os.getenv("OUT_DIR", "outputs"))
    parser.add_argument("--count", type=int, default=20, help="target number of articles to collect")
    parser.add_argument("--page-size", type=int, default=20)
    parser.add_argument("--send-email", action="store_true", help="send summary email (configure SMTP_* env vars)")
    args = parser.parse_args()

    countries = None
    if args.countries:
        countries = [c.strip().lower() for c in args.countries.split(",") if c.strip()]

    articles = []
    use_newsapi = False
    if args.source == "newsapi":
        use_newsapi = True
    elif args.source == "google_rss":
        use_newsapi = False
    else:  # auto
        use_newsapi = bool(os.getenv("NEWSAPI_KEY"))

    if use_newsapi:
        key = os.getenv("NEWSAPI_KEY")
        try:
            articles = fetch_newsapi_categories(key, countries=countries, page_size=args.page_size)
        except Exception as e:
            print(f"[main] NewsAPI failed: {e}", file=sys.stderr)
            articles = []

    if not use_newsapi or not articles:
        # Fallback to Google RSS search
        langs = args.lang or os.getenv("RSS_LANG", "en")
        if countries:
            pairs = [(c, langs) for c in countries]
        else:
            pairs = [(c, langs) for c in DEFAULT_COUNTRIES]
        articles = fetch_google_rss_search(pairs)

    articles = dedupe_articles(articles)
    top = pick_top_n(articles, n=args.count)

    outpath = save_articles(top, out_dir=args.out)
    print(f"Saved {len(top)} articles to {outpath}")

    if args.send_email:
        smtp_host = os.getenv("SMTP_HOST")
        smtp_port = os.getenv("SMTP_PORT", "587")
        smtp_user = os.getenv("SMTP_USER")
        smtp_pass = os.getenv("SMTP_PASS")
        recipient = os.getenv("EMAIL_RECIPIENT")
        if not all([smtp_host, smtp_user, smtp_pass, recipient]):
            print("SMTP not fully configured; skipping email", file=sys.stderr)
        else:
            subject = f"Weekly tech & entertainment snapshot: {len(top)} articles"
            body_lines = [f"Generated at: {datetime.utcnow().isoformat()}Z", f"Total articles: {len(top)}", ""]
            for a in top:
                body_lines.append(f"- {a.get('title')} ({a.get('source')})\n  {a.get('url')}")
            body = "\n".join(body_lines)
            ok = optionally_send_email(smtp_host, smtp_port, smtp_user, smtp_pass, recipient, subject, body)
            print("Email sent:", ok)


if __name__ == "__main__":
    main()
