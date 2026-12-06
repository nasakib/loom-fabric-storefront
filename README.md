# Loom Fabric Storefront

**Automated Cash App Pay & Card Checkout → Instant Offline Ed25519 `.lic` License & Software Bundle Fulfillment.**

Modeled directly on the Stripe API architecture in `spotlight-local` (`STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY`, `NEXT_PUBLIC_URL`, invoice creation, idempotent SQLite WAL fulfillment, and automatic refund/failure revocation) — upgraded with `payment_method_types: ["cashapp", "card"]` and Ed25519 key minting for [nasakib/loom-fabric-enterprise](https://github.com/nasakib/loom-fabric-enterprise).

## Quickstart

```bash
pip install -e ".[dev]"
cp .env.example .env
# Edit .env with your live/sandbox Stripe keys
uvicorn storefront.app:app --host 0.0.0.0 --port 8090
```

Or on Windows:
```powershell
powershell -ExecutionPolicy Bypass -File .\run_storefront.ps1
```

Open `http://127.0.0.1:8090/` for checkout or follow [GO_LIVE_CHECKLIST.md](GO_LIVE_CHECKLIST.md) to connect live Cash App Pay webhooks.

## Tests
```bash
pytest tests/test_storefront_e2e.py -v
```
