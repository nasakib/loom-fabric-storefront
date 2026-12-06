"""Optional SMTP fulfillment emailer (gracefully skipped when unconfigured)."""

from __future__ import annotations

from email.message import EmailMessage
import os
import smtplib


def send_fulfillment_email(
    *,
    to_email: str,
    customer_org: str,
    order_id: str,
    tier_name: str,
    download_page_url: str,
    license_json: str,
) -> bool:
    """Send customer receipt + attached `.lic` file if SMTP_HOST & SMTP_FROM are set."""
    smtp_host = os.environ.get("SMTP_HOST", "").strip()
    smtp_from = os.environ.get("SMTP_FROM", "").strip()
    if not smtp_host or not smtp_from or not to_email:
        return False

    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASS", "").strip()
    use_ssl = os.environ.get("SMTP_SSL", "").strip().lower() in ("1", "true", "yes")

    msg = EmailMessage()
    msg["Subject"] = f"Your Loom Fabric Enterprise License Key & Download ({order_id})"
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.set_content(
        f"Hello {customer_org},\n\n"
        f"Thank you for purchasing Loom Fabric Enterprise ({tier_name}).\n"
        f"Order ID: {order_id}\n\n"
        f"Your signed offline Ed25519 license key (`license.lic`) is attached.\n"
        f"You can also download both `license.lic` and the pre-activated software bundle anytime at:\n"
        f"{download_page_url}\n"
    )
    msg.add_attachment(
        license_json.encode("utf-8"),
        maintype="application",
        subtype="json",
        filename="license.lic",
    )

    try:
        if use_ssl:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15.0) as server:
                if smtp_user and smtp_pass:
                    server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15.0) as server:
                server.starttls()
                if smtp_user and smtp_pass:
                    server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        return True
    except (OSError, smtplib.SMTPException):
        return False
