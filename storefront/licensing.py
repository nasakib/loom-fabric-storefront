"""Offline Ed25519 .lic key minting for local enclaves and cloud deployments."""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
from pathlib import Path
from typing import Any, Dict, List

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def resolve_private_key_path() -> Path:
    explicit = os.environ.get("LOOM_LICENSE_PRIVATE_KEY", "").strip()
    if explicit:
        return Path(explicit)
    enclave_dir = Path(os.environ.get("LOOM_ENCLAVE_DIR", "").strip() or (Path.home() / ".loom_enclave"))
    return enclave_dir / "license_authority_private_key.pem"


def signing_key_available() -> bool:
    if os.environ.get("LOOM_LICENSE_PRIVATE_KEY_B64", "").strip():
        return True
    return resolve_private_key_path().exists()


def _load_private_key() -> Ed25519PrivateKey:
    b64_env = os.environ.get("LOOM_LICENSE_PRIVATE_KEY_B64", "").strip()
    if b64_env:
        pem_bytes = base64.b64decode(b64_env)
        key = serialization.load_pem_private_key(pem_bytes, password=None)
        assert isinstance(key, Ed25519PrivateKey)
        return key

    key_path = resolve_private_key_path()
    if not key_path.exists():
        raise FileNotFoundError(
            f"Ed25519 signing key not found at {key_path}. "
            "Set LOOM_LICENSE_PRIVATE_KEY_B64 or LOOM_LICENSE_PRIVATE_KEY."
        )
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    assert isinstance(key, Ed25519PrivateKey)
    return key


def issue_license(
    *,
    org: str,
    product: str,
    tier: str = "enterprise",
    max_nodes: int = 8,
    max_gpus: int = 16,
    features: List[str] | None = None,
    days: int = 365,
) -> Dict[str, Any]:
    """Mint a cryptographically signed offline Ed25519 license JSON document."""
    priv = _load_private_key()
    now = dt.datetime.now(dt.timezone.utc)
    exp = now + dt.timedelta(days=int(days))
    payload = {
        "org": org,
        "product": product,
        "tier": tier,
        "max_nodes": int(max_nodes),
        "max_gpus": int(max_gpus),
        "features": sorted(set(features or ["cluster_mesh", "enterprise_compliance"])),
        "issued_at": now.isoformat(),
        "expires_at": exp.isoformat(),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = priv.sign(canonical)
    return {
        "payload": payload,
        "signature": base64.b64encode(sig).decode("ascii"),
    }
