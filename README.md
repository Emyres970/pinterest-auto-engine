# Pinterest Auto-Engine

Automated pipeline that turns blog articles into Pinterest pins — from Blogger content scraping through a three-stage AI editorial headline system, rotating HTML-to-PNG pin rendering, and headless Pinterest publishing.

---

## How It Works

```text
posts.json (url + friend_link + categories)
        │
        ▼
[1] Scraper       ── Blogger Atom feed → HTTP HTML → Playwright fallback
        │            extracts & validates title + full body
        ▼
[2] Headline Gen  ── Stage 1 (Analysis)   : gemini-3.5-flash-lite
        │            Stage 2 (Generation) : gemini-3.5-flash-lite
        │            Stage 3 (Evaluation) : gemini-4-hydrogen (fallback: gemini-3.1-flash-lite)
        │            deduplicates against tracker.csv history
        ▼
[3] Image Gen     ── cycles 7 HTML/CSS templates (post_index % 7)
        │            renders 1000×1500 PNG via Playwright
        ▼
[4] Pinterest     ── uploads image + title + description + link + 10 tags
        │            resolves board (single board or category map) & publishes
        ▼
tracker.csv       ── append-only log (generated / success / failure + diagnostics)
```

---

## `posts.json` — Content Database

Each entry in `posts.json` represents one article (currently 57 Blogger posts, with the older Medium list preserved in `posts_medium_archive.json`):

```json
{
  "index": 12,
  "url": "https://narcspotlight.blogspot.com/2025/10/the-painful-double-standards.html",
  "friend_link": "https://narcspotlight.blogspot.com/2025/10/the-painful-double-standards.html",
  "title": "The Painful Double Standards",
  "categories": [
    "Narc tactic exposed"
  ]
}
```

| Field         | Purpose |
|---------------|---------|
| `index`       | Unique integer ID (used for rotation order and template cycling) |
| `url`         | Destination URL attached to the published Pinterest pin |
| `friend_link` | Source URL used by the scraper (for Blogger, same as `url`; for paywalled Medium articles, the friend link) |
| `title`       | Stored article title |
| `categories`  | Blogger labels used by `PINTEREST_BOARD_MAP` to route pins to topic-specific boards |

To refresh `posts.json` from a list of Blogger URLs (automatically backing up the previous list to `posts_medium_archive.json`):

```bash
python update_posts_from_blogger.py
```

---

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure environment

Create a `.env` file in the project root (or configure GitHub Actions secrets):

```ini
GEMINI_API_KEY=...
CEREBRAS_API_KEY=...             # optional final AI fallback

PINTEREST_EMAIL=...
PINTEREST_PASSWORD=...
PINTEREST_BOARD_NAME=Your Board Name
# Optional category-to-board JSON mapping (overrides PINTEREST_BOARD_NAME):
# PINTEREST_BOARD_MAP={"Healing and recovery":"Healing Board","Narc tactic exposed":"Narc Tactics"}
PINTEREST_HEADLESS=true

BRAND_NAME=Narc Spotlight
BRAND_URL=narcspotlight.com
PINS_PER_DAY=15                  # pins per run (default 15)
DELAY_BETWEEN_PINS=180           # seconds between posts (default 180 in main.py, 300 in workflows)

# Optional scraper completeness thresholds
MIN_ARTICLE_CHARS=400
MIN_ARTICLE_WORDS=160
MIN_ARTICLE_PARAGRAPHS=3
```

### 3. Log in to Pinterest (first time / session refresh)

```bash
python login.py
```

A visible Chrome/Chromium window opens. Log in manually (completing any CAPTCHA, email code, or 2FA). Once the home feed loads, cookies are saved to `.pinterest_cookies.json`.

For GitHub Actions, encode the cookie file and store it as `PINTEREST_COOKIES_B64` (or `PINTEREST_COOKIES_B64_ACC2` for the second account):

```bash
base64 -w 0 .pinterest_cookies.json
```

### 4. Run locally

```bash
python clear_drafts.py   # optional: clear leftover Pinterest drafts
python main.py
```

---

## Module Reference

| File / Folder                 | Role |
|-------------------------------|------|
| `main.py`                     | Orchestrator — runs scraping, headline generation, image rendering, Pinterest posting, delays, and summary reporting |
| `modules/scraper.py`          | 3-step Blogger-first extractor (Atom feed → HTTP/BeautifulSoup → Playwright) with article completeness validation |
| `modules/headline_gen.py`     | 3-stage editorial headline system with Quality-Boosted Gemini Hybrid routing, RPM pacing, and quota circuit breakers |
| `modules/image_gen.py`        | Cycles across 7 HTML templates (`post_index % 7`), highlights accent words, and screenshots `1000×1500` PNGs via Playwright |
| `modules/pinterest_post.py`   | Automates Pinterest pin creation, 10-tag autocomplete, board selection, 50-draft limit recovery, and sanitized failure diagnostics |
| `modules/tracker.py`          | Reads `posts.json`, cycles posts modulo length from `tracker.csv`, deduplicates past headlines, and logs every run event |
| `templates/`                  | 7 HTML/CSS pin templates (`pin_template.html`, `olive`, `spotlight`, `terracotta`, `marble`, `red`, `mint`) |
| `clear_drafts.py`             | Proactively bulk-deletes saved Pinterest drafts before daily runs to avoid hitting the 50-draft cap |
| `login.py`                    | Interactive Pinterest login helper that captures `.pinterest_cookies.json` |
| `update_posts_from_blogger.py`| Scrapes Blogger URLs and labels to rebuild `posts.json` |
| `posts.json`                  | Active article queue |
| `posts_medium_archive.json`   | Archived Medium post list |
| `tracker.csv`                 | Append-only log of all generated headlines, successes, skips, and errors |

---

## Scraper Behaviour (`modules/scraper.py`)

Extraction runs in order and validates every result against `MIN_ARTICLE_CHARS` (400), `MIN_ARTICLE_WORDS` (160), and `MIN_ARTICLE_PARAGRAPHS` (3) before allowing the headline generator to run:

1. **Blogger Atom Feed** (primary, fast) — queries `/feeds/posts/default?alt=atom&max-results=500`, matches the normalized article URL, decodes the full `<content>` HTML, and strips page chrome.
2. **Plain HTTP Request** — fetches the URL with browser-like headers and scores article containers (`.post-body`, `[itemprop='articleBody']`, `.entry-content`, `article`, `main`, etc.).
3. **Playwright Fallback** — launches headless Chromium with anti-detection flags, waits for article selectors, scrolls to load lazy content, and parses the rendered DOM.

---

## 3-Stage Headline Engine (`modules/headline_gen.py`)

Every article goes through three independent stages so headlines stay accurate to the article and avoid generic self-help clichés:

1. **Stage 1 — Complete Article Analysis:** Reads the full article body and outputs a structured evidence packet (central subject, argument, observable behaviours, consequences, countable material, and exact evidence excerpts).
2. **Stage 2 — Candidate Generation:** Produces 10 distinct candidates across 9 researched editorial families (Behavioural Warning, Hidden Signs, `when_conditional_revelation`, `if_conditional_discovery`, Uncomfortable Truth, Harsh Truths, Unexpected Reversal, Cause & Effect, Direct Discovery) plus up to 4 `blue_words` accent phrases.
3. **Stage 3 — Independent Editorial Evaluation:** Scores every candidate across 7 dimensions (`article_fidelity`, `formula_fit`, `subject_clarity`, `specificity`, `curiosity`, `pinterest_readability`, `distinctiveness`). Candidates must pass strict minimum thresholds (`score >= 8`, `article_fidelity >= 8`, `subject_clarity >= 7`, `specificity >= 7`, `pinterest_readability >= 7`), pass anti-slogan filtering, and avoid `>= 90%` similarity to any previous headline in `tracker.csv` for that post. Numbered headlines receive a `+0.35` tie-break bonus.

### Quality-Boosted Hybrid Model Routing (Free-Tier Friendly)

| Stage | Primary Model | Automatic Fallback Chain | Minimum RPM Spacing |
|-------|---------------|--------------------------|---------------------|
| Stage 1 (Analysis) | `gemini-3.5-flash-lite` | `gemini-3.1-flash-lite` → Cerebras (`gpt-oss-120b`) | 4.2s |
| Stage 2 (Generation) | `gemini-3.5-flash-lite` | `gemini-3.1-flash-lite` → Cerebras (`gpt-oss-120b`) | 4.2s |
| Stage 3 (Evaluation) | `gemini-4-hydrogen` | `gemini-3.1-flash-lite` → `gemini-3.5-flash-lite` → Cerebras | 12.5s (`gemini-4-hydrogen`) |

- If a Gemini model hits a quota/rate-limit error (`429` / `RESOURCE_EXHAUSTED`), a process-level circuit breaker skips that model for the rest of the run and routes immediately to the next fallback model.
- When two daily workflows share one `GEMINI_API_KEY`, the first ~20 Stage-3 evaluations use `gemini-4-hydrogen` and any overflow seamlessly moves to `gemini-3.1-flash-lite` (500 RPD).

---

## Pin Design & Template Rotation (`modules/image_gen.py`)

- **Dimensions:** `1000 × 1500` px PNG rendered in Playwright Chromium.
- **Auto-scaling:** Each template runs an inline script that shrinks font size automatically if a headline overflows the vertical container.
- **Template cycling:** Selected deterministically via `post_index % 7`:

| Index % 7 | Template File | Style | Uppercase | Accent Behaviour |
|-----------|---------------|-------|-----------|------------------|
| `0` | `pin_template.html` | White background, `Anton` | Yes | Cyan `#4DBFE8` |
| `1` | `pin_template_olive.html` | Olive `#58672F` + gold footer, `Playfair Display` | No | Gold `#EDD87C` |
| `2` | `pin_template_spotlight.html` | Warm gray `#EBEBEA`, `Nunito` | No | Inherits `#131313` |
| `3` | `pin_template_terracotta.html` | Terracotta `#C87B6A` + white footer, `Playfair Display` italic | No | Inherits `#111111` |
| `4` | `pin_template_marble.html` | Watercolor marble `#FAF3EE`, `Merriweather` | No | Inherits `#111111` |
| `5` | `pin_template_red.html` | Light gray `#F0EFED` + navy URL pill, `Poppins` | No | Red `#E32020` text with `#111111` accents |
| `6` | `pin_template_mint.html` | Mint `#6BCFB4` + blue brand `#1A4EBB`, `Poppins` | No | Inherits `#111111` |

---

## Content Cycling & `tracker.csv` (`modules/tracker.py`)

- Posts cycle indefinitely from `posts.json` using modulo arithmetic starting after the last row in `tracker.csv` with `status == "success"`.
- Headlines are logged as `"generated"` **before** image generation and Pinterest upload—so even if a later stage fails, the same headline will not be regenerated next time, while failed runs do **not** advance the post index.

---

## GitHub Actions Automation

Two scheduled workflows run daily and automatically commit updated `tracker.csv` logs back to the repository:

| Workflow | Schedule | Pins / Run | Delay | Board Routing |
|----------|----------|------------|-------|---------------|
| `.github/workflows/daily_runner.yml` | `0 8 * * *` (08:00 UTC) | `20` | `300s` | Single `PINTEREST_BOARD_NAME` |
| `.github/workflows/daily_runner_acc2.yml` | `0 12 * * *` (12:00 UTC) | `15` | `300s` | Category-mapped `PINTEREST_BOARD_MAP_ACC2` |

Both workflows:
1. Restore `.pinterest_cookies.json` from base64 GitHub Secrets (falling back to email/password login if unset).
2. Run `python clear_drafts.py` (`continue-on-error: true`) before `main.py` so leftover drafts never block uploads at Pinterest's 50-draft limit.
3. Upload updated cookies and sanitized `output/_debug_*.{png,html}` diagnostics as workflow artifacts.
4. Commit and push `tracker.csv`.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `skipped: missing friend_link` | Entry has no `friend_link` | Add `friend_link` to that item in `posts.json` |
| `No extraction method produced a sufficiently complete article` | URL broken, deleted, or below minimum word/paragraph threshold | Verify the URL loads the full article or adjust `MIN_ARTICLE_*` env vars |
| `429` / `RESOURCE_EXHAUSTED` on one Gemini model | Daily free quota reached for that specific model | Handled automatically by fallback (`gemini-4-hydrogen` → `gemini-3.1-flash-lite` → `gemini-3.5-flash-lite` → Cerebras) |
| `503 UNAVAILABLE` from Gemini | Temporary high demand on a model | Handled automatically by fallback to the next model in the chain |
| `Board '...' not found` | Board name mismatch in `PINTEREST_BOARD_NAME` or `PINTEREST_BOARD_MAP` | Match the exact Pinterest board title |
| Pinterest login loop / verification challenge | Expired cookies or bot challenge in CI | Re-run `python login.py` locally and update `PINTEREST_COOKIES_B64` |
| Uploads blocked at 50 drafts | Leftover drafts from failed runs | Run `python clear_drafts.py` (both workflows run this automatically before `main.py`) |
