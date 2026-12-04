# SameProduct — Cross-Platform Amazon Product Matcher

Paste an Indian Amazon product URL (`amazon.in` / `amzn.in`) and find the **exact same product and variant** across **Flipkart**, **Croma**, and **Myntra**, along with live stock status (`In stock`, `Out of stock`, or `Not listed`).

Built with **FastAPI**, **React + Vite + Tailwind**, a **hybrid multi-tier fetcher** (Direct TLS HTTP → **Firecrawl** & **ScraperAPI** → optional local Playwright), **Serper.dev** discovery, and **Google Gemini** structured + multimodal verification.

---

## Matching Rules

Every match requires **Brand + Model** to match, plus the category-specific attribute:

| Category | Platforms Searched | Must Also Match |
| :--- | :--- | :--- |
| Smartphones | Flipkart, Croma | RAM + Storage |
| Televisions | Flipkart, Croma | Screen size (handles `cm` ↔ `inch` conversion) |
| Sneakers | Flipkart, Myntra | Colour |
| T-shirts, polos and jerseys | Flipkart, Myntra | Colour |

---

## Free-Tier API Keys Setup

Copy `.env.example` to `.env` and fill in your free keys:

1. **Google Gemini API** (`GEMINI_API_KEY`) — [Google AI Studio](https://aistudio.google.com/) (free Flash tier; no credit card).
2. **Serper.dev** (`SERPER_API_KEY`) — [serper.dev](https://serper.dev/) (2,500 free Google queries; no credit card).
3. **Tier-2 Anti-Bot Scrapers** (supports **both**, configure either or both):
   - **Firecrawl** (`FIRECRAWL_API_KEY`) — [firecrawl.dev](https://www.firecrawl.dev/) (1,000 free credits/month).
   - **ScraperAPI** (`SCRAPERAPI_KEY`) — [scraperapi.com](https://www.scraperapi.com/) (1,000 free/month + 5,000 trial credits).
   - Control order via `SCRAPER_PRIORITY=auto | firecrawl_first | scraperapi_first | direct_only`.

---

## Local Development

### 1. Backend (FastAPI)
```bash
cd backend
uv venv --python 3.12
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
uv pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

### 2. Frontend (React + Vite)
```bash
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173`.

### 3. Run Tests
```bash
cd backend
pytest -v
```

---

## Single Hosted Live URL Deployment (Docker)

The root `Dockerfile` builds the React frontend and serves it directly from FastAPI on port `8000` (zero CORS issues, one public URL).

Deploy to **Render** (Web Service → Docker) or **Hugging Face Spaces** (Docker Space), and set `GEMINI_API_KEY`, `SERPER_API_KEY`, and `FIRECRAWL_API_KEY` / `SCRAPERAPI_KEY` in your host's environment variables.

---

## Simple Explanation

See [docs/how-matching-works.md](docs/how-matching-works.md) for the "explain like I'm 5" walkthrough.
