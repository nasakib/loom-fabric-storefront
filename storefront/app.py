"""FastAPI Cash App Pay & Card Storefront aligned with Spotlight Local's Stripe API."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
import httpx
from pydantic import BaseModel, Field

from storefront.catalog import TIERS, list_tiers
from storefront.emailer import send_fulfillment_email
from storefront.licensing import issue_license, signing_key_available
from storefront.orders import OrderStore
from storefront.packager import build_customer_bundle_zip
from storefront.stripe_api import (
    create_checkout_session,
    get_stripe_publishable_key,
    get_stripe_secret_key,
    get_stripe_webhook_secret,
    verify_stripe_signature,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

app = FastAPI(
    title="Loom Fabric Storefront (Cash App Pay & Card via Stripe API)",
    version="1.0.0",
    description="Automated Stripe/Cash App Pay checkout with instant Ed25519 .lic key minting and software delivery",
)

_store_cache: Dict[str, OrderStore] = {}


def _resolve_db_path() -> Path:
    env_p = os.environ.get("LOOM_STOREFRONT_DB", "").strip()
    if env_p:
        return Path(env_p)
    return REPO_ROOT / "data" / "storefront.db"


def _get_order_store() -> OrderStore:
    db_path = _resolve_db_path()
    key = str(db_path.resolve()) if db_path.exists() else str(db_path)
    store = _store_cache.get(key)
    if store is None:
        store = OrderStore(db_path=db_path)
        _store_cache[key] = store
    return store


def _resolve_enterprise_repo() -> Optional[Path]:
    env_dir = os.environ.get("LOOM_ENTERPRISE_REPO_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    sibling = REPO_ROOT.parent / "loom-fabric-enterprise"
    if (sibling / "loom_enterprise" / "gateway" / "app.py").exists():
        return sibling
    return None


def _public_base_url(request: Request) -> str:
    configured = (
        os.environ.get("STOREFRONT_PUBLIC_URL", "").strip()
        or os.environ.get("NEXT_PUBLIC_URL", "").strip()
    )
    return (configured or str(request.base_url)).rstrip("/")


class CheckoutRequest(BaseModel):
    tier_id: str
    org: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=5, max_length=180)


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ONLINE",
        "service": "Loom Fabric Storefront",
        "stripe_configured": bool(get_stripe_secret_key()),
        "webhook_configured": bool(get_stripe_webhook_secret()),
        "publishable_key_configured": bool(get_stripe_publishable_key()),
        "signing_key_present": signing_key_available(),
        "local_enterprise_repo": _resolve_enterprise_repo() is not None,
    }


@app.get("/api/tiers")
def get_tiers() -> Dict[str, Any]:
    return {"tiers": list_tiers()}


@app.post("/api/checkout")
def start_checkout(req: CheckoutRequest, request: Request) -> Dict[str, Any]:
    tier = TIERS.get(req.tier_id.strip())
    if tier is None:
        raise HTTPException(status_code=400, detail=f"Unknown tier_id '{req.tier_id}'.")
    if "@" not in req.email or "." not in req.email.split("@", 1)[-1]:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    stripe_key = get_stripe_secret_key()
    if not stripe_key:
        raise HTTPException(
            status_code=503,
            detail="STRIPE_SECRET_KEY is not configured yet. See GO_LIVE_CHECKLIST.md.",
        )

    store = _get_order_store()
    order = store.create_order(
        tier_id=tier["tier_id"],
        amount_cents=int(tier["amount_cents"]),
        currency=str(tier["currency"]),
        customer_org=req.org.strip(),
        customer_email=req.email.strip(),
    )

    public_base = _public_base_url(request)
    success_url = f"{public_base}/success?order_id={order['order_id']}&token={order['download_token']}"
    cancel_url = f"{public_base}/?canceled=1"

    try:
        session = create_checkout_session(
            stripe_secret_key=stripe_key,
            order_id=order["order_id"],
            tier=tier,
            customer_org=order["customer_org"],
            customer_email=order["customer_email"],
            success_url=success_url,
            cancel_url=cancel_url,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Stripe Checkout session creation failed: {exc}") from exc

    session_id = str(session.get("id") or "")
    checkout_url = str(session.get("url") or "")
    if session_id:
        store.attach_stripe_session(order["order_id"], session_id)

    return {
        "order_id": order["order_id"],
        "checkout_url": checkout_url,
        "stripe_session_id": session_id,
        "tier": tier["tier_id"],
        "amount_cents": order["amount_cents"],
    }


@app.post("/webhooks/stripe")
async def stripe_webhook(request: Request) -> Dict[str, Any]:
    webhook_secret = get_stripe_webhook_secret()
    if not webhook_secret:
        raise HTTPException(status_code=503, detail="STRIPE_WEBHOOK_SECRET is not configured.")

    payload = await request.body()
    sig_header = request.headers.get("Stripe-Signature", "")
    if not verify_stripe_signature(payload, sig_header, webhook_secret):
        raise HTTPException(status_code=400, detail="Invalid or expired Stripe-Signature header.")

    try:
        event = json.loads(payload.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Malformed webhook JSON payload.") from exc

    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "")
    if not event_id:
        raise HTTPException(status_code=400, detail="Missing Stripe event id.")

    store = _get_order_store()
    if store.is_webhook_processed(event_id):
        return {"received": True, "already_processed": True, "event_id": event_id}

    obj = (event.get("data") or {}).get("object") or {}
    metadata = obj.get("metadata") or {}
    order_id = str(obj.get("client_reference_id") or metadata.get("orderId") or metadata.get("order_id") or "").strip()
    session_id = str(obj.get("id") or "").strip()
    payment_intent = str(obj.get("payment_intent") or "").strip()

    order = store.get_order(order_id) if order_id else None
    if order is None and session_id:
        order = store.get_order_by_session(session_id)
    if order is None and payment_intent:
        order = store.get_order_by_payment_intent(payment_intent)

    if event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        if order is None:
            raise HTTPException(status_code=404, detail="Order matching webhook session not found.")

        payment_status = str(obj.get("payment_status") or "").lower()
        if payment_status != "paid":
            return {"received": True, "fulfilled": False, "order_id": order["order_id"], "reason": f"payment_status={payment_status}"}

        amount_total = obj.get("amount_total")
        if amount_total is None or int(amount_total) < int(order["amount_cents"]):
            raise HTTPException(status_code=400, detail="Underpaid checkout session.")

        tier = TIERS.get(order["tier_id"])
        if tier is None:
            raise HTTPException(status_code=500, detail=f"Configured tier '{order['tier_id']}' missing.")

        license_doc = issue_license(
            org=order["customer_org"],
            product=tier["product"],
            tier=tier["tier"],
            max_nodes=int(tier["max_nodes"]),
            max_gpus=int(tier["max_gpus"]),
            features=list(tier["features"]),
            days=int(tier["days"]),
        )
        updated = store.fulfill_order(
            order_id=order["order_id"],
            event_id=event_id,
            event_type=event_type,
            payment_intent=payment_intent,
            license_doc=license_doc,
        )

        public_base = _public_base_url(request)
        download_page_url = f"{public_base}/success?order_id={order['order_id']}&token={order['download_token']}"
        if send_fulfillment_email(
            to_email=order["customer_email"],
            customer_org=order["customer_org"],
            order_id=order["order_id"],
            tier_name=tier["name"],
            download_page_url=download_page_url,
            license_json=updated["license_json"] or json.dumps(license_doc, indent=2),
        ):
            store.mark_email_sent(order["order_id"])

        return {"received": True, "fulfilled": True, "order_id": order["order_id"], "status": "paid_fulfilled"}

    if event_type == "checkout.session.async_payment_failed":
        if order is not None:
            store.set_order_status(order_id=order["order_id"], status="failed", event_id=event_id, event_type=event_type)
            return {"received": True, "order_id": order["order_id"], "status": "failed"}
        store.record_webhook_event(event_id, event_type)
        return {"received": True, "ignored": True, "event_type": event_type}

    if event_type == "charge.refunded":
        if order is not None:
            store.set_order_status(order_id=order["order_id"], status="refunded", event_id=event_id, event_type=event_type)
            return {"received": True, "order_id": order["order_id"], "status": "refunded"}
        store.record_webhook_event(event_id, event_type)
        return {"received": True, "ignored": True, "event_type": event_type}

    return {"received": True, "ignored": True, "event_type": event_type}


def _authorize_order(order_id: str, token: str, *, require_paid: bool = False) -> Dict[str, Any]:
    store = _get_order_store()
    order = store.get_order(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    if not store.verify_download_token(order, token):
        raise HTTPException(status_code=403, detail="Invalid order download token.")
    if require_paid and order["status"] != "paid_fulfilled":
        raise HTTPException(status_code=402, detail=f"Order status '{order['status']}' is not eligible for download.")
    return order


@app.get("/api/orders/{order_id}")
def get_order_status(order_id: str, token: str = Query(...)) -> Dict[str, Any]:
    order = _authorize_order(order_id, token, require_paid=False)
    tier = TIERS.get(order["tier_id"], {})
    lic_summary = None
    if order["status"] == "paid_fulfilled" and order.get("license_json"):
        lic_payload = json.loads(order["license_json"]).get("payload", {})
        lic_summary = {
            "org": lic_payload.get("org"),
            "product": lic_payload.get("product"),
            "tier": lic_payload.get("tier"),
            "features": lic_payload.get("features"),
            "max_nodes": lic_payload.get("max_nodes"),
            "max_gpus": lic_payload.get("max_gpus"),
            "expires_at": lic_payload.get("expires_at"),
        }

    return {
        "order_id": order["order_id"],
        "status": order["status"],
        "tier_id": order["tier_id"],
        "tier_name": tier.get("name", order["tier_id"]),
        "customer_org": order["customer_org"],
        "customer_email": order["customer_email"],
        "email_sent": order["email_sent"],
        "license_summary": lic_summary,
        "license_download_url": (
            f"/api/download/{order['order_id']}/license.lic?token={token}"
            if order["status"] == "paid_fulfilled"
            else None
        ),
        "bundle_download_url": (
            f"/api/download/{order['order_id']}/bundle.zip?token={token}"
            if order["status"] == "paid_fulfilled"
            else None
        ),
    }


@app.get("/api/download/{order_id}/license.lic")
def download_license(order_id: str, token: str = Query(...)) -> Response:
    order = _authorize_order(order_id, token, require_paid=True)
    lic_raw = order.get("license_json") or ""
    if not lic_raw:
        raise HTTPException(status_code=500, detail="License payload missing.")
    return Response(
        content=lic_raw,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="loom-enterprise-{order_id}.lic"'},
    )


@app.get("/api/download/{order_id}/bundle.zip")
def download_bundle(order_id: str, token: str = Query(...)) -> Response:
    order = _authorize_order(order_id, token, require_paid=True)
    lic_raw = order.get("license_json") or ""
    if not lic_raw:
        raise HTTPException(status_code=500, detail="License payload missing.")
    zip_bytes = build_customer_bundle_zip(
        enterprise_repo=_resolve_enterprise_repo(),
        license_json=lic_raw,
        order_id=order["order_id"],
        customer_org=order["customer_org"],
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="loom-fabric-enterprise-{order_id}.zip"'},
    )


@app.get("/", response_class=HTMLResponse)
def storefront_home() -> HTMLResponse:
    return HTMLResponse(r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Loom Fabric Enterprise — Cash App Pay &amp; Card Storefront</title>
<style>
  :root { --bg:#070b14; --card:#0e1627; --border:#1e293b; --cash:#00d632; --accent:#38bdf8; --text:#e2e8f0; --muted:#94a3b8; }
  * { box-sizing: border-box; }
  body { font-family: Inter, Segoe UI, system-ui, sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 24px; }
  .wrap { max-width: 1080px; margin: 0 auto; }
  .hdr { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 20px; }
  .title { font-size: 24px; font-weight: 800; color: #f8fafc; }
  .sub { font-size: 13px; color: var(--muted); margin-top: 4px; }
  .badge { display: inline-block; padding: 5px 11px; border-radius: 999px; font-size: 11px; font-weight: 700; border: 1px solid #334155; background: var(--card); }
  .badge.cash { border-color: rgba(0,214,50,.55); color: #4ade80; }
  .badge.warn { border-color: rgba(245,158,11,.55); color: #fbbf24; }
  .tiers { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 14px; margin-bottom: 20px; }
  .tier { background: var(--card); border: 2px solid var(--border); border-radius: 12px; padding: 16px; cursor: pointer; transition: border-color .15s; }
  .tier.sel { border-color: var(--cash); }
  .tier-name { font-size: 14px; font-weight: 800; color: #f8fafc; }
  .tier-price { font-size: 22px; font-weight: 800; color: #4ade80; margin: 8px 0 6px; }
  .tier-desc { font-size: 12px; color: var(--muted); line-height: 1.45; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 20px; }
  .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 14px; margin-bottom: 14px; }
  label { display: block; font-size: 11px; font-weight: 700; text-transform: uppercase; color: var(--muted); margin-bottom: 6px; }
  input { width: 100%; background: #030712; color: var(--text); border: 1px solid #334155; border-radius: 8px; padding: 10px 12px; font-size: 13px; }
  button.buy { background: var(--cash); color: #052e16; border: none; border-radius: 8px; padding: 12px 22px; font-size: 14px; font-weight: 800; cursor: pointer; }
  button.buy:disabled { opacity: .6; cursor: not-allowed; }
  .msg { font-size: 12px; color: var(--muted); margin-top: 10px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="hdr">
    <div>
      <div class="title">Loom Fabric Enterprise — Instant License &amp; Software</div>
      <div class="sub">Pay with Cash App Pay or Card &rarr; Automatic Ed25519 `.lic` Key &amp; Pre-Activated Installer ZIP</div>
    </div>
    <div>
      <span class="badge cash" id="cash-pill">Cash App Pay + Card Enabled</span>
      <span class="badge" id="ready-pill">Checking Checkout...</span>
    </div>
  </div>

  <div class="tiers" id="tier-grid"></div>

  <div class="card">
    <div class="form-grid">
      <div>
        <label for="org-in">Organization / Buyer Name (Printed Inside Signed Key)</label>
        <input id="org-in" type="text" placeholder="Acme Health Systems" />
      </div>
      <div>
        <label for="email-in">Delivery Email</label>
        <input id="email-in" type="email" placeholder="security@acme.com" />
      </div>
    </div>
    <button class="buy" id="buy-btn" onclick="startCheckout()">Pay with Cash App Pay / Card</button>
    <div class="msg" id="buy-msg">Select a plan and enter your organization details.</div>
  </div>
</div>

<script>
let selectedTier = 'team_pro_monthly';

async function initStore() {
  const [health, tiersData] = await Promise.all([
    fetch('/health').then(r => r.json()),
    fetch('/api/tiers').then(r => r.json())
  ]);

  const rp = document.getElementById('ready-pill');
  if (health.stripe_configured && health.webhook_configured && health.signing_key_present) {
    rp.innerText = 'Automated Fulfillment Ready';
    rp.className = 'badge cash';
  } else {
    rp.innerText = 'Configure Stripe Keys (.env)';
    rp.className = 'badge warn';
  }

  const grid = document.getElementById('tier-grid');
  grid.innerHTML = (tiersData.tiers || []).map(t => (
    '<div class="tier ' + (t.tier_id === selectedTier ? 'sel' : '') + '" onclick="pickTier(\'' + t.tier_id + '\', this)">' +
    '<div class="tier-name">' + t.name + '</div>' +
    '<div class="tier-price">' + t.billing_label + '</div>' +
    '<div class="tier-desc">' + t.summary + '</div>' +
    '</div>'
  )).join('');
}

function pickTier(tierId, el) {
  selectedTier = tierId;
  document.querySelectorAll('.tier').forEach(node => node.classList.remove('sel'));
  if (el) el.classList.add('sel');
}

async function startCheckout() {
  const org = document.getElementById('org-in').value.trim();
  const email = document.getElementById('email-in').value.trim();
  const msg = document.getElementById('buy-msg');
  const btn = document.getElementById('buy-btn');
  if (org.length < 2 || !email.includes('@')) {
    msg.innerText = 'Enter both your organization name and a valid email address.';
    return;
  }
  btn.disabled = true;
  msg.innerText = 'Creating Stripe Cash App Pay session...';
  const res = await fetch('/api/checkout', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({tier_id: selectedTier, org, email})
  });
  const body = await res.json();
  if (!res.ok) {
    btn.disabled = false;
    msg.innerText = 'Error (' + res.status + '): ' + (body.detail || 'Checkout failed');
    return;
  }
  if (body.checkout_url) {
    window.location.href = body.checkout_url;
  } else {
    btn.disabled = false;
    msg.innerText = 'Order created (' + body.order_id + '), missing redirect URL.';
  }
}

initStore();
</script>
</body>
</html>""")


@app.get("/success", response_class=HTMLResponse)
def fulfillment_page() -> HTMLResponse:
    return HTMLResponse(r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Order Fulfillment — Loom Fabric Enterprise</title>
<style>
  body { font-family: Inter, Segoe UI, system-ui, sans-serif; background: #070b14; color: #e2e8f0; margin: 0; padding: 28px; }
  .wrap { max-width: 780px; margin: 0 auto; background: #0e1627; border: 1px solid #1e293b; border-radius: 12px; padding: 24px; }
  h1 { margin-top: 0; font-size: 22px; color: #f8fafc; }
  .sub { font-size: 13px; color: #94a3b8; margin-bottom: 18px; }
  .btns { display: flex; flex-wrap: wrap; gap: 12px; margin: 18px 0; }
  a.btn { display: inline-block; padding: 11px 18px; border-radius: 8px; font-weight: 800; font-size: 13px; text-decoration: none; }
  a.primary { background: #00d632; color: #052e16; }
  a.sec { background: #2563eb; color: #fff; }
  pre { background: #030712; border: 1px solid #1e293b; border-radius: 8px; padding: 12px; font-size: 12px; overflow: auto; }
</style>
</head>
<body>
<div class="wrap">
  <h1 id="hdr-title">Confirming Payment &amp; Minting License Key...</h1>
  <div class="sub" id="status-line">Waiting for Stripe webhook verification. This page refreshes automatically.</div>
  <div class="btns" id="dl-btns" style="display:none;">
    <a class="btn primary" id="dl-bundle" href="#">Download Software + Key (.zip)</a>
    <a class="btn sec" id="dl-lic" href="#">Download Signed Key Only (license.lic)</a>
  </div>
  <pre id="details-box">Loading order state...</pre>
</div>

<script>
const params = new URLSearchParams(window.location.search);
const orderId = params.get('order_id') || '';
const token = params.get('token') || '';

async function pollOrder() {
  if (!orderId || !token) {
    document.getElementById('hdr-title').innerText = 'Missing order credentials';
    document.getElementById('status-line').innerText = 'Check the confirmation link from your checkout session.';
    return;
  }
  const res = await fetch('/api/orders/' + encodeURIComponent(orderId) + '?token=' + encodeURIComponent(token));
  const body = await res.json();
  if (!res.ok) {
    document.getElementById('hdr-title').innerText = 'Order Lookup Error (' + res.status + ')';
    document.getElementById('details-box').innerText = JSON.stringify(body, null, 2);
    return;
  }
  document.getElementById('details-box').innerText = JSON.stringify(body, null, 2);
  if (body.status === 'paid_fulfilled') {
    document.getElementById('hdr-title').innerText = 'Payment Verified — Key & Software Ready';
    document.getElementById('status-line').innerText = 'Signed offline Ed25519 key minted for ' + body.customer_org + ' (' + body.tier_name + ').';
    document.getElementById('dl-bundle').href = body.bundle_download_url;
    document.getElementById('dl-lic').href = body.license_download_url;
    document.getElementById('dl-btns').style.display = 'flex';
    return;
  }
  if (body.status === 'failed' || body.status === 'refunded') {
    document.getElementById('hdr-title').innerText = 'Order ' + body.status.toUpperCase();
    document.getElementById('status-line').innerText = 'Downloads are disabled for this order status.';
    return;
  }
  setTimeout(pollOrder, 2000);
}

pollOrder();
</script>
</body>
</html>""")
