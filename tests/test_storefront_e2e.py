"""End-to-end verification suite for loom-fabric-storefront (Cash App Pay + Stripe + Ed25519)."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import io
import json
import sys
import time
from pathlib import Path
import zipfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
ENTERPRISE_SIBLING = ROOT.parent / "loom-fabric-enterprise"
sys.path.insert(0, str(ROOT))

from storefront import stripe_api  # noqa: E402
from storefront.app import app  # noqa: E402
from storefront.licensing import resolve_private_key_path  # noqa: E402

EMBEDDED_ENTERPRISE_PUB_B64 = "hLhvPayNCqP4tL7o7pxUr/zxeXkdytAAAEAnxdYDrgI="


def _sign_stripe_event(payload_bytes: bytes, secret: str, ts: int | None = None) -> str:
    timestamp = int(time.time()) if ts is None else int(ts)
    signed = f"{timestamp}.".encode("utf-8") + payload_bytes
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={sig}"


def _verify_lic_offline(lic_doc: dict, pub_b64: str, expected_feature: str) -> dict:
    payload = lic_doc["payload"]
    sig = base64.b64decode(lic_doc["signature"])
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64)).verify(sig, canonical)
    exp = dt.datetime.fromisoformat(payload["expires_at"])
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=dt.timezone.utc)
    assert dt.datetime.now(dt.timezone.utc) < exp
    assert expected_feature in set(payload["features"])
    return payload


def _configure_signing_and_repo(tmp_path: Path, monkeypatch) -> str:
    enclave_pem = resolve_private_key_path()
    if enclave_pem.exists():
        pub_b64 = EMBEDDED_ENTERPRISE_PUB_B64
    else:
        # CI / clean-host fallback: ephemeral Ed25519 keypair in tmp_path
        priv = Ed25519PrivateKey.generate()
        pem_path = tmp_path / "ephemeral_signer.pem"
        pem_path.write_bytes(
            priv.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        monkeypatch.setenv("LOOM_LICENSE_PRIVATE_KEY", str(pem_path))
        pub_b64 = base64.b64encode(
            priv.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")

    if (ENTERPRISE_SIBLING / "loom_enterprise" / "gateway" / "app.py").exists():
        monkeypatch.setenv("LOOM_ENTERPRISE_REPO_DIR", str(ENTERPRISE_SIBLING))
    else:
        mock_repo = tmp_path / "loom-fabric-enterprise"
        (mock_repo / "loom_enterprise" / "gateway").mkdir(parents=True, exist_ok=True)
        (mock_repo / "loom_enterprise" / "gateway" / "app.py").write_text("app = None\n", encoding="utf-8")
        (mock_repo / "install.ps1").write_text("# installer\n", encoding="utf-8")
        (mock_repo / "install.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        monkeypatch.setenv("LOOM_ENTERPRISE_REPO_DIR", str(mock_repo))

    return pub_b64


def test_health_and_html_pages(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LOOM_STOREFRONT_DB", str(tmp_path / "health.db"))
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    _configure_signing_and_repo(tmp_path, monkeypatch)

    client = TestClient(app)
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ONLINE"
    assert h.json()["version"] == "2.1.0"
    assert h.json()["signing_key_present"] is True
    assert client.get("/api/tiers").status_code == 200

    home_html = client.get("/", headers={"host": "loom.example.com", "x-forwarded-proto": "https"}).text
    assert "Cash App Pay" in home_html
    assert "https://loom.example.com/og-card.png" in home_html
    assert "/api/demo/scrub" in home_html
    assert "/api/download/community.zip" in home_html
    assert "/api/discounts/validate" in home_html
    assert "/api/orders/" in client.get("/success").text
    assert "/api/admin/codes" in client.get("/admin").text


def test_interactive_demo_and_community_download_and_pwa_assets(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LOOM_STOREFRONT_DB", str(tmp_path / "demo.db"))
    _configure_signing_and_repo(tmp_path, monkeypatch)
    client = TestClient(app)

    # 1. Privacy Airlock Demo (SSN + Luhn card + API key + MRN scrubbed, SHA-256 receipt returned)
    fake_api_key = "sk_" + "live_51DemoSecretKey00001"
    scrub_resp = client.post(
        "/api/demo/scrub",
        json={
            "policy": "hipaa",
            "text": f"Patient MRN-771203 SSN 123-45-6789 card 4111 1111 1111 1111 key {fake_api_key} test@acme.com",
        },
    )
    assert scrub_resp.status_code == 200
    scrub_data = scrub_resp.json()
    assert scrub_data["redaction_count"] >= 4
    assert "123-45-6789" not in scrub_data["redacted_text"]
    assert "4111 1111 1111 1111" not in scrub_data["redacted_text"]
    assert fake_api_key not in scrub_data["redacted_text"]
    assert "<VAULT_SSN_1>" in scrub_data["redacted_text"]
    assert len(scrub_data["audit_sha256"]) == 64
    assert scrub_data["zero_data_retained"] is True

    # 2. Game-Mode Autopilot Simulator (gaming offloads cleanly, idle stays local)
    sim_game = client.post(
        "/api/demo/simulate-route",
        json={"scenario": "cyberpunk_gaming", "routing_mode": "auto", "workload": "chat_7b"},
    )
    assert sim_game.status_code == 200
    assert sim_game.json()["offloaded"] is True
    assert "0 FPS drop" in sim_game.json()["fps_impact"]

    sim_idle = client.post(
        "/api/demo/simulate-route",
        json={"scenario": "desktop_idle", "routing_mode": "auto", "workload": "chat_7b"},
    )
    assert sim_idle.status_code == 200
    assert sim_idle.json()["offloaded"] is False

    # 3. Free Community Edition ZIP Download (clean repo, QUICKSTART.txt, zero .lic/.pem/.env/.db)
    dl = client.get("/api/download/community.zip")
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(dl.content), "r") as zf:
        names = set(zf.namelist())
        assert "loom-fabric-enterprise/QUICKSTART.txt" in names
        assert "loom-fabric-enterprise/install.ps1" in names
        assert "loom-fabric-enterprise/loom_enterprise/gateway/app.py" in names
        for name in names:
            assert not name.endswith(".lic")
            assert not name.endswith(".pem")
            assert not name.endswith(".db")
            assert "/.git/" not in name
            assert "/.env" not in name

    # 4. PNG OpenGraph Card + PWA icons + Manifest + Service Worker + SEO
    og = client.get("/og-card.png")
    assert og.status_code == 200
    assert og.headers["content-type"] == "image/png"
    assert og.content.startswith(b"\x89PNG\r\n\x1a\n")

    for icon_path in ("/icon-192.png", "/icon-512.png"):
        ir = client.get(icon_path)
        assert ir.status_code == 200
        assert ir.content.startswith(b"\x89PNG\r\n\x1a\n")

    assert client.get("/icon.svg").status_code == 200
    mf = client.get("/manifest.webmanifest", headers={"host": "loom.example.com", "x-forwarded-proto": "https"})
    assert mf.status_code == 200
    assert mf.json()["short_name"] == "Loom Fabric"
    assert mf.json()["start_url"] == "https://loom.example.com/"
    assert "CACHE_NAME" in client.get("/sw.js").text
    assert "Allow: /" in client.get("/robots.txt").text
    assert "<urlset" in client.get("/sitemap.xml").text


def test_cashapp_checkout_webhook_ed25519_refund_lifecycle(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LOOM_STOREFRONT_DB", str(tmp_path / "e2e.db"))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock_key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_secret_123")
    pub_b64 = _configure_signing_and_repo(tmp_path, monkeypatch)

    captured_session_req = {}

    def _mock_stripe_post(url: str, data=None, headers=None, timeout=15.0):
        captured_session_req["url"] = url
        captured_session_req["data"] = data
        captured_session_req["headers"] = headers

        class _Resp:
            def raise_for_status(self_inner):
                return None

            def json(self_inner):
                return {
                    "id": "cs_test_cashapp_001",
                    "url": "https://checkout.stripe.com/c/pay/cs_test_cashapp_001",
                }

        return _Resp()

    monkeypatch.setattr(stripe_api.httpx, "post", _mock_stripe_post)
    client = TestClient(app)

    # 1. Start Checkout (Cash App Pay + Card + invoice creation)
    r_chk = client.post(
        "/api/checkout",
        json={"tier_id": "enterprise_airgapped", "org": "Acme BioHealth", "email": "ops@acme.test"},
    )
    assert r_chk.status_code == 200
    order_id = r_chk.json()["order_id"]
    assert captured_session_req["data"]["payment_method_types[0]"] == "cashapp"
    assert captured_session_req["data"]["payment_method_types[1]"] == "card"
    assert captured_session_req["data"]["invoice_creation[enabled]"] == "true"

    token = captured_session_req["data"]["success_url"].split("token=", 1)[1]
    assert client.get(f"/api/download/{order_id}/license.lic", params={"token": token}).status_code == 402
    assert client.get(f"/api/download/{order_id}/license.lic", params={"token": "bad-token"}).status_code == 403

    # 2. Signed Stripe webhook fulfills order and mints Ed25519 .lic key
    event = {
        "id": "evt_cashapp_001",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test_cashapp_001",
                "client_reference_id": order_id,
                "payment_intent": "pi_cashapp_001",
                "payment_status": "paid",
                "amount_total": 1500000,
                "metadata": {"orderId": order_id, "tierId": "enterprise_airgapped"},
            }
        },
    }
    raw_event = json.dumps(event).encode("utf-8")
    sig = _sign_stripe_event(raw_event, "whsec_test_secret_123")
    r_wh = client.post("/webhooks/stripe", content=raw_event, headers={"Stripe-Signature": sig})
    assert r_wh.status_code == 200
    assert r_wh.json()["fulfilled"] is True

    # 3. Duplicate webhook idempotency
    r_dup = client.post("/webhooks/stripe", content=raw_event, headers={"Stripe-Signature": sig})
    assert r_dup.status_code == 200
    assert r_dup.json()["already_processed"] is True

    # 4. Downloaded .lic verifies offline against public key
    r_lic = client.get(f"/api/download/{order_id}/license.lic", params={"token": token})
    assert r_lic.status_code == 200
    verified = _verify_lic_offline(r_lic.json(), pub_b64, "enterprise_compliance")
    assert verified["org"] == "Acme BioHealth"

    # 5. Clean software + key bundle ZIP check
    r_zip = client.get(f"/api/download/{order_id}/bundle.zip", params={"token": token})
    assert r_zip.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
        names = set(zf.namelist())
        assert "loom-fabric-enterprise/license.lic" in names
        assert "loom-fabric-enterprise/ACTIVATE_AND_RUN.ps1" in names
        assert "loom-fabric-enterprise/ACTIVATE_AND_RUN.sh" in names
        assert "loom-fabric-enterprise/install.ps1" in names
        assert "loom-fabric-enterprise/loom_enterprise/gateway/app.py" in names
        for name in names:
            assert "/.git/" not in name
            assert "/.venv/" not in name
            assert not name.endswith(".pem")
            assert not name.endswith(".db")
            assert "/.env" not in name

    # 6. charge.refunded webhook revokes future downloads (HTTP 402)
    refund_ev = json.dumps(
        {
            "id": "evt_refund_001",
            "type": "charge.refunded",
            "data": {"object": {"id": "ch_1", "payment_intent": "pi_cashapp_001"}},
        }
    ).encode("utf-8")
    r_ref = client.post(
        "/webhooks/stripe",
        content=refund_ev,
        headers={"Stripe-Signature": _sign_stripe_event(refund_ev, "whsec_test_secret_123")},
    )
    assert r_ref.status_code == 200
    assert r_ref.json()["status"] == "refunded"
    assert client.get(f"/api/download/{order_id}/license.lic", params={"token": token}).status_code == 402


def test_security_and_failed_payment_handling(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LOOM_STOREFRONT_DB", str(tmp_path / "sec.db"))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock_key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_secret_123")
    _configure_signing_and_repo(tmp_path, monkeypatch)

    monkeypatch.setattr(
        stripe_api.httpx,
        "post",
        lambda url, data=None, headers=None, timeout=15.0: type(
            "_R",
            (),
            {"raise_for_status": lambda s: None, "json": lambda s: {"id": "cs_sec_1", "url": "https://checkout.stripe.com/s"}},
        )(),
    )

    client = TestClient(app)
    r_chk = client.post(
        "/api/checkout",
        json={"tier_id": "team_pro_monthly", "org": "Security Corp", "email": "sec@test.com"},
    )
    order_id = r_chk.json()["order_id"]

    # Bad signature & stale timestamp rejected
    bad_ev = json.dumps({"id": "evt_bad", "type": "checkout.session.completed"}).encode("utf-8")
    assert client.post("/webhooks/stripe", content=bad_ev, headers={"Stripe-Signature": "t=9999999999,v1=deadbeef"}).status_code == 400
    stale_sig = _sign_stripe_event(bad_ev, "whsec_test_secret_123", ts=int(time.time()) - 900)
    assert client.post("/webhooks/stripe", content=bad_ev, headers={"Stripe-Signature": stale_sig}).status_code == 400

    # Underpaid webhook rejected
    underpaid = json.dumps(
        {
            "id": "evt_under_1",
            "type": "checkout.session.completed",
            "data": {"object": {"id": "cs_sec_1", "client_reference_id": order_id, "payment_status": "paid", "amount_total": 100}},
        }
    ).encode("utf-8")
    assert client.post(
        "/webhooks/stripe",
        content=underpaid,
        headers={"Stripe-Signature": _sign_stripe_event(underpaid, "whsec_test_secret_123")},
    ).status_code == 400

    # Async payment failure marks order failed cleanly
    failed = json.dumps(
        {
            "id": "evt_fail_1",
            "type": "checkout.session.async_payment_failed",
            "data": {"object": {"id": "cs_sec_1", "client_reference_id": order_id}},
        }
    ).encode("utf-8")
    r_fail = client.post(
        "/webhooks/stripe",
        content=failed,
        headers={"Stripe-Signature": _sign_stripe_event(failed, "whsec_test_secret_123")},
    )
    assert r_fail.status_code == 200
    assert r_fail.json()["status"] == "failed"

    # Spotlight-compatible raw HMAC webhook helper check
    raw_sig = hmac.new(b"sec", b"hello", hashlib.sha256).hexdigest()
    assert stripe_api.verify_generic_webhook_signature(b"hello", raw_sig, "sec") is True
    assert stripe_api.verify_generic_webhook_signature(b"hello", "wrong", "sec") is False


def test_discount_codes_comp_key_and_partial_stripe_discount(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LOOM_STOREFRONT_DB", str(tmp_path / "discounts.db"))
    monkeypatch.setenv("LOOM_ADMIN_KEY", "adm_test_secret_987654")
    monkeypatch.setenv(
        "LOOM_DISCOUNT_CODES_JSON",
        json.dumps([{"code": "SEED20", "percent_off": 20, "note": "Seeded from env"}]),
    )
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    pub_b64 = _configure_signing_and_repo(tmp_path, monkeypatch)

    client = TestClient(app)

    # 1. Admin auth enforcement
    assert client.get("/api/admin/codes").status_code == 403
    assert client.get("/api/admin/codes", headers={"X-Admin-Key": "wrong"}).status_code == 403
    seeded_list = client.get("/api/admin/codes", headers={"X-Admin-Key": "adm_test_secret_987654"})
    assert seeded_list.status_code == 200
    assert any(c["code"] == "SEED20" for c in seeded_list.json()["codes"])

    # 2. Create single-use 100%-off VIP invite code
    r_create = client.post(
        "/api/admin/codes",
        headers={"X-Admin-Key": "adm_test_secret_987654"},
        json={"code": "VIP100", "percent_off": 100, "max_uses": 1, "note": "VIP tester"},
    )
    assert r_create.status_code == 200
    assert "code=VIP100" in r_create.json()["share_url"]

    # 3. Validate VIP100 ($0.00 due)
    r_val = client.post(
        "/api/discounts/validate",
        json={"code": "vip100", "tier_id": "team_pro_monthly"},
    )
    assert r_val.status_code == 200
    assert r_val.json()["is_free"] is True
    assert r_val.json()["final_cents"] == 0
    assert r_val.json()["discount_cents"] == 49900

    # 4. Redeem 100%-off VIP100 WITHOUT STRIPE_SECRET_KEY configured
    r_comp = client.post(
        "/api/checkout",
        json={
            "tier_id": "team_pro_monthly",
            "org": "Player Two Labs",
            "email": "vip@playertwo.test",
            "discount_code": "VIP100",
        },
    )
    assert r_comp.status_code == 200
    comp_data = r_comp.json()
    assert comp_data["comp_redeemed"] is True
    assert comp_data["amount_cents"] == 0
    order_id = comp_data["order_id"]
    token = comp_data["checkout_url"].split("token=", 1)[1]

    # Signed offline Ed25519 .lic & clean bundle ZIP immediately downloadable
    r_lic = client.get(f"/api/download/{order_id}/license.lic", params={"token": token})
    assert r_lic.status_code == 200
    verified = _verify_lic_offline(r_lic.json(), pub_b64, "cluster_mesh")
    assert verified["org"] == "Player Two Labs"
    assert verified["tier"] == "pro"
    r_zip = client.get(f"/api/download/{order_id}/bundle.zip", params={"token": token})
    assert r_zip.status_code == 200

    # Second redemption of single-use VIP100 must fail (400 exhausted)
    r_comp_2 = client.post(
        "/api/checkout",
        json={
            "tier_id": "team_pro_monthly",
            "org": "Second Try",
            "email": "second@test.com",
            "discount_code": "VIP100",
        },
    )
    assert r_comp_2.status_code == 400

    # 5. Tier-restricted partial discount (50% off team_pro_monthly -> $249.50)
    assert client.post(
        "/api/admin/codes",
        headers={"X-Admin-Key": "adm_test_secret_987654"},
        json={"code": "HALF50", "percent_off": 50, "allowed_tiers": ["team_pro_monthly"], "max_uses": 5},
    ).status_code == 200

    assert client.post(
        "/api/discounts/validate",
        json={"code": "HALF50", "tier_id": "enterprise_airgapped"},
    ).status_code == 400

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock_key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_secret_123")
    captured = {}

    def _mock_post(url: str, data=None, headers=None, timeout=15.0):
        captured["data"] = data
        return type(
            "_R",
            (),
            {"raise_for_status": lambda s: None, "json": lambda s: {"id": "cs_half_1", "url": "https://checkout.stripe.com/half"}},
        )()

    monkeypatch.setattr(stripe_api.httpx, "post", _mock_post)
    r_half = client.post(
        "/api/checkout",
        json={
            "tier_id": "team_pro_monthly",
            "org": "Discounted Co",
            "email": "ops@discounted.test",
            "discount_code": "HALF50",
        },
    )
    assert r_half.status_code == 200
    assert r_half.json()["comp_redeemed"] is False
    assert r_half.json()["amount_cents"] == 24950
    assert captured["data"]["line_items[0][price_data][unit_amount]"] == "24950"
    assert captured["data"]["metadata[discountCode]"] == "HALF50"

    # Webhook fulfillment increments uses_count for HALF50
    half_order_id = r_half.json()["order_id"]
    ev = json.dumps(
        {
            "id": "evt_half_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_half_1",
                    "client_reference_id": half_order_id,
                    "payment_intent": "pi_half_1",
                    "payment_status": "paid",
                    "amount_total": 24950,
                }
            },
        }
    ).encode("utf-8")
    assert client.post(
        "/webhooks/stripe",
        content=ev,
        headers={"Stripe-Signature": _sign_stripe_event(ev, "whsec_test_secret_123")},
    ).status_code == 200

    codes_after = client.get("/api/admin/codes", headers={"X-Admin-Key": "adm_test_secret_987654"}).json()["codes"]
    half_rec = next(c for c in codes_after if c["code"] == "HALF50")
    assert half_rec["uses_count"] == 1

    # 6. Deactivate HALF50 -> immediate rejection
    r_deact = client.post("/api/admin/codes/HALF50/deactivate", headers={"X-Admin-Key": "adm_test_secret_987654"})
    assert r_deact.status_code == 200
    assert r_deact.json()["code_record"]["active"] is False
    assert client.post("/api/discounts/validate", json={"code": "HALF50", "tier_id": "team_pro_monthly"}).status_code == 400
