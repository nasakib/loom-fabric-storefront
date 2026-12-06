# Go-Live Checklist — Loom Fabric Storefront (Cash App Pay + Card via Stripe API)

1. **Enable Cash App Pay in Stripe Dashboard**
   - Go to **Stripe Dashboard -> Settings -> Payment methods**.
   - Turn **On** **Cash App Pay** alongside Cards.
   - Copy keys from your Stripe Dashboard (or reuse live keys configured alongside Spotlight Local).

2. **Expose Port `8090` over HTTPS**
   ```powershell
   # Option A: Tailscale Funnel
   tailscale funnel 8090

   # Option B: Cloudflare Tunnel
   cloudflared tunnel --url http://127.0.0.1:8090
   ```
   *(Or deploy directly via the included `Dockerfile` on Railway / Render / Fly.io with `LOOM_LICENSE_PRIVATE_KEY_B64` set in secret env vars.)*

3. **Add the Webhook Endpoint in Stripe**
   - URL: `https://<your-public-domain>/webhooks/stripe`
   - Events:
     - `checkout.session.completed`
     - `checkout.session.async_payment_succeeded`
     - `checkout.session.async_payment_failed`
     - `charge.refunded`

4. **Create `.env`**
   Copy `.env.example` to `.env` and fill:
   ```ini
   STRIPE_SECRET_KEY=sk_live_...
   STRIPE_WEBHOOK_SECRET=whsec_...
   NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY=pk_live_...
   STOREFRONT_PUBLIC_URL=https://<your-public-domain>
   ```

5. **Run & Test**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\run_storefront.ps1
   ```
   Verify `GET /health` reports `stripe_configured: true`, `webhook_configured: true`, and `signing_key_present: true`.
