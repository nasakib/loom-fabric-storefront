"""Loom Fabric Web App & Storefront: Interactive Sandboxes, Free Community Download, PWA & Cash App Pay."""

from __future__ import annotations

import html
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
import httpx
from pydantic import BaseModel, Field

from storefront.assets import (
    ICON_SVG,
    SERVICE_WORKER_JS,
    build_manifest,
    build_robots_txt,
    build_sitemap_xml,
    render_icon_png,
    render_og_card_png,
)
from storefront.catalog import TIERS, list_tiers
from storefront.demo_engine import MAX_DEMO_CHARS, run_live_scrub_demo, simulate_autopilot_route
from storefront.emailer import send_fulfillment_email
from storefront.licensing import issue_license, signing_key_available
from storefront.orders import OrderStore
from storefront.packager import build_community_free_zip, build_customer_bundle_zip
from storefront.stripe_api import (
    create_checkout_session,
    get_stripe_publishable_key,
    get_stripe_secret_key,
    get_stripe_webhook_secret,
    verify_stripe_signature,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_VERSION = "2.0.0"

app = FastAPI(
    title="Loom Fabric — Invisible AI Mesh & Enterprise Gateway",
    version=APP_VERSION,
    description=(
        "Zero-FPS-drop multi-PC AI mesh for gamers & builders, plus zero-trust PII airlock "
        "with instant Cash App Pay / Card Ed25519 .lic fulfillment."
    ),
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
    if configured:
        return configured.rstrip("/")
    fwd_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    fwd_host = (request.headers.get("x-forwarded-host", "") or request.headers.get("host", "")).split(",")[0].strip()
    if fwd_proto and fwd_host:
        return f"{fwd_proto}://{fwd_host}".rstrip("/")
    return str(request.base_url).rstrip("/")


class CheckoutRequest(BaseModel):
    tier_id: str
    org: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=5, max_length=180)


class ScrubDemoRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_DEMO_CHARS)
    policy: str = Field(default="standard")


class RouteSimRequest(BaseModel):
    scenario: str = Field(default="cyberpunk_gaming")
    routing_mode: str = Field(default="auto")
    workload: str = Field(default="chat_7b")


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ONLINE",
        "version": APP_VERSION,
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


@app.post("/api/demo/scrub")
def api_demo_scrub(req: ScrubDemoRequest) -> Dict[str, Any]:
    return run_live_scrub_demo(req.text, policy=req.policy)


@app.post("/api/demo/simulate-route")
def api_demo_simulate_route(req: RouteSimRequest) -> Dict[str, Any]:
    return simulate_autopilot_route(
        scenario=req.scenario,
        routing_mode=req.routing_mode,
        workload=req.workload,
    )


@app.get("/api/download/community.zip")
def download_community_free() -> Response:
    try:
        zip_bytes = build_community_free_zip(enterprise_repo=_resolve_enterprise_repo())
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Unable to fetch upstream release archive: {exc}") from exc
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="loom-fabric-community-free.zip"',
            "Cache-Control": "public, max-age=300",
        },
    )


@app.get("/og-card.png")
def og_card_png() -> Response:
    return Response(
        content=render_og_card_png(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/icon-192.png")
def icon_192_png() -> Response:
    return Response(
        content=render_icon_png(192),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/icon-512.png")
def icon_512_png() -> Response:
    return Response(
        content=render_icon_png(512),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/icon.svg")
def icon_svg() -> Response:
    return Response(
        content=ICON_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/manifest.webmanifest")
def web_manifest(request: Request) -> JSONResponse:
    return JSONResponse(
        content=build_manifest(_public_base_url(request)),
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/sw.js")
def service_worker() -> Response:
    return Response(
        content=SERVICE_WORKER_JS,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/robots.txt")
def robots_txt(request: Request) -> PlainTextResponse:
    return PlainTextResponse(build_robots_txt(_public_base_url(request)))


@app.get("/sitemap.xml")
def sitemap_xml(request: Request) -> Response:
    return Response(content=build_sitemap_xml(_public_base_url(request)), media_type="application/xml")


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
            detail="Live card/Cash App checkout is awaiting Stripe key activation on this host. Try the Free Community Edition or check back shortly.",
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
    cancel_url = f"{public_base}/?canceled=1#pricing"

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


_HOME_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Loom Fabric — Run Private AI Across Every PC Without Dropping a Frame</title>
<meta name="description" content="Zero-click local AI mesh for gamers and builders, plus a zero-trust PII airlock gateway with offline Ed25519 licensing. Free Community Edition + instant Cash App Pay." />
<meta name="theme-color" content="#070b14" />
<link rel="manifest" href="/manifest.webmanifest" />
<link rel="icon" type="image/svg+xml" href="/icon.svg" />
<link rel="apple-touch-icon" href="/icon-192.png" />

<meta property="og:type" content="website" />
<meta property="og:title" content="Loom Fabric — Invisible AI Mesh for Gamers &amp; Enterprise Teams" />
<meta property="og:description" content="Game-aware autopilot AI compute across your PCs with 0 FPS loss, zero-trust PII scrubbing, and 1-command startup on localhost:8088." />
<meta property="og:url" content="__PUBLIC_BASE_URL__/" />
<meta property="og:image" content="__PUBLIC_BASE_URL__/og-card.png" />
<meta property="og:image:width" content="1200" />
<meta property="og:image:height" content="630" />

<meta name="twitter:card" content="summary_large_image" />
<meta name="twitter:title" content="Loom Fabric — Invisible AI Mesh &amp; Zero-Trust Gateway" />
<meta name="twitter:description" content="Offload LLMs while gaming without dropping frames, or lock down PII/HIPAA/PCI prompts locally. Free download + Cash App Pay Pro keys." />
<meta name="twitter:image" content="__PUBLIC_BASE_URL__/og-card.png" />

<style>
  :root {
    --bg: #070b14;
    --bg2: #0b1120;
    --card: #0f172a;
    --card2: #111c33;
    --border: #1e293b;
    --cash: #00d632;
    --cash-dark: #052e16;
    --cyan: #38bdf8;
    --purple: #a78bfa;
    --amber: #fbbf24;
    --danger: #f87171;
    --text: #e2e8f0;
    --muted: #94a3b8;
  }
  * { box-sizing: border-box; }
  html { scroll-behavior: smooth; }
  body {
    margin: 0;
    font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: radial-gradient(circle at 15% 10%, rgba(56, 189, 248, 0.08), transparent 40%),
                radial-gradient(circle at 85% 5%, rgba(0, 214, 50, 0.07), transparent 36%),
                var(--bg);
    color: var(--text);
    line-height: 1.55;
  }
  a { color: var(--cyan); text-decoration: none; }
  .wrap { max-width: 1140px; margin: 0 auto; padding: 0 20px; }

  /* Sticky Top Nav */
  .nav {
    position: sticky; top: 0; z-index: 40;
    background: rgba(7, 11, 20, 0.88);
    backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border);
  }
  .nav-inner {
    display: flex; align-items: center; justify-content: space-between;
    gap: 16px; min-height: 64px; flex-wrap: wrap; padding: 8px 0;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 800; font-size: 17px; color: #f8fafc; }
  .brand img { width: 32px; height: 32px; border-radius: 8px; }
  .nav-links { display: flex; align-items: center; gap: 18px; flex-wrap: wrap; font-size: 13px; font-weight: 600; }
  .nav-links a { color: var(--muted); transition: color .15s; }
  .nav-links a:hover { color: #f8fafc; }
  .nav-cta { display: flex; align-items: center; gap: 10px; }

  /* Buttons */
  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 8px;
    padding: 11px 18px; border-radius: 10px; font-size: 13px; font-weight: 800;
    border: 1px solid transparent; cursor: pointer; transition: transform .12s, opacity .15s, border-color .15s;
  }
  .btn:hover { transform: translateY(-1px); }
  .btn:disabled { opacity: .55; cursor: not-allowed; transform: none; }
  .btn-cash { background: var(--cash); color: var(--cash-dark); }
  .btn-cyan { background: linear-gradient(135deg, #0ea5e9, #2563eb); color: #f8fafc; }
  .btn-ghost { background: var(--card); color: var(--text); border-color: #334155; }
  .btn-sm { padding: 8px 13px; font-size: 12px; border-radius: 8px; }

  /* Hero */
  .hero { padding: 56px 0 42px; text-align: center; }
  .pill-row { display: flex; justify-content: center; gap: 8px; flex-wrap: wrap; margin-bottom: 18px; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 5px 12px; border-radius: 999px; font-size: 11px; font-weight: 700;
    background: var(--card); border: 1px solid #334155; color: var(--muted);
  }
  .pill.green { border-color: rgba(0, 214, 50, .45); color: #4ade80; }
  .pill.cyan { border-color: rgba(56, 189, 248, .45); color: var(--cyan); }
  .hero h1 {
    font-size: clamp(32px, 5vw, 54px); line-height: 1.08; letter-spacing: -0.025em;
    margin: 0 auto 16px; max-width: 880px; color: #f8fafc; font-weight: 900;
  }
  .hero h1 span {
    background: linear-gradient(90deg, var(--cash), var(--cyan));
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
  }
  .hero p.lead {
    max-width: 720px; margin: 0 auto 28px; color: var(--muted); font-size: 17px;
  }
  .hero-actions { display: flex; justify-content: center; gap: 12px; flex-wrap: wrap; margin-bottom: 30px; }
  .metrics-strip {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
    gap: 12px; max-width: 920px; margin: 0 auto; text-align: left;
  }
  .metric-box {
    background: rgba(15, 23, 42, 0.85); border: 1px solid var(--border);
    border-radius: 12px; padding: 14px 16px;
  }
  .metric-val { font-size: 20px; font-weight: 900; color: #f8fafc; }
  .metric-lbl { font-size: 12px; color: var(--muted); margin-top: 2px; }

  /* Sections */
  section { padding: 44px 0; border-top: 1px solid rgba(30, 41, 59, 0.7); }
  .sec-head { margin-bottom: 24px; }
  .sec-kicker { font-size: 11px; font-weight: 800; letter-spacing: .09em; text-transform: uppercase; color: var(--cyan); margin-bottom: 6px; }
  .sec-title { font-size: clamp(22px, 3vw, 32px); font-weight: 900; color: #f8fafc; margin: 0 0 8px; }
  .sec-sub { color: var(--muted); font-size: 14px; max-width: 680px; margin: 0; }

  /* Two-column audience & 3-step grid */
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; }
  .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 14px; }
  .card {
    background: var(--card); border: 1px solid var(--border);
    border-radius: 14px; padding: 22px;
  }
  .card h3 { margin: 0 0 8px; font-size: 18px; color: #f8fafc; }
  .card ul { margin: 12px 0 0; padding-left: 18px; color: var(--muted); font-size: 13px; }
  .card li { margin-bottom: 6px; }
  .step-num {
    display: inline-flex; width: 28px; height: 28px; align-items: center; justify-content: center;
    border-radius: 8px; background: rgba(56, 189, 248, .15); color: var(--cyan);
    font-weight: 900; font-size: 13px; margin-bottom: 10px;
  }

  /* Interactive Sandbox Tabs */
  .tab-bar { display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 16px; }
  .tab-btn {
    background: var(--card); color: var(--muted); border: 1px solid var(--border);
    border-radius: 10px; padding: 10px 16px; font-size: 13px; font-weight: 800; cursor: pointer;
  }
  .tab-btn.active { border-color: var(--cyan); color: #f8fafc; background: var(--card2); }
  .preset-row { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; align-items: center; }
  .chip {
    background: #0b1325; border: 1px solid #334155; color: var(--text);
    border-radius: 8px; padding: 6px 11px; font-size: 12px; font-weight: 700; cursor: pointer;
  }
  .chip.active { border-color: var(--cash); color: #4ade80; }
  textarea, input, select {
    width: 100%; background: #030712; color: var(--text);
    border: 1px solid #334155; border-radius: 9px; padding: 10px 12px; font-size: 13px;
    font-family: inherit;
  }
  textarea { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; min-height: 125px; resize: vertical; }
  label { display: block; font-size: 11px; font-weight: 800; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin-bottom: 6px; }
  .out-box {
    background: #030712; border: 1px solid #1e293b; border-radius: 10px;
    padding: 12px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px; white-space: pre-wrap; word-break: break-word; min-height: 125px;
  }
  .bar-track { height: 10px; background: #030712; border: 1px solid #1e293b; border-radius: 999px; overflow: hidden; margin-top: 6px; }
  .bar-fill { height: 100%; background: linear-gradient(90deg, var(--cash), var(--cyan)); transition: width .25s ease; }
  .bar-fill.hot { background: linear-gradient(90deg, #f59e0b, #ef4444); }

  /* Free download & Install */
  .code-line {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    background: #030712; border: 1px solid #1e293b; border-radius: 9px; padding: 10px 12px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px;
    overflow-x: auto; margin-top: 8px;
  }

  /* Pricing */
  .tiers { display: grid; grid-template-columns: repeat(auto-fit, minmax(215px, 1fr)); gap: 14px; margin-bottom: 22px; }
  .tier {
    background: var(--card); border: 2px solid var(--border); border-radius: 14px; padding: 18px;
    cursor: pointer; transition: border-color .15s, transform .12s; position: relative;
  }
  .tier:hover { transform: translateY(-2px); }
  .tier.sel { border-color: var(--cash); background: #0e1c26; }
  .tier-tag {
    display: inline-block; font-size: 10px; font-weight: 800; text-transform: uppercase;
    padding: 3px 8px; border-radius: 999px; background: rgba(0, 214, 50, .16); color: #4ade80;
    margin-bottom: 8px;
  }
  .tier-name { font-size: 15px; font-weight: 800; color: #f8fafc; }
  .tier-price { font-size: 22px; font-weight: 900; color: #4ade80; margin: 8px 0 6px; }
  .tier-desc { font-size: 12px; color: var(--muted); }
  .checkout-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }

  /* FAQ */
  details.faq {
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    padding: 14px 18px; margin-bottom: 10px;
  }
  details.faq summary { cursor: pointer; font-weight: 800; color: #f8fafc; font-size: 14px; }
  details.faq p { margin: 10px 0 0; color: var(--muted); font-size: 13px; }

  footer {
    border-top: 1px solid var(--border); padding: 28px 0 42px;
    color: var(--muted); font-size: 12px; display: flex; flex-wrap: wrap; justify-content: space-between; gap: 12px;
  }
  .hidden { display: none !important; }
  .status-banner {
    padding: 10px 14px; border-radius: 10px; font-size: 12px; font-weight: 700;
    border: 1px solid #334155; background: #091224; margin-bottom: 16px;
  }
  .status-banner.ok { border-color: rgba(0, 214, 50, .5); color: #4ade80; }
  .status-banner.warn { border-color: rgba(251, 191, 36, .45); color: #fde68a; }
</style>
</head>
<body>

<nav class="nav">
  <div class="wrap nav-inner">
    <a class="brand" href="#">
      <img src="/icon.svg" alt="Loom Fabric" />
      <span>Loom Fabric</span>
    </a>
    <div class="nav-links">
      <a href="#sandbox">Live Demo</a>
      <a href="#audiences">Gamers &amp; Teams</a>
      <a href="#download">Free Download</a>
      <a href="#pricing">Pricing</a>
      <a href="#lookup">Order Lookup</a>
      <a href="#faq">FAQ</a>
    </div>
    <div class="nav-cta">
      <button class="btn btn-ghost btn-sm hidden" id="install-pwa-btn" type="button">Install App</button>
      <a class="btn btn-cash btn-sm" href="#download">Download Free</a>
    </div>
  </div>
</nav>

<main class="wrap">
  <header class="hero">
    <div class="pill-row">
      <span class="pill green">v__APP_VERSION__ Live Web App</span>
      <span class="pill cyan">OpenAI-Compatible :8088/v1</span>
      <span class="pill">Zero-Click LAN + Tailscale Mesh</span>
      <span class="pill green">Cash App Pay + Card</span>
    </div>
    <h1>Run Private AI Across Every PC — <span>Zero Dropped Frames</span></h1>
    <p class="lead">
      Turn every Windows, Mac, and Linux computer you own into one invisible GPU &amp; RAM fabric.
      Play games at max FPS while idle machines handle LLM work, and lock sensitive HIPAA/PCI data inside a local PII Airlock before anything leaves your network.
    </p>
    <div class="hero-actions">
      <a class="btn btn-cash" href="#download">Download Free Community Edition</a>
      <a class="btn btn-cyan" href="#sandbox">Try Interactive Live Demo</a>
      <a class="btn btn-ghost" href="#pricing">Cash App Pay / Pro Keys</a>
    </div>
    <div class="metrics-strip">
      <div class="metric-box">
        <div class="metric-val">0 FPS Drop</div>
        <div class="metric-lbl">Game-mode autopilot offloads AI when your GPU hits a match.</div>
      </div>
      <div class="metric-box">
        <div class="metric-val">2-PC Auto Mesh</div>
        <div class="metric-lbl">UDP LAN discovery + Tailscale peering with zero manual IP entry.</div>
      </div>
      <div class="metric-box">
        <div class="metric-val">SHA-256 Airlock</div>
        <div class="metric-lbl">Redacts SSNs, cards, API keys &amp; PEM blocks before cloud fallback.</div>
      </div>
      <div class="metric-box">
        <div class="metric-val">Ed25519 .lic</div>
        <div class="metric-lbl">100% offline cryptographic license verification — zero phone-home.</div>
      </div>
    </div>
  </header>

  <section id="audiences">
    <div class="sec-head">
      <div class="sec-kicker">Built For Both Worlds</div>
      <h2 class="sec-title">One Invisible Endpoint (`http://127.0.0.1:8088/v1`)</h2>
      <p class="sec-sub">Point Cursor, Open WebUI, Continue, or your own scripts once. Loom routes every prompt to whichever machine keeps you fastest and safest.</p>
    </div>
    <div class="grid-2" style="margin-bottom:18px;">
      <div class="card">
        <div class="pill green" style="margin-bottom:10px;">For Gamers &amp; Local LLM Builders</div>
        <h3>Game on Your Main Rig. Let Your Second PC Think.</h3>
        <p style="font-size:13px;color:var(--muted);margin:0;">Never kill background AI agents before launching a game or worry about VRAM stutters again.</p>
        <ul>
          <li>Detects active games (`Cyberpunk2077`, `eldenring`, Steam/Unreal/Unity workloads) &amp; high GPU/VRAM usage automatically.</li>
          <li>Transparently shifts coding assistants &amp; batch inference to your idle laptop, home server, or second desktop.</li>
          <li>Combines multiple GPUs cleanly behind a single companion PWA you can install on desktop or phone.</li>
        </ul>
      </div>
      <div class="card">
        <div class="pill cyan" style="margin-bottom:10px;">For Teams &amp; Regulated Workloads</div>
        <h3>Zero-Trust Privacy Airlock &amp; Verifiable Audit Trails</h3>
        <p style="font-size:13px;color:var(--muted);margin:0;">Stop employees from pasting secrets, cardholder numbers, or patient records directly into external AI APIs.</p>
        <ul>
          <li>Scrubs SSNs, Luhn-verified credit cards, API keys, JWTs, PEM private keys, and HIPAA MRN markers locally.</li>
          <li>Rehydrates completions seamlessly on-device while emitting tamper-evident SHA-256 zero-PII audit logs.</li>
          <li>Instant Stripe Cash App Pay &amp; Card checkout mints an air-gap-ready Ed25519 `.lic` file automatically.</li>
        </ul>
      </div>
    </div>
    <div class="grid-3">
      <div class="card">
        <div class="step-num">1</div>
        <h3>Install in 1 Command</h3>
        <p style="font-size:13px;color:var(--muted);margin:0;">Download the clean zip or run `install.ps1` / `install.sh` on PC 1 and PC 2.</p>
      </div>
      <div class="card">
        <div class="step-num">2</div>
        <h3>Auto-Discover Mesh</h3>
        <p style="font-size:13px;color:var(--muted);margin:0;">Nodes find each other automatically on LAN UDP port `48787` or Tailscale.</p>
      </div>
      <div class="card">
        <div class="step-num">3</div>
        <h3>Play, Build, or Comply</h3>
        <p style="font-size:13px;color:var(--muted);margin:0;">Toggle `Auto`, `Game Protect`, or `Strict HIPAA/PCI` from the live PWA console.</p>
      </div>
    </div>
  </section>

  <section id="sandbox">
    <div class="sec-head">
      <div class="sec-kicker">Interactive Product Demo</div>
      <h2 class="sec-title">Test the Privacy Airlock &amp; Game-Mode Autopilot Live</h2>
      <p class="sec-sub">Backed by real server endpoints (`/api/demo/scrub` and `/api/demo/simulate-route`). Nothing you test here is saved or logged.</p>
    </div>

    <div class="tab-bar">
      <button class="tab-btn active" id="tab-btn-scrub" type="button" onclick="switchSandbox('scrub')">1. Privacy Airlock Redactor</button>
      <button class="tab-btn" id="tab-btn-route" type="button" onclick="switchSandbox('route')">2. Game-Mode Autopilot Simulator</button>
    </div>

    <!-- Sandbox 1: Privacy Airlock -->
    <div class="card" id="panel-scrub">
      <div class="preset-row">
        <span style="font-size:12px;color:var(--muted);font-weight:700;">Presets:</span>
        <button class="chip active" type="button" onclick="loadScrubPreset('hipaa', this)">Healthcare HIPAA</button>
        <button class="chip" type="button" onclick="loadScrubPreset('devops', this)">DevOps API Leak</button>
        <button class="chip" type="button" onclick="loadScrubPreset('pci', this)">PCI Support Ticket</button>
      </div>
      <div class="grid-2">
        <div>
          <label for="scrub-input">Raw Prompt (Simulated Confidential Text)</label>
          <textarea id="scrub-input"></textarea>
          <div style="display:flex;gap:10px;align-items:end;margin-top:10px;flex-wrap:wrap;">
            <div style="flex:1;min-width:160px;">
              <label for="scrub-policy">Compliance Policy</label>
              <select id="scrub-policy">
                <option value="hipaa">HIPAA Healthcare Pack</option>
                <option value="pci">PCI-DSS Payments Pack</option>
                <option value="strict">Strict Zero-Trust (IPs + Tokens + PII)</option>
                <option value="standard">Standard PII Shield</option>
              </select>
            </div>
            <button class="btn btn-cash" id="scrub-run-btn" type="button" onclick="runScrubDemo()">Run Airlock Scrub</button>
          </div>
        </div>
        <div>
          <label>Sanitized Output Sent Upstream + Zero-PII Audit Receipt</label>
          <div class="out-box" id="scrub-output">Click "Run Airlock Scrub" to see local vault tokenization...</div>
          <div style="margin-top:10px;font-size:12px;color:var(--muted);" id="scrub-meta">Zero data retained on server.</div>
        </div>
      </div>
    </div>

    <!-- Sandbox 2: Game Autopilot -->
    <div class="card hidden" id="panel-route">
      <div class="grid-2">
        <div>
          <label>Select Rig State</label>
          <div class="preset-row" id="sim-scenarios">
            <button class="chip active" type="button" onclick="setSimParam('scenario','cyberpunk_gaming',this)">Cyberpunk 2077 (94% GPU)</button>
            <button class="chip" type="button" onclick="setSimParam('scenario','eldenring_vram',this)">Elden Ring 4K (88% VRAM)</button>
            <button class="chip" type="button" onclick="setSimParam('scenario','desktop_idle',this)">Desktop Idle (6% GPU)</button>
            <button class="chip" type="button" onclick="setSimParam('scenario','render_blender',this)">Blender Render (96% GPU)</button>
          </div>

          <label style="margin-top:12px;">Autopilot Policy</label>
          <div class="preset-row" id="sim-modes">
            <button class="chip active" type="button" onclick="setSimParam('routing_mode','auto',this)">Auto (Game-Aware)</button>
            <button class="chip" type="button" onclick="setSimParam('routing_mode','game_protect',this)">Strict Game Protect</button>
            <button class="chip" type="button" onclick="setSimParam('routing_mode','local_first',this)">Local-First (Comparison)</button>
          </div>

          <label style="margin-top:12px;">AI Workload</label>
          <div class="preset-row" id="sim-workloads">
            <button class="chip active" type="button" onclick="setSimParam('workload','chat_7b',this)">7B Fast Chat</button>
            <button class="chip" type="button" onclick="setSimParam('workload','code_32b',this)">32B Coding Agent</button>
            <button class="chip" type="button" onclick="setSimParam('workload','batch_embed',this)">Batch RAG</button>
          </div>
        </div>

        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
            <strong id="sim-selected-node" style="font-size:15px;color:#4ade80;">Peer Node (WIN-MESH-02)</strong>
            <span class="pill green" id="sim-fps-pill">0 FPS drop</span>
          </div>
          <p id="sim-reason" style="font-size:13px;color:var(--muted);margin:0 0 14px;">Click any preset to simulate mesh routing.</p>

          <div style="margin-bottom:12px;">
            <div style="display:flex;justify-content:space-between;font-size:12px;">
              <span>Gaming Rig GPU Load</span><span id="sim-rig-gpu">94%</span>
            </div>
            <div class="bar-track"><div class="bar-fill hot" id="sim-rig-bar" style="width:94%;"></div></div>
          </div>

          <div style="margin-bottom:12px;">
            <div style="display:flex;justify-content:space-between;font-size:12px;">
              <span>Peer Mesh Node GPU Load</span><span id="sim-peer-gpu">62%</span>
            </div>
            <div class="bar-track"><div class="bar-fill" id="sim-peer-bar" style="width:62%;"></div></div>
          </div>

          <div style="font-size:12px;color:var(--cyan);font-family:ui-monospace,monospace;" id="sim-endpoint">
            Target: http://100.74.98.21:8088/v1 (~39.0 tok/s)
          </div>
        </div>
      </div>
    </div>
  </section>

  <section id="download">
    <div class="sec-head">
      <div class="sec-kicker">Get Started Free</div>
      <h2 class="sec-title">1-Click Community Edition — No Card Required</h2>
      <p class="sec-sub">Includes the OpenAI-compatible gateway, local PII redactor, game-mode UI, and companion PWA. Upgrade anytime with a signed `.lic` file.</p>
    </div>
    <div class="grid-2">
      <div class="card">
        <h3>Direct ZIP Bundle (Windows, macOS &amp; Linux)</h3>
        <p style="font-size:13px;color:var(--muted);margin:0 0 16px;">Clean packaged release streamed directly from this web app with `QUICKSTART.txt` and platform launchers included.</p>
        <div style="display:flex;gap:10px;flex-wrap:wrap;">
          <a class="btn btn-cash" href="/api/download/community.zip" download="loom-fabric-community-free.zip">Download Free .ZIP Bundle</a>
          <a class="btn btn-ghost" href="https://github.com/nasakib/loom-fabric-enterprise" target="_blank" rel="noopener">View Source on GitHub</a>
        </div>
      </div>
      <div class="card">
        <h3>Copy-Paste Terminal Quickstart</h3>
        <label>Windows (PowerShell)</label>
        <div class="code-line">
          <code id="cmd-win">git clone https://github.com/nasakib/loom-fabric-enterprise.git; cd loom-fabric-enterprise; .\install.ps1</code>
          <button class="btn btn-ghost btn-sm" type="button" onclick="copyText('cmd-win', this)">Copy</button>
        </div>
        <label style="margin-top:12px;">macOS / Linux (Bash)</label>
        <div class="code-line">
          <code id="cmd-nix">git clone https://github.com/nasakib/loom-fabric-enterprise.git &amp;&amp; cd loom-fabric-enterprise &amp;&amp; ./install.sh</code>
          <button class="btn btn-ghost btn-sm" type="button" onclick="copyText('cmd-nix', this)">Copy</button>
        </div>
      </div>
    </div>
  </section>

  <section id="pricing">
    <div class="sec-head">
      <div class="sec-kicker">Commercial Licensing</div>
      <h2 class="sec-title">Scale Beyond 1 Machine with Offline Ed25519 Keys</h2>
      <p class="sec-sub">Pay instantly with Cash App Pay or Card via Stripe Checkout. Receives automatic signed `.lic` generation + ready-to-run installer archive.</p>
    </div>

    <div class="status-banner warn" id="ready-banner">Checking checkout fulfillment status...</div>
    <div class="status-banner warn hidden" id="canceled-banner">Checkout was canceled before payment. No charge was made.</div>

    <div class="tiers" id="tier-grid"></div>

    <div class="card">
      <div class="grid-2" style="margin-bottom:14px;">
        <div>
          <label for="org-in">Organization / Buyer Name (Printed Inside Signed Key)</label>
          <input id="org-in" type="text" placeholder="VectorCore / Player Two / Acme Health" />
        </div>
        <div>
          <label for="email-in">Delivery Email</label>
          <input id="email-in" type="email" placeholder="you@company.com" />
        </div>
      </div>
      <div class="checkout-bar">
        <button class="btn btn-cash" id="buy-btn" type="button" onclick="startCheckout()">Pay with Cash App Pay / Card</button>
        <div style="font-size:12px;color:var(--muted);" id="buy-msg">Select a paid plan above and enter your buyer name and email.</div>
      </div>
    </div>
  </section>

  <section id="lookup">
    <div class="sec-head">
      <div class="sec-kicker">Customer Portal</div>
      <h2 class="sec-title">Already Purchased? Retrieve Your Key &amp; Software Bundle</h2>
      <p class="sec-sub">Enter your Order ID and secure access token from checkout to re-download your `.lic` key or installer archive.</p>
    </div>
    <div class="card">
      <div class="grid-3" style="align-items:end;">
        <div>
          <label for="lookup-id">Order ID</label>
          <input id="lookup-id" type="text" placeholder="ord_..." />
        </div>
        <div>
          <label for="lookup-tok">Download Token</label>
          <input id="lookup-tok" type="text" placeholder="Your order token" />
        </div>
        <div>
          <button class="btn btn-cyan" style="width:100%;" type="button" onclick="openOrderLookup()">Open Fulfillment Page</button>
        </div>
      </div>
    </div>
  </section>

  <section id="faq">
    <div class="sec-head">
      <div class="sec-kicker">Questions &amp; Answers</div>
      <h2 class="sec-title">Frequently Asked Questions</h2>
    </div>
    <details class="faq" open>
      <summary>How does Loom protect game FPS if I also run local LLMs?</summary>
      <p>Loom monitors GPU utilization, VRAM pressure, and running game binaries in real time. Under Auto or Game Protect mode, inference requests automatically route across your LAN or Tailscale mesh to an idle secondary machine so your gaming GPU never drops frames.</p>
    </details>
    <details class="faq">
      <summary>Do paid licenses require an internet connection to activate?</summary>
      <p>No. Paid licenses are signed Ed25519 JSON payloads verified locally against Loom's embedded public key. Once you save `license.lic` (or run `ACTIVATE_AND_RUN`), it works completely air-gapped with zero phone-home requests.</p>
    </details>
    <details class="faq">
      <summary>How do Cash App Pay and Card payments work?</summary>
      <p>Checkout uses official Stripe hosted sessions with Cash App Pay (`cashapp`) and Credit/Debit Card (`card`) enabled plus automatic Stripe invoices. As soon as the signed webhook confirms payment, your `.lic` key and download bundle unlock on the fulfillment page.</p>
    </details>
    <details class="faq">
      <summary>What happens if an order is refunded?</summary>
      <p>Refunded orders trigger Stripe's `charge.refunded` webhook handler, which revokes hosted re-download access cleanly while keeping full idempotent audit state.</p>
    </details>
  </section>

  <footer>
    <div>Loom Fabric Enterprise Storefront v__APP_VERSION__ &middot; OpenAI-compatible AI Mesh &amp; Zero-Trust Gateway</div>
    <div>
      <a href="/health">System Health</a> &middot;
      <a href="/manifest.webmanifest">PWA Manifest</a> &middot;
      <a href="https://github.com/nasakib/loom-fabric-storefront" target="_blank" rel="noopener">GitHub</a>
    </div>
  </footer>
</main>

<script>
const SCRUB_PRESETS = {
  hipaa: {
    policy: 'hipaa',
    text: 'Patient Marcus Vance (MRN-994821, DOB: 1984-07-19, SSN 123-45-6789) called from (555) 234-9811 / marcus@clinic.example regarding prescription escalation.'
  },
  devops: {
    policy: 'strict',
    text: 'Deploy prod-worker on 10.24.19.8 with STRIPE key ' + ['sk', 'live', '51DemoExample0001'].join('_') + ' and contact oncall@acme.dev.'
  },
  pci: {
    policy: 'pci',
    text: 'Refund request for Sarah Lin (sarah@shop.io): VISA 4111 1111 1111 1111 CVV: 842 charged $499.00 twice.'
  }
};

let selectedTier = 'team_pro_monthly';
let simState = { scenario: 'cyberpunk_gaming', routing_mode: 'auto', workload: 'chat_7b' };
let deferredPrompt = null;

function esc(str) {
  return String(str || '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function switchSandbox(which) {
  const isScrub = which === 'scrub';
  document.getElementById('panel-scrub').classList.toggle('hidden', !isScrub);
  document.getElementById('panel-route').classList.toggle('hidden', isScrub);
  document.getElementById('tab-btn-scrub').classList.toggle('active', isScrub);
  document.getElementById('tab-btn-route').classList.toggle('active', !isScrub);
  if (!isScrub) {
    runRouteSim();
  }
}

function loadScrubPreset(key, btn) {
  const p = SCRUB_PRESETS[key] || SCRUB_PRESETS.hipaa;
  document.getElementById('scrub-input').value = p.text;
  document.getElementById('scrub-policy').value = p.policy;
  if (btn && btn.parentNode) {
    btn.parentNode.querySelectorAll('.chip').forEach((n) => n.classList.remove('active'));
    btn.classList.add('active');
  }
  runScrubDemo();
}

async function runScrubDemo() {
  const text = document.getElementById('scrub-input').value.trim();
  const policy = document.getElementById('scrub-policy').value;
  const out = document.getElementById('scrub-output');
  const meta = document.getElementById('scrub-meta');
  if (!text) {
    out.textContent = 'Enter sample text to test local redaction.';
    return;
  }
  const btn = document.getElementById('scrub-run-btn');
  btn.disabled = true;
  try {
    const res = await fetch('/api/demo/scrub', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text, policy})
    });
    const data = await res.json();
    if (!res.ok) {
      out.textContent = 'Error: ' + (data.detail || res.status);
      return;
    }
    const tokens = (data.findings || []).map((f) => f.token + ' (' + f.type + ': ' + f.preview_masked + ')').join(', ');
    out.textContent = data.redacted_text;
    meta.textContent = 'Policy: ' + data.policy.toUpperCase() +
      ' | Scrubbed: ' + data.redaction_count + ' item(s)' +
      (tokens ? ' [' + tokens + ']' : '') +
      ' | Zero-PII SHA-256: ' + data.audit_sha256.slice(0, 16) + '...';
  } finally {
    btn.disabled = false;
  }
}

function setSimParam(key, val, btn) {
  simState[key] = val;
  if (btn && btn.parentNode) {
    btn.parentNode.querySelectorAll('.chip').forEach((n) => n.classList.remove('active'));
    btn.classList.add('active');
  }
  runRouteSim();
}

async function runRouteSim() {
  const res = await fetch('/api/demo/simulate-route', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(simState)
  });
  const data = await res.json();
  if (!res.ok) return;
  document.getElementById('sim-selected-node').textContent = data.selected_node;
  document.getElementById('sim-selected-node').style.color = data.offloaded ? '#4ade80' : '#38bdf8';
  document.getElementById('sim-fps-pill').textContent = data.fps_impact;
  document.getElementById('sim-reason').textContent = data.reason;

  const rigPct = data.gaming_rig.gpu_util_pct;
  const peerPct = data.peer_node.gpu_util_pct;
  document.getElementById('sim-rig-gpu').textContent = rigPct + '% GPU / ' + data.gaming_rig.vram_used_pct + '% VRAM';
  document.getElementById('sim-rig-bar').style.width = rigPct + '%';
  document.getElementById('sim-peer-gpu').textContent = peerPct + '% GPU / ' + data.peer_node.vram_used_pct + '% VRAM';
  document.getElementById('sim-peer-bar').style.width = peerPct + '%';
  document.getElementById('sim-endpoint').textContent = 'Target: ' + data.selected_target + ' (~' + data.estimated_tok_s + ' tok/s)';
}

function pickTier(tierId, el) {
  selectedTier = tierId;
  document.querySelectorAll('.tier').forEach((n) => n.classList.remove('sel'));
  if (el) el.classList.add('sel');
}

function copyText(elemId, btn) {
  const el = document.getElementById(elemId);
  if (!el || !navigator.clipboard) return;
  navigator.clipboard.writeText(el.textContent).then(() => {
    const orig = btn.textContent;
    btn.textContent = 'Copied!';
    setTimeout(() => { btn.textContent = orig; }, 1600);
  }).catch(() => {});
}

async function initStore() {
  if (new URLSearchParams(window.location.search).get('canceled') === '1') {
    document.getElementById('canceled-banner').classList.remove('hidden');
  }
  loadScrubPreset('hipaa');

  const [health, tiersData] = await Promise.all([
    fetch('/health').then((r) => r.json()),
    fetch('/api/tiers').then((r) => r.json())
  ]);

  const banner = document.getElementById('ready-banner');
  const buyBtn = document.getElementById('buy-btn');
  if (health.stripe_configured && health.webhook_configured && health.signing_key_present) {
    banner.textContent = 'Automated Cash App Pay + Card Fulfillment Online — instant .lic key + bundle delivery.';
    banner.className = 'status-banner ok';
  } else {
    banner.textContent = 'Free Community Edition downloads & interactive demos are 100% live. Paid Stripe checkout is awaiting live key activation on this host.';
    banner.className = 'status-banner warn';
    buyBtn.title = 'Stripe live keys not yet activated on this host';
  }

  const grid = document.getElementById('tier-grid');
  const paidCards = (tiersData.tiers || []).map((t) => {
    const popular = t.tier_id === 'team_pro_monthly' ? '<span class="tier-tag">Most Popular</span>' : '<span class="tier-tag">Instant Ed25519</span>';
    return '<div class="tier ' + (t.tier_id === selectedTier ? 'sel' : '') + '" onclick="pickTier(\'' + esc(t.tier_id) + '\', this)">' +
      popular +
      '<div class="tier-name">' + esc(t.name) + '</div>' +
      '<div class="tier-price">' + esc(t.billing_label) + '</div>' +
      '<div class="tier-desc">' + esc(t.summary) + '</div>' +
      '</div>';
  }).join('');
  grid.innerHTML = paidCards;
}

async function startCheckout() {
  const org = document.getElementById('org-in').value.trim();
  const email = document.getElementById('email-in').value.trim();
  const msg = document.getElementById('buy-msg');
  const btn = document.getElementById('buy-btn');
  if (org.length < 2 || !email.includes('@')) {
    msg.textContent = 'Enter both your organization/buyer name and a valid email address.';
    return;
  }
  btn.disabled = true;
  msg.textContent = 'Creating Stripe Cash App Pay / Card session...';
  try {
    const res = await fetch('/api/checkout', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({tier_id: selectedTier, org, email})
    });
    const body = await res.json();
    if (!res.ok) {
      msg.textContent = (body.detail || 'Checkout failed (' + res.status + ')');
      return;
    }
    if (body.checkout_url) {
      window.location.href = body.checkout_url;
    } else {
      msg.textContent = 'Order created (' + body.order_id + '), missing redirect URL.';
    }
  } finally {
    btn.disabled = false;
  }
}

function openOrderLookup() {
  const oid = document.getElementById('lookup-id').value.trim();
  const tok = document.getElementById('lookup-tok').value.trim();
  if (!oid || !tok) {
    alert('Enter both your Order ID and Download Token.');
    return;
  }
  window.location.href = '/success?order_id=' + encodeURIComponent(oid) + '&token=' + encodeURIComponent(tok);
}

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredPrompt = e;
  const installBtn = document.getElementById('install-pwa-btn');
  installBtn.classList.remove('hidden');
  installBtn.onclick = async () => {
    if (!deferredPrompt) return;
    deferredPrompt.prompt();
    await deferredPrompt.userChoice;
    deferredPrompt = null;
    installBtn.classList.add('hidden');
  };
});

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

initStore();
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def storefront_home(request: Request) -> HTMLResponse:
    safe_base = html.escape(_public_base_url(request), quote=True)
    rendered = (
        _HOME_HTML_TEMPLATE
        .replace("__PUBLIC_BASE_URL__", safe_base)
        .replace("__APP_VERSION__", APP_VERSION)
    )
    return HTMLResponse(rendered)


@app.get("/success", response_class=HTMLResponse)
def fulfillment_page() -> HTMLResponse:
    return HTMLResponse(r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Order Fulfillment — Loom Fabric Enterprise</title>
<link rel="manifest" href="/manifest.webmanifest" />
<link rel="icon" type="image/svg+xml" href="/icon.svg" />
<style>
  body { font-family: Inter, Segoe UI, system-ui, sans-serif; background: #070b14; color: #e2e8f0; margin: 0; padding: 28px; }
  .wrap { max-width: 780px; margin: 0 auto; background: #0f172a; border: 1px solid #1e293b; border-radius: 14px; padding: 24px; }
  h1 { margin-top: 0; font-size: 22px; color: #f8fafc; }
  .sub { font-size: 13px; color: #94a3b8; margin-bottom: 18px; }
  .btns { display: flex; flex-wrap: wrap; gap: 12px; margin: 18px 0; }
  a.btn { display: inline-block; padding: 11px 18px; border-radius: 8px; font-weight: 800; font-size: 13px; text-decoration: none; }
  a.primary { background: #00d632; color: #052e16; }
  a.sec { background: #2563eb; color: #fff; }
  a.back { background: #1e293b; color: #e2e8f0; }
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
    <a class="btn back" href="/">Back to Loom Fabric</a>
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
