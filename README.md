# Rakshak UPI — "Pause before you pay."

A multimodal, multi-agent UPI payment inspection system built with **FastAPI**, **Gemini 2.5 Flash (`google-genai`)**, and real-time deterministic + network telemetry (`httpx`). Rakshak UPI inspects suspicious payment requests across **SMS / WhatsApp text**, **UPI ID / VPA**, and **Screenshot / QR images** before money leaves a user's account.

## Architecture (`CAPTURE → UNDERSTAND → CROSS-CHECK → EXPLAIN`)

- **Stage 01 — CAPTURE (`tools/realtime_checks.py`):** Deterministic VPA syntax/lure audit, urgency & PIN/QR trap detection, `upi://pay` URI extraction, and concurrent live network checks (Google Safe Browsing v4, Google DNS-over-HTTPS, optional external UPI risk webhook).
- **Stage 02 — UNDERSTAND (`extractor_agent`):** Multimodal Gemini 2.5 Flash structured extraction across text, VPA, telemetry, and screenshots/QR images.
- **Stage 03 — CROSS-CHECK (`intent_agent` ∥ `verifier_agent`):** Parallel social-engineering analysis and handle/link/cross-modal verification via `asyncio.gather`.
- **Stage 04 — EXPLAIN (`advisor_agent`):** Multi-signal calibrated risk score (`0–100`), risk level (`LOW` / `MEDIUM` / `HIGH`), primary safe action (`VERIFY_INDEPENDENTLY` / `DO_NOT_PAY` / `REPORT_AND_BLOCK`), India Cyber Crime Helpline `1930` / `cybercrime.gov.in` guidance, and inspectable `AgentTrace`.

> Note: If `GEMINI_API_KEY` is not yet configured in `.env`, the app transparently runs in **Local Deterministic Mode** (running Stage 01 checks + calibrated local heuristics) and immediately upgrades to live **Gemini 2.5 Flash** as soon as you add `GEMINI_API_KEY` in `.env` or the UI header.

## Local Setup

```bash
cd upi
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate
pip install -r requirements.txt
# Add your GEMINI_API_KEY inside .env
uvicorn main:app --reload --port 8080
```

Open [http://localhost:8080](http://localhost:8080) in your browser.

## Deploy to Google Cloud Run

```bash
gcloud run deploy rakshak-upi \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --set-env-vars "GEMINI_API_KEY=your_gemini_api_key"
```
