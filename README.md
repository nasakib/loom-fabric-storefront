# Loom Fabric Storefront (`v2.1.0`)

**Public Web App, Interactive Sandboxes, Discount / 100%-Off VIP License Codes & Cash App Pay / Card Storefront.**

- **Free Community Edition**: `GET /api/download/community.zip` streams a clean, zero-card evaluation bundle with quickstart launchers.
- **Interactive Demos**: `/api/demo/scrub` (Privacy Airlock PII/PCI/HIPAA redactor) and `/api/demo/simulate-route` (Game-Mode Autopilot simulator).
- **Discount Codes & 100%-Off VIP Keys**: Manage codes at `/admin` (authenticated with `X-Admin-Key: $LOOM_ADMIN_KEY`), share `?code=YOURCODE#pricing` URLs, and let recipients redeem 100%-off codes directly into offline-verified Ed25519 `.lic` keys with zero card required.
- **Cash App Pay & Card Checkout**: Stripe API checkout (`payment_method_types: ["cashapp", "card"]`), idempotent SQLite WAL webhook verification, and refund revocation.

## Local Quickstart

```bash
pip install -e ".[dev]"
cp .env.example .env
uvicorn storefront.app:app --host 0.0.0.0 --port 8090
```

## Tests

```bash
pytest tests/test_storefront_e2e.py -v
```
