"""Customer software + signed license bundle packager (local repo or GitHub archive fallback)."""

from __future__ import annotations

import io
import os
from pathlib import Path
import tempfile
from typing import Optional
import zipfile

import httpx

EXCLUDE_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "data",
    "dist",
    "build",
    "loom_fabric_enterprise.egg-info",
}
EXCLUDE_SUFFIXES = {".db", ".db-wal", ".db-shm", ".sqlite", ".pem", ".lic", ".pyc", ".pyo"}
MAX_FILE_BYTES = 5_000_000
DEFAULT_ARCHIVE_URL = "https://github.com/nasakib/loom-fabric-enterprise/archive/refs/heads/main.zip"


def _is_excluded_file(rel_posix: str, path: Path) -> bool:
    name = path.name
    if name.startswith(".env") or (name.startswith(".") and name not in {".gitignore", ".dockerignore"}):
        if "/.github/" not in f"/{rel_posix}":
            return True
    lower_name = name.lower()
    if any(lower_name.endswith(suf) for suf in EXCLUDE_SUFFIXES):
        return True
    try:
        return path.stat().st_size > MAX_FILE_BYTES
    except OSError:
        return True


def _resolve_cache_dir(cache_dir: Optional[Path] = None) -> Path:
    if cache_dir is not None:
        return cache_dir
    env_cache = os.environ.get("LOOM_CACHE_DIR", "").strip()
    if env_cache:
        return Path(env_cache)
    repo_cache = Path(__file__).resolve().parents[1] / "data" / "cache"
    try:
        repo_cache.mkdir(parents=True, exist_ok=True)
        return repo_cache
    except OSError:
        return Path(tempfile.gettempdir()) / "loom-storefront-cache"


def _fetch_upstream_archive(cache_dir: Path, archive_url: Optional[str] = None) -> bytes:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / "loom-fabric-enterprise-main.zip"
    url = archive_url or os.environ.get("LOOM_ENTERPRISE_ARCHIVE_URL", "").strip() or DEFAULT_ARCHIVE_URL
    try:
        resp = httpx.get(url, follow_redirects=True, timeout=30.0)
        resp.raise_for_status()
        cached.write_bytes(resp.content)
        return resp.content
    except Exception:
        if cached.exists():
            return cached.read_bytes()
        raise


def _write_clean_enterprise_sources(
    zf: zipfile.ZipFile,
    *,
    enterprise_repo: Optional[Path],
    cache_dir: Optional[Path],
) -> None:
    root = Path(enterprise_repo).resolve() if enterprise_repo is not None else None
    if root is not None and (root / "loom_enterprise" / "gateway" / "app.py").exists():
        for current, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
            for fname in sorted(files):
                fpath = Path(current) / fname
                if fpath.is_symlink():
                    continue
                rel = fpath.relative_to(root).as_posix()
                if _is_excluded_file(rel, fpath):
                    continue
                zf.write(fpath, arcname=f"loom-fabric-enterprise/{rel}")
    else:
        raw_archive = _fetch_upstream_archive(_resolve_cache_dir(cache_dir))
        with zipfile.ZipFile(io.BytesIO(raw_archive), "r") as src_zip:
            for info in src_zip.infolist():
                if info.is_dir():
                    continue
                parts = info.filename.split("/", 1)
                rel = parts[1] if len(parts) == 2 else info.filename
                if not rel:
                    continue
                if any(part in EXCLUDE_DIRS for part in rel.split("/")):
                    continue
                lower_rel = rel.lower()
                if any(lower_rel.endswith(s) for s in EXCLUDE_SUFFIXES) or "/.env" in f"/{lower_rel}":
                    continue
                zf.writestr(f"loom-fabric-enterprise/{rel}", src_zip.read(info.filename))


def build_community_free_zip(
    *,
    enterprise_repo: Optional[Path],
    cache_dir: Optional[Path] = None,
) -> bytes:
    """Build a clean free Community Edition `.zip` with zero paid license files or secrets."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_clean_enterprise_sources(zf, enterprise_repo=enterprise_repo, cache_dir=cache_dir)
        quickstart = (
            "Loom Fabric Enterprise — Free Community Edition\n"
            "===============================================\n\n"
            "1. Start on Windows (PowerShell):\n"
            "   powershell -ExecutionPolicy Bypass -File .\\install.ps1\n\n"
            "2. Start on macOS / Linux:\n"
            "   chmod +x ./install.sh && ./install.sh\n\n"
            "3. Point any OpenAI-compatible client (Cursor, Continue, Open WebUI, custom scripts) to:\n"
            "   http://127.0.0.1:8088/v1\n\n"
            "4. Install as an app / companion dashboard:\n"
            "   Open http://127.0.0.1:8088/companion\n\n"
            "Need multi-node Mesh Autopilot, Game FPS Protection, or HIPAA/PCI compliance audit exports?\n"
            "Place any signed license.lic into ~/.clothos/license.lic (%USERPROFILE%\\.clothos\\license.lic).\n"
        )
        zf.writestr("loom-fabric-enterprise/QUICKSTART.txt", quickstart)
    return buf.getvalue()


def build_customer_bundle_zip(
    *,
    enterprise_repo: Optional[Path],
    license_json: str,
    order_id: str,
    customer_org: str,
    cache_dir: Optional[Path] = None,
) -> bytes:
    """Build an in-memory `.zip` containing clean app source, `license.lic`, and activation launchers."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_clean_enterprise_sources(zf, enterprise_repo=enterprise_repo, cache_dir=cache_dir)

        zf.writestr("loom-fabric-enterprise/license.lic", license_json)
        safe_org = customer_org.replace('"', "").replace("'", "")
        ps_activator = f"""# Auto-generated by VectorCore Storefront for Order {order_id} ({safe_org})
$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ClothosDir = Join-Path $env:USERPROFILE ".clothos"
New-Item -ItemType Directory -Force -Path $ClothosDir | Out-Null
Copy-Item (Join-Path $RepoDir "license.lic") (Join-Path $ClothosDir "license.lic") -Force
Write-Host "[Loom Enterprise] Installed license to $ClothosDir\\license.lic" -ForegroundColor Green
& (Join-Path $RepoDir "install.ps1") @args
"""
        sh_activator = f"""#!/usr/bin/env bash
# Auto-generated by VectorCore Storefront for Order {order_id} ({safe_org})
set -euo pipefail
REPO_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
mkdir -p "$HOME/.clothos"
cp "$REPO_DIR/license.lic" "$HOME/.clothos/license.lic"
echo "[Loom Enterprise] Installed license to $HOME/.clothos/license.lic"
chmod +x "$REPO_DIR/install.sh"
exec "$REPO_DIR/install.sh" "$@"
"""
        zf.writestr("loom-fabric-enterprise/ACTIVATE_AND_RUN.ps1", ps_activator)
        zf.writestr("loom-fabric-enterprise/ACTIVATE_AND_RUN.sh", sh_activator)

    return buf.getvalue()
