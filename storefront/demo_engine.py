"""Zero-persistence interactive sandbox engines for Loom Fabric marketing demos."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List

MAX_DEMO_CHARS = 6000

_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_APIKEY_RE = re.compile(
    r"\b(?:sk_live_|sk_test_|pk_live_|pk_test_|rk_live_|whsec_|sk-proj-|sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})[A-Za-z0-9_\-]*\b"
)
_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{6,}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]?\d{3}[-.\s]?\d{4}\b")
_MRN_RE = re.compile(r"\b(?:MRN|PATIENT[-_ ]?ID|ACCT)[-:#\s]*[A-Z0-9]{5,14}\b", re.IGNORECASE)
_DOB_RE = re.compile(r"\b(?:DOB|Birth\s*Date)\s*[:=]\s*\d{1,4}[-/]\d{1,2}[-/]\d{1,4}\b", re.IGNORECASE)
_CVV_RE = re.compile(r"\b(?:CVV|CVC|CID)\s*[:=#]?\s*\d{3,4}\b", re.IGNORECASE)
_IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{12,}\b")


def _luhn_ok(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _mask_preview(kind: str, value: str) -> str:
    if kind == "PEM":
        return "-----BEGIN PRIVATE KEY----- [REDACTED]"
    digits = "".join(c for c in value if c.isdigit())
    if kind in {"CARD", "SSN"} and len(digits) >= 4:
        return f"***-{digits[-4:]}"
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


def run_live_scrub_demo(text: str, policy: str = "standard") -> Dict[str, Any]:
    """Scrub PII, secrets, PCI cards, and HIPAA identifiers in-memory with zero persistence."""
    clean_policy = (policy or "standard").strip().lower()
    if clean_policy not in {"standard", "hipaa", "pci", "strict"}:
        clean_policy = "standard"

    raw = (text or "")[:MAX_DEMO_CHARS]
    findings: List[Dict[str, str]] = []
    counters: Dict[str, int] = {}

    def _replace(pattern: re.Pattern[str], kind: str, current: str, validator=None) -> str:
        def _sub(match: re.Match[str]) -> str:
            val = match.group(0)
            if validator is not None and not validator(val):
                return val
            idx = counters.get(kind, 0) + 1
            counters[kind] = idx
            token = f"<VAULT_{kind}_{idx}>"
            findings.append(
                {
                    "type": kind,
                    "token": token,
                    "preview_masked": _mask_preview(kind, val),
                }
            )
            return token

        return pattern.sub(_sub, current)

    redacted = raw
    redacted = _replace(_PEM_RE, "PEM", redacted)
    redacted = _replace(_JWT_RE, "JWT", redacted)
    redacted = _replace(_APIKEY_RE, "APIKEY", redacted)
    if clean_policy == "strict":
        redacted = _replace(_BEARER_RE, "BEARER", redacted)

    redacted = _replace(_SSN_RE, "SSN", redacted)
    redacted = _replace(
        _CARD_RE,
        "CARD",
        redacted,
        validator=lambda v: _luhn_ok("".join(c for c in v if c.isdigit())),
    )

    if clean_policy in {"pci", "strict"}:
        redacted = _replace(_CVV_RE, "CVV", redacted)

    if clean_policy in {"hipaa", "strict"}:
        redacted = _replace(_MRN_RE, "MRN", redacted)
        redacted = _replace(_DOB_RE, "DOB", redacted)

    redacted = _replace(_EMAIL_RE, "EMAIL", redacted)
    redacted = _replace(_PHONE_RE, "PHONE", redacted)

    if clean_policy == "strict":
        redacted = _replace(_IPV4_RE, "IP", redacted)

    digest_input = f"{clean_policy}|{len(findings)}|{redacted}".encode("utf-8")
    audit_sha256 = hashlib.sha256(digest_input).hexdigest()

    return {
        "policy": clean_policy,
        "redacted_text": redacted,
        "findings": findings,
        "redaction_count": len(findings),
        "audit_sha256": audit_sha256,
        "zero_data_retained": True,
    }


_SCENARIOS: Dict[str, Dict[str, Any]] = {
    "desktop_idle": {
        "label": "Desktop Idle / Light Browsing",
        "game_detected": None,
        "gpu_util_pct": 6,
        "vram_used_pct": 14,
        "fps_baseline": None,
    },
    "cyberpunk_gaming": {
        "label": "Gaming (Cyberpunk 2077 Ultra RTX)",
        "game_detected": "Cyberpunk2077.exe",
        "gpu_util_pct": 94,
        "vram_used_pct": 86,
        "fps_baseline": 118,
    },
    "eldenring_vram": {
        "label": "Gaming (Elden Ring 4K)",
        "game_detected": "eldenring.exe",
        "gpu_util_pct": 79,
        "vram_used_pct": 88,
        "fps_baseline": 60,
    },
    "render_blender": {
        "label": "3D Render (Blender Cycles CUDA)",
        "game_detected": "blender.exe",
        "gpu_util_pct": 96,
        "vram_used_pct": 81,
        "fps_baseline": None,
    },
}

_WORKLOADS: Dict[str, Dict[str, Any]] = {
    "chat_7b": {"label": "7B Fast Chat (qwen2.5:7b)", "local_tok_s": 74.0, "peer_tok_s": 39.0, "vram_need_gb": 5.2},
    "code_32b": {"label": "32B Coding Agent (qwen2.5:32b)", "local_tok_s": 21.5, "peer_tok_s": 19.0, "vram_need_gb": 19.8},
    "batch_embed": {"label": "Batch RAG / Embeddings", "local_tok_s": 140.0, "peer_tok_s": 95.0, "vram_need_gb": 2.4},
}


def simulate_autopilot_route(
    scenario: str = "cyberpunk_gaming",
    routing_mode: str = "auto",
    workload: str = "chat_7b",
) -> Dict[str, Any]:
    """Simulate Loom Game-Aware Autopilot routing between a gaming rig and an idle mesh peer."""
    scen_key = (scenario or "cyberpunk_gaming").strip().lower()
    if scen_key not in _SCENARIOS:
        scen_key = "cyberpunk_gaming"
    mode_key = (routing_mode or "auto").strip().lower()
    if mode_key not in {"auto", "game_protect", "local_first"}:
        mode_key = "auto"
    work_key = (workload or "chat_7b").strip().lower()
    if work_key not in _WORKLOADS:
        work_key = "chat_7b"

    s = _SCENARIOS[scen_key]
    w = _WORKLOADS[work_key]

    busy_rig = s["game_detected"] is not None or s["gpu_util_pct"] >= 70 or s["vram_used_pct"] >= 78
    peer_gpu_util = 4
    peer_vram_pct = 11

    if mode_key == "local_first":
        offloaded = False
        if busy_rig:
            fps_impact = "-18 to -34 FPS (VRAM contention)" if s["fps_baseline"] else "Render slowdown (~29%)"
            estimated_tok_s = round(w["local_tok_s"] * 0.42, 1)
            reason = (
                f"Mode 'local_first' pinned {w['label']} onto Gaming Rig despite "
                f"{s['game_detected'] or 'heavy load'} ({s['gpu_util_pct']}% GPU / {s['vram_used_pct']}% VRAM)."
            )
        else:
            fps_impact = "0 FPS drop (idle)"
            estimated_tok_s = w["local_tok_s"]
            reason = "Gaming Rig is idle; local RTX CUDA inference runs at maximum speed."
    else:
        should_offload = busy_rig or (mode_key == "game_protect" and s["game_detected"] is not None) or (
            work_key == "code_32b" and s["vram_used_pct"] > 20
        )
        if should_offload:
            offloaded = True
            fps_impact = "0 FPS drop (0% frame-time spike)"
            estimated_tok_s = w["peer_tok_s"]
            trigger = s["game_detected"] or f"{s['gpu_util_pct']}% GPU load"
            reason = (
                f"Autopilot detected {trigger} on Gaming Rig ({s['gpu_util_pct']}% GPU, {s['vram_used_pct']}% VRAM) "
                f"and transparently offloaded {w['label']} over Tailscale/LAN mesh to Idle Peer Node."
            )
        else:
            offloaded = False
            fps_impact = "0 FPS drop (no active game)"
            estimated_tok_s = w["local_tok_s"]
            reason = (
                f"Gaming Rig has {100 - s['gpu_util_pct']}% free GPU headroom and no active game; "
                f"served {w['label']} locally for lowest latency."
            )

    selected_node = "Peer Node (WIN-MESH-02)" if offloaded else "Gaming Rig (LOCAL-RTX-01)"
    selected_target = "http://100.74.98.21:8088/v1" if offloaded else "http://127.0.0.1:8088/v1"

    return {
        "scenario": scen_key,
        "scenario_label": s["label"],
        "policy_applied": mode_key,
        "workload": work_key,
        "workload_label": w["label"],
        "selected_node": selected_node,
        "selected_target": selected_target,
        "offloaded": offloaded,
        "fps_impact": fps_impact,
        "estimated_tok_s": estimated_tok_s,
        "gaming_rig": {
            "name": "Gaming Rig (RTX 3060 12GB)",
            "active_process": s["game_detected"],
            "gpu_util_pct": s["gpu_util_pct"] if offloaded else min(100, s["gpu_util_pct"] + (38 if busy_rig else 22)),
            "vram_used_pct": s["vram_used_pct"] if offloaded else min(99, s["vram_used_pct"] + 28),
        },
        "peer_node": {
            "name": "Peer Laptop / Secondary PC",
            "gpu_util_pct": 62 if offloaded else peer_gpu_util,
            "vram_used_pct": 48 if offloaded else peer_vram_pct,
        },
        "reason": reason,
    }
