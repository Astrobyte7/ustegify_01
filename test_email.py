#!/usr/bin/env python3
"""
Quick email diagnostic for Ustegify.

Usage:
    python test_email.py you@your-inbox.com

Reads the same settings from your .env. If BREVO_API_KEY is set it tests the
Brevo HTTPS API (recommended); otherwise it tests SMTP. Prints the exact result.
"""
import os
import sys
import json
import smtplib
import urllib.request
import urllib.error
from email.message import EmailMessage

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

FROM = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER") or "no-reply@ustegify.com"
BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "")
HOST = os.environ.get("SMTP_HOST", "")
PORT = int(os.environ.get("SMTP_PORT", "587"))
USER = os.environ.get("SMTP_USER", "")
PASS = os.environ.get("SMTP_PASS", "")

to = sys.argv[1] if len(sys.argv) > 1 else None
if not to:
    print("Usage: python test_email.py your-inbox@example.com")
    sys.exit(1)

SUBJECT = "Ustegify email test"
HTML = "<p>If you can read this, your Ustegify email settings work.</p>"
TEXT = "If you can read this, your Ustegify email settings work."


def via_api():
    print(f"Method = Brevo HTTPS API   From = {FROM}   To = {to}\n")
    payload = {"sender": {"email": FROM, "name": "Ustegify"},
               "to": [{"email": to}], "subject": SUBJECT,
               "htmlContent": HTML, "textContent": TEXT}
    req = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode(), method="POST",
        headers={"api-key": BREVO_API_KEY, "content-type": "application/json",
                 "accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print(f"\n[OK] SENT (HTTP {r.status}). Check the inbox (and spam) for {to}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        print(f"\n[FAILED] Brevo API HTTP {e.code}\n{body}\n")
        print("  - 401 -> BREVO_API_KEY is wrong (needs an API key 'xkeysib-...', not the SMTP key).")
        print("  - 400 sender -> SMTP_FROM isn't a verified sender / authenticated domain in Brevo.")
        sys.exit(1)
    except Exception as e:                # noqa: BLE001
        print(f"\n[FAILED] {type(e).__name__} - {e}")
        sys.exit(1)


def via_smtp():
    print(f"Method = SMTP {HOST}:{PORT}   User = {USER}   From = {FROM}   To = {to}\n")
    if not (HOST and USER and PASS):
        print("[FAILED] No email method configured. Set BREVO_API_KEY, or SMTP_HOST/USER/PASS, in .env")
        sys.exit(1)
    msg = EmailMessage()
    msg["Subject"] = SUBJECT
    msg["From"] = FROM
    msg["To"] = to
    msg.set_content(TEXT)
    msg.add_alternative(HTML, subtype="html")
    try:
        if PORT == 465:
            s = smtplib.SMTP_SSL(HOST, PORT, timeout=20)
        else:
            s = smtplib.SMTP(HOST, PORT, timeout=20)
            s.set_debuglevel(1)
            s.starttls()
        s.login(USER, PASS)
        s.send_message(msg)
        s.quit()
        print(f"\n[OK] SENT. Check the inbox (and spam) for {to}")
    except Exception as e:                # noqa: BLE001
        print(f"\n[FAILED] {type(e).__name__} - {e}\n")
        print("  - 535 auth   -> SMTP_USER / SMTP_PASS wrong.")
        print("  - 550 sender -> SMTP_FROM isn't verified in your mail provider.")
        print("  - timed out  -> your network blocks this port. Use BREVO_API_KEY (HTTPS) instead.")
        sys.exit(1)


if BREVO_API_KEY:
    via_api()
else:
    via_smtp()
