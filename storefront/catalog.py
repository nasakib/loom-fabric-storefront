"""Commercial tier catalog matching loom-fabric-enterprise/PRICING.md."""

from __future__ import annotations

from typing import Any, Dict, List

TIERS: Dict[str, Dict[str, Any]] = {
    "solo_seat_monthly": {
        "tier_id": "solo_seat_monthly",
        "name": "Solo Seat (Monthly)",
        "price_usd": 49.00,
        "amount_cents": 4900,
        "currency": "usd",
        "billing_label": "$49 / month",
        "product": "torque-gateway-pro",
        "tier": "pro",
        "max_nodes": 2,
        "max_gpus": 4,
        "features": ["cluster_mesh"],
        "days": 32,
        "summary": "2 nodes / 4 GPUs, self-networking mesh routing, OpenMetrics, 32-day offline Ed25519 key.",
    },
    "team_pro_monthly": {
        "tier_id": "team_pro_monthly",
        "name": "Team Pro (Monthly)",
        "price_usd": 499.00,
        "amount_cents": 49900,
        "currency": "usd",
        "billing_label": "$499 / month",
        "product": "torque-gateway-pro",
        "tier": "pro",
        "max_nodes": 8,
        "max_gpus": 16,
        "features": ["cluster_mesh"],
        "days": 32,
        "summary": "Up to 8 nodes / 16 GPUs, game-aware autopilot mesh offload, next-business-day SLA.",
    },
    "team_pro_annual": {
        "tier_id": "team_pro_annual",
        "name": "Team Pro (Annual)",
        "price_usd": 4990.00,
        "amount_cents": 499000,
        "currency": "usd",
        "billing_label": "$4,990 / year (2 months free)",
        "product": "torque-gateway-pro",
        "tier": "pro",
        "max_nodes": 8,
        "max_gpus": 16,
        "features": ["cluster_mesh"],
        "days": 365,
        "summary": "Up to 8 nodes / 16 GPUs for 365 days with annual savings.",
    },
    "enterprise_airgapped": {
        "tier_id": "enterprise_airgapped",
        "name": "Enterprise Air-Gapped Site License",
        "price_usd": 15000.00,
        "amount_cents": 1500000,
        "currency": "usd",
        "billing_label": "$15,000 / year",
        "product": "torque-gateway-pro",
        "tier": "enterprise",
        "max_nodes": 100,
        "max_gpus": 256,
        "features": ["cluster_mesh", "enterprise_compliance"],
        "days": 365,
        "summary": "HIPAA/PCI/Strict compliance packs, SHA-256 CSV/JSON audit export, unlimited air-gapped VPCs.",
    },
}


def list_tiers() -> List[Dict[str, Any]]:
    """Return commercial tiers in storefront display order."""
    return [dict(item) for item in TIERS.values()]
