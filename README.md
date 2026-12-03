# Global Public Prospect Finder

A GitHub Actions workflow for discovering potential e-commerce and D2C prospects from public web results and official business websites.

## What it does

- Searches public web results for businesses in the UK, USA, and India.
- Checks candidate official websites for commerce/storefront signals.
- Detects Shopify indicators in publicly served website markup.
- Collects publicly displayed business emails and phone numbers when available.
- Records discovery URLs, contact-page URLs, visible signals, and a qualification score.
- Creates outreach email drafts for review only. It never sends emails.
- Saves each accepted lead immediately to data/leads.csv and data/email_drafts.csv.
- Stores diagnostics in data/search_history.json.

## Run manually

1. Open this repository on GitHub.
2. Select Actions.
3. Select Global Public Prospect Finder.
4. Press Run workflow.

It is also scheduled daily at 09:17 India time.

## Output files

- data/leads.csv — potential prospects and public evidence.
- data/email_drafts.csv — unsent drafts; review and personalize before use.
- data/search_history.json — run diagnostics and search history.

Download the workflow artifact from the completed workflow page if preferred.

## Important limitations

- The target is up to 50 new prospects within a 60-minute search budget, not a guaranteed count. Public search engines may throttle or block automated requests, and many businesses do not publish contact details.
- The script does not invent leads, phone numbers, emails, budgets, sales, or marketing needs.
- A website signal does not prove a business needs an agency or has budget. Every record is a potential prospect and needs manual verification.
- Search-target country is not proof of registered location. Check the country evidence column.
- Shopify detection uses public HTML indicators and may miss custom or headless setups.
- No account login, private-data scraping, paid API, or automated email sending is used.

Use public business contact information responsibly and follow applicable privacy, anti-spam, and platform terms.
