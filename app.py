"""
Ustegify — PIN-protected romantic surprise pages for couples.
Flask + SQLite + Razorpay (UPI / Cards / NetBanking).

Flow: Sign up -> activate (pay once) -> pick a template -> personalize -> publish -> share link + secret
6-digit PIN with your partner. Only they can unlock it.

Run locally:   python app.py          (test-mode payments, no keys needed)
Go live:       set RAZORPAY_KEY_ID + RAZORPAY_KEY_SECRET env vars.
"""
import os
import re
import json
import uuid
import random
import smtplib
import sqlite3
import urllib.request
import urllib.error
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import quote
from email.message import EmailMessage

from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, abort, g)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

try:                           # load a local .env file if present (never commit it)
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    import razorpay
except ImportError:            # app still runs in test mode without the SDK
    razorpay = None

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DB_PATH    = os.environ.get("DATABASE_PATH", os.path.join(BASE_DIR, "ustegify.db"))
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
ALLOWED_EXT = {"jpg", "jpeg", "png", "webp"}
PHOTO_MAX_MB = int(os.environ.get("PHOTO_MAX_MB", "2"))   # per-photo cap (jigsaw)
ACCOUNT_TTL_DAYS = int(os.environ.get("ACCOUNT_TTL_DAYS", "7"))  # accounts auto-delete after N days

app = Flask(__name__)
DEFAULT_SECRET = "dev-only-change-this-before-launch"
app.secret_key = (os.environ.get("SECRET_KEY") or DEFAULT_SECRET).strip().strip('"').strip("'")
app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024   # 6 MB uploads
# Railway/Render/Heroku sit behind a proxy — trust it for correct https URLs
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

# Treat it as production on any managed host, or when told to
IS_PROD = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RENDER") or
               os.environ.get("FLASK_ENV") == "production")

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,        # JS can never read the session cookie
    SESSION_COOKIE_SAMESITE="Lax",       # blocks cross-site cookie sending (CSRF defence)
    SESSION_COOKIE_SECURE=IS_PROD,       # https-only in production
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    PREFERRED_URL_SCHEME="https" if IS_PROD else "http",
    TEMPLATES_AUTO_RELOAD=not IS_PROD,
)

def _weak_secret(k):
    """A key is unusable in production if it is the default, a placeholder, or too short."""
    low = (k or "").lower()
    return (not k or k == DEFAULT_SECRET or len(k) < 32
            or any(w in low for w in ("change", "placeholder", "your-", "secret-key", "example")))


SETUP_PROBLEMS = []


def _preflight():
    """Print a clear startup report. On a managed host a missing SECRET_KEY is fatal,
    so say exactly what to do rather than dying with an opaque traceback."""
    import sys
    ok, problems = [], []

    if SECRET_SOURCE == "env":
        ok.append(f"SECRET_KEY from environment ({len(app.secret_key)} chars)")
    elif SECRET_SOURCE == "stored":
        ok.append("SECRET_KEY loaded from the database (auto-provisioned earlier)")
    else:
        ok.append("SECRET_KEY auto-generated and stored — secure, but it will change if the "
                  "database is reset, signing everyone out. Set SECRET_KEY in your host's "
                  "Variables tab to make it stable across deploys.")

    try:
        con = sqlite3.connect(DB_PATH); con.execute("SELECT 1"); con.close()
        ok.append(f"database writable ({DB_PATH})")
    except Exception as exc:                       # noqa: BLE001
        problems.append(f"Database is not writable at {DB_PATH} ({exc}).\n"
                        "      On Railway, add a Volume and set DATABASE_PATH=/data/ustegify.db")

    if os.access(UPLOAD_DIR, os.W_OK):
        ok.append("upload directory writable")
    else:
        problems.append(f"Upload directory {UPLOAD_DIR} is not writable.")

    ok.append(f"payments {'LIVE (Razorpay keys set)' if PAYMENTS_LIVE else 'in TEST mode (no keys)'}")
    ok.append(f"email {'configured' if EMAIL_READY else 'NOT configured (links shown on screen)'}")
    if not RZP_WEBHOOK_SECRET:
        ok.append("webhook disabled (RAZORPAY_WEBHOOK_SECRET not set)")

    watched = ["SECRET_KEY", "DATABASE_PATH", "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET",
               "RAZORPAY_WEBHOOK_SECRET", "SMTP_HOST", "SMTP_USER", "SMTP_PASS",
               "ADMIN_EMAIL", "SITE_URL", "PORT"]
    present = [v for v in watched if os.environ.get(v)]
    globals()["ENV_SEEN"] = present
    ok.append("variables visible to this process: " +
              (", ".join(present) if present else "NONE — the host is passing nothing in"))

    banner = "\n" + "=" * 68 + f"\n  {BRAND} starting — {'PRODUCTION' if IS_PROD else 'development'}\n" + "=" * 68
    for line in ok:
        banner += f"\n  [ok]   {line}"
    for line in problems:
        banner += f"\n  [FAIL] {line}"
    banner += "\n" + "=" * 68
    print(banner, file=sys.stderr, flush=True)

    if problems:
        SETUP_PROBLEMS.extend(problems)
        if IS_PROD:
            # Do NOT exit. A dead process only produces an opaque "healthcheck failed",
            # and the logs explaining why are easy to miss. Instead boot into setup mode:
            # the deploy succeeds, and visiting the site shows exactly what to fix.
            print("\n  Running in SETUP MODE — the site will show a configuration page\n"
                  "  until the [FAIL] items above are resolved.\n",
                  file=sys.stderr, flush=True)
            if _weak_secret(app.secret_key):
                # ephemeral random key: nobody can forge sessions with a known default,
                # and no real traffic is served in this mode anyway
                app.secret_key = os.urandom(32).hex()


@app.before_request
def _setup_gate():
    """While the app is misconfigured, serve one clear page instead of a broken site."""
    if not SETUP_PROBLEMS:
        return None
    if request.path.startswith("/static/") or request.path == "/healthz":
        return None
    return render_template("setup.html", problems=SETUP_PROBLEMS,
                           env_seen=globals().get("ENV_SEEN", [])), 503


BRAND      = "Ustegify"
PRICE_INR  = int(os.environ.get("PRICE_INR", "99"))    # launch price per page
MRP_INR    = int(os.environ.get("MRP_INR", "299"))     # struck-through price

# --- business identity (shown on the legal pages; override via env) ----------
SITE_URL        = os.environ.get("SITE_URL", "https://ustegify.com")
LEGAL_NAME      = os.environ.get("LEGAL_NAME", "Ustegify")
SUPPORT_EMAIL   = os.environ.get("SUPPORT_EMAIL", "hello@ustegify.com")
BUSINESS_CITY   = os.environ.get("BUSINESS_CITY", "Ahmedabad, Gujarat, India")
BUSINESS_ADDR   = os.environ.get("BUSINESS_ADDRESS", "")   # full address, if you have one
JURISDICTION    = os.environ.get("JURISDICTION", "Ahmedabad, Gujarat")
ADMIN_EMAIL     = os.environ.get("ADMIN_EMAIL", "")        # who may open /admin
LEGAL_UPDATED   = os.environ.get("LEGAL_UPDATED", "30 July 2026")

RZP_KEY    = os.environ.get("RAZORPAY_KEY_ID", "")
RZP_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "")
RZP_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
PAYMENTS_LIVE = bool(RZP_KEY and RZP_SECRET and razorpay)

# How checkout behaves when Razorpay keys are absent:
#   pending  - show "payment integration is pending" (default; nobody can activate)
#   simulate - test button that activates without charging
#   free     - activation granted free (useful for a soft launch or beta)
PAYMENTS_MODE = (os.environ.get("PAYMENTS_MODE", "") or "").strip().lower()
if PAYMENTS_LIVE:
    PAYMENTS_MODE = "live"
elif PAYMENTS_MODE not in ("simulate", "free", "pending"):
    PAYMENTS_MODE = "pending"
rzp = razorpay.Client(auth=(RZP_KEY, RZP_SECRET)) if PAYMENTS_LIVE else None

# Passwordless "email login" — magic links. Emails are sent if SMTP is set,
# otherwise the link is shown on screen so login still works before SMTP exists.
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_FROM = os.environ.get("SMTP_FROM") or SMTP_USER or "no-reply@ustegify.com"
SMTP_READY = bool(SMTP_HOST and SMTP_USER and SMTP_PASS)
# Preferred: send over Brevo's HTTPS API (port 443 — never blocked, unlike SMTP ports)
BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "")
EMAIL_READY = bool(BREVO_API_KEY or SMTP_READY)
login_serializer = URLSafeTimedSerializer(app.secret_key, salt="ustegify-email-login")
reset_serializer = URLSafeTimedSerializer(app.secret_key, salt="ustegify-password-reset")
_last_smtp_error = [None]         # remembers why the most recent send failed


def _brevo_api_send(to, subject, html, text):
    """Send via Brevo's transactional HTTPS API (bypasses blocked SMTP ports)."""
    payload = {
        "sender": {"email": SMTP_FROM, "name": BRAND},
        "to": [{"email": to}],
        "subject": subject,
        "htmlContent": html,
    }
    if text:
        payload["textContent"] = text
    req = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"api-key": BREVO_API_KEY, "content-type": "application/json",
                 "accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return (200 <= r.status < 300), None
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:200]
        return False, f"Brevo API HTTP {e.code}: {body}"
    except Exception as e:                 # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"



def _email_shell(heading, lead, cta_text, link, footer):
    """Simple, well-balanced HTML. Heavy images/links or thin HTML look spammy."""
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;max-width:520px;margin:0 auto;'
        'padding:24px;color:#333">'
        f'<h2 style="margin:0 0 12px;font-size:20px;color:#c2185b">{heading}</h2>'
        f'<p style="font-size:15px;line-height:1.55;margin:0 0 18px">{lead}</p>'
        f'<p style="margin:0 0 18px"><a href="{link}" '
        'style="background:#c2185b;color:#ffffff;padding:12px 24px;border-radius:6px;'
        f'text-decoration:none;font-size:15px;display:inline-block">{cta_text}</a></p>'
        '<p style="font-size:13px;line-height:1.5;color:#666;margin:0 0 6px">'
        'If the button does not work, copy this address into your browser:</p>'
        f'<p style="font-size:12px;color:#888;word-break:break-all;margin:0 0 18px">{link}</p>'
        f'<p style="font-size:12px;line-height:1.5;color:#888;margin:0;border-top:1px solid #eee;'
        f'padding-top:14px">{footer}</p></div>')

def _build_message(to, subject, html, text):
    """Build a properly-formed message. Correct headers matter a lot for
    landing in the inbox rather than the spam folder."""
    from email.utils import formatdate, make_msgid, formataddr
    domain = SMTP_FROM.split("@")[-1] if "@" in SMTP_FROM else "ustegify.com"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((BRAND, SMTP_FROM))     # "Ustegify <info@…>"
    msg["To"] = to
    msg["Reply-To"] = SMTP_FROM
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=domain)
    # transactional signals — these measurably improve deliverability
    msg["Auto-Submitted"] = "auto-generated"
    msg["X-Auto-Response-Suppress"] = "OOF, AutoReply"
    msg["List-Unsubscribe"] = f"<mailto:{SMTP_FROM}?subject=unsubscribe>"
    msg.set_content(text or "Open the link in this email to continue.")
    msg.add_alternative(html, subtype="html")
    return msg


def _smtp_send(to, subject, html, text):
    """Send over SMTP — implicit SSL on port 465, otherwise STARTTLS."""
    msg = _build_message(to, subject, html, text)
    try:
        if SMTP_PORT == 465:
            s = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=15)
        else:
            s = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15)
            s.starttls()
        s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)
        s.quit()
        return True, None
    except Exception as e:                 # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def send_email(to, subject, html, text=None):
    """Send an email. Prefers the Brevo HTTPS API, falls back to SMTP.
    Returns True on success, False if not configured / send failed."""
    if BREVO_API_KEY:
        ok, err = _brevo_api_send(to, subject, html, text)
    elif SMTP_READY:
        ok, err = _smtp_send(to, subject, html, text)
    else:
        _last_smtp_error[0] = None
        return False
    _last_smtp_error[0] = None if ok else err
    if not ok:
        app.logger.warning("Email send failed: %s", err)
    return ok

# --------------------------------------------------------------------------
# Template catalogue  (add a new dict entry + a viewer file = new product)
# --------------------------------------------------------------------------
TEMPLATES = {
    "birthday2": dict(
        name="Birthday Bash", emoji="🎈", cat="celebrate", new=True,
        tagline="A bright, playful party: pop balloons, blow out the cake, then unwrap your gift.",
        thumb="linear-gradient(140deg,#ffd36e,#ff8fb1 55%,#8ad7ff)",
        fields=[
            dict(key="message", label="Message inside the gift box", type="textarea", required=True,
                 ph="This is the one they read after unwrapping the gift — make it count."),
            dict(key="age", label="Their new age (candles on the cake)", type="number", ph="e.g. 24",
                 hint="Sets how many candles they blow out. Leave blank for a classic 5."),
            dict(key="wish", label="One little wish for them (optional)", type="text",
                 ph="e.g. May every wish this year land right in your lap 🎂"),
        ]),
    "birthday": dict(
        name="Happy Birthday", emoji="🎂", cat="celebrate",
        tagline="Balloons rise, they blow out the candles, confetti falls — then your words appear.",
        thumb="linear-gradient(140deg,#ff8a75,#ff5c8d 55%,#ffb86b)",
        fields=[
            dict(key="message", label="Your birthday message", type="textarea", required=True,
                 ph="Write from the heart — this appears after the candles go out."),
            dict(key="age", label="Their new age (optional, shown as a badge)", type="number", ph="e.g. 24"),
        ]),
    "anniversary": dict(
        name="Happy Anniversary", emoji="💞", cat="celebrate",
        tagline="A live counter of every single day, hour and second you've loved them.",
        thumb="linear-gradient(140deg,#b06bff,#ff5c8d)",
        fields=[
            dict(key="start_date", label="The day it all began", type="date", required=True),
            dict(key="message", label="Your anniversary message", type="textarea", required=True,
                 ph="Tell them what these years have meant to you."),
        ]),
    "surprise": dict(
        name="Surprise Message", emoji="💌", cat="message",
        tagline="A sealed envelope they tap open — hearts burst out with your note.",
        thumb="linear-gradient(140deg,#ff5c8d,#ff9d6b)",
        fields=[
            dict(key="message", label="Your surprise message", type="textarea", required=True,
                 ph="No occasion needed. Just say it."),
        ]),
    "name": dict(
        name="Animated Name", emoji="✨", cat="message",
        tagline="Their name written in light, letter by letter, then your lines fade in.",
        thumb="linear-gradient(140deg,#6b7bff,#c86bff)",
        fields=[
            dict(key="lines", label="Your love lines — one thought per line", type="textarea", required=True,
                 ph="The name I look for in every crowd\nThe name that sounds like home\n…"),
        ]),
    "letter": dict(
        name="Digital Love Letter", emoji="🖋️", cat="message",
        tagline="A wax-sealed letter that types itself out, word by word, like it's 1899.",
        thumb="linear-gradient(140deg,#e0925c,#b0543f)",
        fields=[
            dict(key="body", label="Your letter", type="textarea", required=True, big=True,
                 ph="My dearest…"),
        ]),
    "jigsaw": dict(
        name="Photo Jigsaw", emoji="🧩", cat="game",
        tagline="They solve a puzzle of your photo to unlock the hidden message.",
        thumb="linear-gradient(140deg,#37b58c,#6b7bff)",
        needs_photo=True,
        fields=[
            dict(key="grid", label="Difficulty", type="select",
                 options=[("3", "Easy — 3 × 3"), ("4", "Challenge — 4 × 4")]),
            dict(key="message", label="Hidden message (revealed when solved)", type="textarea", required=True,
                 ph="Piece by piece, you completed me…"),
        ]),
    "scratch": dict(
        name="Scratch Card", emoji="🎟️", cat="game",
        tagline="A golden scratch card hiding your secret confession under the foil.",
        thumb="linear-gradient(140deg,#eec98a,#ff5c8d)",
        fields=[
            dict(key="message", label="Hidden message under the foil", type="textarea", required=True,
                 ph="Congratulations! You've won…"),
        ]),
    "countdown": dict(
        name="Midnight Countdown", emoji="⏳", cat="celebrate", new=True,
        tagline="A live countdown to your big moment — fireworks and your message at zero.",
        thumb="linear-gradient(140deg,#1f2a63,#eec98a)",
        fields=[
            dict(key="event", label="What are we counting down to?", type="text", required=True,
                 ph="e.g. Priya's 25th Birthday 🎂"),
            dict(key="target", label="The exact moment (their timezone)", type="datetime", required=True,
                 hint="Send it the night before — the page erupts exactly at zero."),
            dict(key="message", label="Message revealed when the clock hits zero", type="textarea", required=True,
                 ph="It's finally here! The first thing I wanted you to read today is…"),
        ]),
    "reasons": dict(
        name="Reasons I Love You", emoji="🌟", cat="message", new=True,
        tagline="A deck of golden cards — they flip each one to discover a reason.",
        thumb="linear-gradient(140deg,#7b3fbf,#eec98a)",
        fields=[
            dict(key="reasons", label="Your reasons — one per line", type="textarea", required=True, big=True,
                 ph="The way you laugh at your own jokes\nHow you always save me the last bite\nYour good-morning voice\n…",
                 hint="5–12 reasons feels perfect. Each becomes its own card."),
            dict(key="message", label="Final note (after all cards are flipped)", type="textarea", required=True,
                 ph="…and a thousand more I'm still discovering."),
        ]),
    "openwhen": dict(
        name="Open When… Letters", emoji="📮", cat="message", new=True,
        tagline="A shelf of sealed mini-letters: open when you're sad, when you miss me…",
        thumb="linear-gradient(140deg,#a3542e,#ffb86b)",
        fields=[
            dict(key="letters", label="Your letters — one per line as:  feeling | message", type="textarea",
                 required=True, big=True,
                 ph="you're sad | Close your eyes. That warmth on your shoulder? Me.\nyou miss me | Check the distance between us: 0 cm in my head.\nyou can't sleep | I'm counting the same stars. Meet me in the dream.",
                 hint="Format: feeling | message — each line becomes a sealed envelope."),
        ]),
    "wheel": dict(
        name="Wheel of Love", emoji="🎡", cat="game", new=True,
        tagline="They spin a carnival wheel of promises and date ideas — fate decides.",
        thumb="linear-gradient(140deg,#2a1a52,#ff5c8d)",
        fields=[
            dict(key="prizes", label="Wheel prizes — one per line", type="textarea", required=True, big=True,
                 ph="Long drive tonight 🌙\nI'll cook your favourite 👨‍🍳\nMovie + popcorn, your pick 🍿\nIce-cream date 🍦\n100 kisses, redeemable now 😘\nYou choose anything 💝",
                 hint="4–8 promises works best. They can spin as many times as they like."),
            dict(key="note", label="Little note under the wheel (optional)", type="textarea",
                 ph="Every prize is real. I checked with the management (me)."),
        ]),
    "quiz": dict(
        name="How Well Do You Know Me?", emoji="🧠", cat="game", new=True,
        tagline="A cheeky couples quiz with a score, a title and your message at the end.",
        thumb="linear-gradient(140deg,#0e6b6b,#6b7bff)",
        fields=[
            dict(key="questions", label="Questions — one per line as:  question | correct | wrong | wrong", type="textarea",
                 required=True, big=True,
                 ph="My biggest fear? | Losing you | Lizards | Slow WiFi\nMy comfort food? | Maggi at 2am | Kale salad | Air\nWhat I love most about you? | Everything | Your playlist | Your punctuality",
                 hint="Format: question | correct answer | wrong option | wrong option. 4–8 questions is ideal."),
            dict(key="message", label="Message shown with their score", type="textarea", required=True,
                 ph="Whatever you scored — you already know my heart by heart."),
        ]),
    "proposal": dict(
        name="The Big Question", emoji="💍", cat="special", new=True,
        tagline="One question, two buttons — and the “No” button runs away. Yes is destiny.",
        thumb="linear-gradient(140deg,#8c1d3f,#ff5c8d)",
        fields=[
            dict(key="question", label="Your big question", type="text", required=True,
                 ph="Will you be my Valentine? / girlfriend? / forever?"),
            dict(key="message", label="Message after they say YES", type="textarea", required=True,
                 ph="I knew it. I've known since the day we met…"),
        ]),
    "constellation": dict(
        name="Written in the Stars", emoji="🌌", cat="special", new=True,
        tagline="They connect glowing stars to draw your heart constellation in the night sky.",
        thumb="linear-gradient(140deg,#050b2e,#6b7bff)",
        fields=[
            dict(key="message", label="Message revealed when the constellation completes", type="textarea", required=True,
                 ph="Out of 200 billion stars, my universe still points to you."),
        ]),
    "nightsky": dict(
        name="The Sky That Night", emoji="🔭", cat="astronomy", new=True,
        tagline="The real night sky from your date — they drag to rotate it and light up constellations.",
        thumb="linear-gradient(140deg,#050a24,#1b3a8f 55%,#7aa7ff)",
        fields=[
            dict(key="date", label="The night that mattered", type="date", required=True,
                 hint="The moon phase shown is calculated for this exact date."),
            dict(key="place", label="Where you were", type="text", ph="e.g. Ahmedabad, Gujarat"),
            dict(key="message", label="Message revealed once they light every constellation",
                 type="textarea", required=True,
                 ph="Under this same sky, I decided you were my favourite person."),
        ]),
    "universe": dict(
        name="You Are My Universe", emoji="🪐", cat="astronomy", new=True,
        tagline="A living solar system — they tap each orbiting planet to collect a reason.",
        thumb="linear-gradient(140deg,#0a0620,#4b2a8f 55%,#ff9d6b)",
        fields=[
            dict(key="reasons", label="One reason per planet — one per line", type="textarea",
                 required=True, big=True,
                 ph="You make ordinary days feel rare\nYou laugh at my worst jokes\nYou remember the small things",
                 hint="Up to 8 lines. Each becomes a planet orbiting you."),
            dict(key="message", label="Final message when every planet is visited", type="textarea",
                 required=True, ph="Everything I have orbits you."),
        ]),
    "meteor": dict(
        name="Make a Wish", emoji="🌠", cat="astronomy", new=True,
        tagline="A meteor shower they tap to catch — every shooting star holds a wish for them.",
        thumb="linear-gradient(140deg,#04061a,#2b1b6b 55%,#ffd36e)",
        fields=[
            dict(key="shower", label="Which real meteor shower", type="select",
                 options=[("perseids", "Perseids — August, from Perseus"),
                          ("geminids", "Geminids — December, from Gemini"),
                          ("leonids", "Leonids — November, from Leo"),
                          ("quadrantids", "Quadrantids — January, from Bootes"),
                          ("lyrids", "Lyrids — April, from Lyra"),
                          ("orionids", "Orionids — October, from Orion"),
                          ("etaaquariids", "Eta Aquariids — May, from Aquarius")],
                 hint="Meteors radiate from this shower's real radiant, with its real peak date and rate."),
            dict(key="wishes", label="Your wishes for them — one per line", type="textarea",
                 required=True, big=True,
                 ph="I wish you softer mornings\nI wish you courage on the hard days\nI wish you everything you keep quiet about",
                 hint="Each line is hidden inside one shooting star."),
            dict(key="message", label="Message after every wish is caught", type="textarea",
                 required=True, ph="I ran out of stars before I ran out of wishes for you."),
        ]),
    "dna": dict(
        name="Sequenced", emoji="🧬", cat="biology", new=True,
        tagline="Their name, written in real codons — they unzip the helix and translate it themselves.",
        thumb="linear-gradient(140deg,#04241f,#0e7a5f 55%,#7ce0c0)",
        fields=[
            dict(key="gene_name", label="Name of the gene", type="text", required=True,
                 ph="e.g. LOVE1", hint="Written in italics on the locus card, like a real gene symbol."),
            dict(key="chromosome", label="Chromosome it sits on", type="select",
                 options=[(str(i), "Chromosome " + str(i)) for i in range(1, 23)] + [("X", "Chromosome X"), ("Y", "Chromosome Y")]),
            dict(key="fn", label="Gene function (one line, lab-report style)", type="text",
                 ph="e.g. Encodes a protein responsible for uncontrollable smiling"),
            dict(key="message", label="Message revealed once the protein folds", type="textarea",
                 required=True, ph="Every cell in me is running your code."),
        ]),
    "punnett": dict(
        name="The Genetics of Us", emoji="🧫", cat="biology", new=True,
        tagline="Real Punnett squares for three traits — they flip each cell to see the odds.",
        thumb="linear-gradient(140deg,#1a0a2e,#7b3fa0 55%,#f0a6d0)",
        fields=[
            dict(key="t1", label="Trait 1", type="select", options=[("tongue", "Tongue rolling"), ("dimples", "Dimples"), ("widow", "Widow's peak"), ("freckles", "Freckles"), ("earlobe", "Free earlobes"), ("cleft", "Cleft chin")], required=True),
            dict(key="t1a", label="Trait 1 — your genotype", type="select", options=[("DD", "Both copies dominant (DD)"), ("Dd", "One of each (Dd)"), ("dd", "Both recessive (dd)")]),
            dict(key="t1b", label="Trait 1 — their genotype", type="select", options=[("DD", "Both copies dominant (DD)"), ("Dd", "One of each (Dd)"), ("dd", "Both recessive (dd)")]),
            dict(key="t2", label="Trait 2", type="select", options=[("tongue", "Tongue rolling"), ("dimples", "Dimples"), ("widow", "Widow's peak"), ("freckles", "Freckles"), ("earlobe", "Free earlobes"), ("cleft", "Cleft chin")], required=True),
            dict(key="t2a", label="Trait 2 — your genotype", type="select", options=[("DD", "Both copies dominant (DD)"), ("Dd", "One of each (Dd)"), ("dd", "Both recessive (dd)")]),
            dict(key="t2b", label="Trait 2 — their genotype", type="select", options=[("DD", "Both copies dominant (DD)"), ("Dd", "One of each (Dd)"), ("dd", "Both recessive (dd)")]),
            dict(key="t3", label="Trait 3", type="select", options=[("tongue", "Tongue rolling"), ("dimples", "Dimples"), ("widow", "Widow's peak"), ("freckles", "Freckles"), ("earlobe", "Free earlobes"), ("cleft", "Cleft chin")], required=True),
            dict(key="t3a", label="Trait 3 — your genotype", type="select", options=[("DD", "Both copies dominant (DD)"), ("Dd", "One of each (Dd)"), ("dd", "Both recessive (dd)")]),
            dict(key="t3b", label="Trait 3 — their genotype", type="select", options=[("DD", "Both copies dominant (DD)"), ("Dd", "One of each (Dd)"), ("dd", "Both recessive (dd)")]),
            dict(key="message", label="Message after all three crosses are solved", type="textarea",
                 required=True, ph="Whatever the alleles say, I'd pick you every generation."),
        ]),
    "neuro": dict(
        name="Love, Biochemically", emoji="🧠", cat="biology", new=True,
        tagline="A firing synapse — they release each neurotransmitter to read what triggers it.",
        thumb="linear-gradient(140deg,#160a24,#4a2a8f 55%,#ffb3d9)",
        fields=[
            dict(key="dopamine", label="Dopamine — what gives you the reward hit", type="text",
                 required=True, ph="e.g. Your name lighting up my phone screen"),
            dict(key="oxytocin", label="Oxytocin — what makes you feel bonded", type="text",
                 required=True, ph="e.g. Falling asleep mid-sentence on a call with you"),
            dict(key="serotonin", label="Serotonin — what steadies you", type="text",
                 required=True, ph="e.g. Knowing you're in the next room"),
            dict(key="norepinephrine", label="Norepinephrine — what still makes your pulse jump", type="text",
                 required=True, ph="e.g. You walking in wearing that one shirt"),
            dict(key="message", label="Final message once the cascade completes", type="textarea",
                 required=True, ph="They call it a chemical imbalance. I call it you."),
        ]),
    "friendship": dict(
        name="Happy Friendship Day", emoji="🫶", cat="friendship", new=True,
        tagline="A bright friendship-day card — they high-five you back to set off the confetti.",
        thumb="linear-gradient(140deg,#ffd36e,#6bd6c0 55%,#8ab6ff)",
        fields=[
            dict(key="message", label="Your friendship message", type="textarea", required=True,
                 ph="To the one who's seen me at my worst and stuck around anyway…"),
            dict(key="years", label="Years of friendship (optional badge)", type="number", ph="e.g. 8"),
            dict(key="memory", label="An inside joke or favourite memory (optional)", type="text",
                 ph="e.g. Still not over that Goa trip 😎",
                 hint="Shown as a little note on the card."),
        ]),
    "bff": dict(
        name="Best-Friend Certificate", emoji="📜", cat="friendship", new=True,
        tagline="An official certificate of best-friendship — they tap the gold seal to make it official.",
        thumb="linear-gradient(140deg,#f6e6b8,#e0a94e 55%,#b06be0)",
        fields=[
            dict(key="title", label="The honour being awarded", type="text",
                 ph="e.g. Certified Ride-or-Die / Chief Chai Companion",
                 hint="This is the title printed on the certificate."),
            dict(key="message", label="The citation (why they've earned it)", type="textarea", required=True,
                 ph="For years of loyalty, terrible advice taken anyway, and never letting me eat alone…"),
            dict(key="since", label="Friends since (optional)", type="text", ph="e.g. 2015 / Class 8 / that one wedding"),
        ]),
}

# Display order + labels for template categories
CATEGORIES = {
    "celebrate":  ("🎉", "Celebrations"),
    "message":    ("💌", "Messages & letters"),
    "friendship": ("🫶", "Friendship"),
    "astronomy":  ("🔭", "Astronomy"),
    "biology":    ("🧬", "Biology"),
    "game":       ("🎮", "Games & puzzles"),
    "special":    ("💍", "Special moments"),
}

# Pre-filled sample pages shown on the public demo links
DEMO_PAGES = {
    "birthday": dict(content=dict(
        message=("Another year of you — my favourite person, my loudest laugh, "
                 "my softest place to land.\n\nI hope this year brings you even half "
                 "the joy you bring me. Now close your eyes and make a wish… "
                 "I already got mine. ❤️"),
        age="24")),
    "birthday2": dict(content=dict(
        message=("HAPPY BIRTHDAY, my favourite human! 🎉\n\nI wanted your day to start "
                 "with a little party that's just ours — no crowd, no noise, just you, "
                 "me and a cake that never runs out.\n\nThank you for being the best thing "
                 "that ever happened to my ordinary days. Now go make a wish — I'll be here "
                 "making sure it comes true. ❤️"),
        age="24",
        wish="May this year be as bright, loud and wonderful as your laugh. 🎂")),
    "anniversary": dict(content=dict(
        start_date="2023-02-14",
        message=("Somewhere between our first hello and this very second, you became "
                 "my favourite habit, my calmest place, my best decision.\n\nHere's to "
                 "every ordinary day that felt extraordinary because you were in it."))),
    "surprise": dict(content=dict(
        message=("I couldn't wait for a birthday or an anniversary — you are the "
                 "occasion.\n\nI just wanted to hide a little “I love you” somewhere "
                 "only you could find it. Found it. Now you know. 💘"))),
    "name": dict(content=dict(
        lines=("The name I look for in every crowd\nThe name that sounds like home\n"
               "The name my heart spells on repeat\nThe name written all over my future"))),
    "letter": dict(content=dict(
        body=("My dearest,\n\nSome things are too big for a text message, so I wrote "
              "you a letter instead.\n\nThank you — for laughing at my worst jokes, for "
              "knowing when I need silence and when I need samosas, for making even "
              "Monday mornings feel worth waking up for.\n\nI don't know what I did to "
              "deserve you, but I intend to keep doing it for a very, very long time.\n\n"
              "Forever yours,"))),
    "jigsaw": dict(content=dict(
        grid="3",
        message="Piece by piece, moment by moment — you completed me. 🧩❤️")),
    "scratch": dict(content=dict(
        message=("CONGRATULATIONS! 🎉\nYou've won a lifetime supply of my terrible "
                 "jokes, unlimited hugs, and one heart that beats only for you.\n"
                 "No returns. No exchanges. 💘"))),
    "countdown": dict(content=dict(
        event="Priya's 25th Birthday 🎂",
        target="2026-12-31T00:00",
        message=("IT'S YOUR DAY! 🎂✨\n\nBefore the calls, the cake and the chaos — "
                 "I wanted to be the very first. Happy birthday, my love.\n\n"
                 "Now check under your pillow. 😉"))),
    "reasons": dict(content=dict(
        reasons=("The way you laugh at your own jokes before finishing them\n"
                 "How you always save me the last bite (reluctantly)\n"
                 "Your sleepy good-morning voice\n"
                 "The way you dance while brushing your teeth\n"
                 "How fiercely you love the people you love\n"
                 "That you chose me — and keep choosing me"),
        message=("…and about a thousand more that I'm still discovering.\n"
                 "Ask me again tomorrow — the list will be longer. 💛"))),
    "openwhen": dict(content=dict(
        letters=("you're sad | Close your eyes. Feel that warmth on your shoulder? That's me. I'm right there, and this feeling will pass. 🫂\n"
                 "you miss me | Check the distance between us: exactly 0 cm in my head. Now call me, silly.\n"
                 "you can't sleep | I'm probably counting the same stars. Meet me in the dream — usual place. 🌙\n"
                 "you're angry with me | You're right. I'm sorry. Also you look cute when you're angry, which is very unfair to me.\n"
                 "you need a laugh | Remember the auto-rickshaw incident? Yeah. We agreed never to speak of it. 😂")),),
    "wheel": dict(content=dict(
        prizes=("Long drive tonight 🌙\nI'll cook your favourite 👨‍🍳\nMovie + popcorn, your pick 🍿\n"
               "Ice-cream date 🍦\n100 kisses, redeemable now 😘\nYou choose anything 💝"),
        note="Every prize is 100% real. Verified by the management (me).")),
    "quiz": dict(content=dict(
        questions=("My biggest fear? | Losing you | Lizards | Slow WiFi\n"
                   "My 2am comfort food? | Maggi | Kale salad | Air\n"
                   "My favourite view? | You, laughing | The Taj Mahal | Marine Drive\n"
                   "What did I fall for first? | Your smile | Your bio | Your handwriting"),
        message=("Whatever you scored — relax. You already know my heart by heart. "
                 "The rest is just trivia. 💞"))),
    "proposal": dict(content=dict(
        question="Priya, will you be mine — officially, forever?",
        message=("I KNEW IT. 💍\n\nHonestly, I've known since the day you stole my fries "
                 "and my heart in the same minute.\n\nThis page is timestamped, "
                 "screenshotted and legally binding in the court of us. No take-backs. "
                 "I love you."))),
    "constellation": dict(content=dict(
        message=("Out of 200 billion stars in this galaxy, my universe still points "
                 "to you.\n\nAstronomers name stars after the brightest things they know. "
                 "So I named these ones {name}. Officially registered — in my heart, "
                 "forever.").replace("{name}", "after you"))),
    "nightsky": dict(content=dict(
        date="2023-02-14",
        place="Ahmedabad, Gujarat",
        message=("Under this exact sky, on this exact night, I stopped wondering whether "
                 "you were the one.\n\nEvery star you just traced was up there that evening too — "
                 "same light, same distance, same quiet witness. They have been burning for "
                 "millions of years just to be the backdrop of that one moment.\n\n"
                 "Wherever we end up, that sky is still ours."))),
    "universe": dict(content=dict(
        reasons=("You make ordinary Tuesdays feel rare\n"
                 "You laugh at my worst jokes anyway\n"
                 "You remember the tiny things I mention once\n"
                 "You are gentle with me on my loud days\n"
                 "You make chai exactly the way I like it\n"
                 "You never once made me feel like too much"),
        message=("Astronomers say everything orbits something heavier than itself.\n\n"
                 "So this is my confession: everything I have — every plan, every ordinary "
                 "evening, every version of the future I bother imagining — quietly orbits you."))),
    "meteor": dict(content=dict(
        shower="perseids",
        wishes=("I wish you softer mornings\n"
                "I wish you courage on the hard days\n"
                "I wish you people who see you clearly\n"
                "I wish you everything you keep quiet about\n"
                "I wish you rest without guilt\n"
                "I wish you a life that feels like yours"),
        message=("I ran out of shooting stars long before I ran out of wishes for you.\n\n"
                 "So I am keeping the rest — and spending the years quietly making them "
                 "come true instead."))),
    "dna": dict(content=dict(
        gene_name="SWETA1",
        chromosome="14",
        fn="Encodes a protein responsible for uncontrollable smiling on sight",
        message=("Here is the thing about the central dogma: information only ever flows one "
                 "way, DNA to RNA to protein, and it never runs backwards.\n\n"
                 "That is roughly how I feel about you. Transcribed once, translated once, "
                 "folded into something that only works this one way.\n\n"
                 "Every cell I have is quietly running your code."))),
    "punnett": dict(content=dict(
        t1="dimples", t1a="Dd", t1b="Dd",
        t2="tongue", t2a="DD", t2b="dd",
        t3="widow", t3a="Dd", t3b="dd",
        message=("Three crosses, nine little boxes, and a pile of probabilities.\n\n"
                 "Here is the part Mendel never got around to modelling: whatever the alleles "
                 "come out as, I would run this cross again every single generation."))),
    "neuro": dict(content=dict(
        dopamine="Your name lighting up my phone screen at 11pm",
        oxytocin="Falling asleep mid-sentence on a call with you",
        serotonin="Knowing you are in the next room, doing absolutely nothing",
        norepinephrine="You walking in wearing that one blue shirt",
        message=("Four molecules. That is genuinely all it is, chemically speaking.\n\n"
                 "A catecholamine for wanting, a nonapeptide for staying, a monoamine for "
                 "steadiness, and one more for the part where my hands shake.\n\n"
                 "People call that a chemical imbalance. I have read the literature. "
                 "I am calling it you."))),
    "friendship": dict(content=dict(
        message=("Happy Friendship Day, you absolute legend. 🫶\n\nThank you for being my "
                 "unpaid therapist, my partner in every bad idea, and the only person who "
                 "laughs at my jokes (even the terrible ones).\n\nHere's to many more years "
                 "of chaos, chai and 2am voice notes. I'd pick you all over again."),
        years="8",
        memory="Still not over that Goa trip 😎")),
    "bff": dict(content=dict(
        title="Certified Ride-or-Die 🏆",
        message=("Awarded to the world's most reliable partner-in-crime, for outstanding "
                 "service in loyalty, snack-sharing, and answering the phone at 2am without "
                 "complaint.\n\nThis certificate is non-transferable, permanent, and legally "
                 "binding in the court of friendship."),
        since="Class 8")),
}

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  email TEXT UNIQUE NOT NULL,
  pw TEXT NOT NULL,
  created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  template TEXT NOT NULL,
  slug TEXT UNIQUE NOT NULL,
  recipient TEXT NOT NULL,
  sender TEXT NOT NULL,
  pin TEXT NOT NULL,
  photo TEXT,
  content TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft',
  created TEXT NOT NULL,
  published TEXT
);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  page_id INTEGER,
  order_id TEXT,
  payment_id TEXT,
  amount INTEGER,
  status TEXT,
  created TEXT
);
CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deleted_accounts(
  email TEXT PRIMARY KEY,
  deleted_at TEXT NOT NULL
);
"""

def init_db():
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    con.commit()
    con.close()

init_db()

# --------------------------------------------------------------------------
# Account expiry — accounts (and everything they own) auto-delete after N days
# --------------------------------------------------------------------------
_last_purge = [0.0]

def purge_expired():
    """Delete accounts whose 7-day window has elapsed, plus their pages, photos, payments.
    The window counts from the latest successful payment for paid accounts, else from signup."""
    now_dt = datetime.utcnow()
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            """SELECT u.id AS id, u.created AS created,
                      (SELECT MAX(p.created) FROM payments p
                        WHERE p.user_id = u.id AND p.status IN ('paid','test')) AS last_pay
               FROM users u""").fetchall()
        ids = []
        for r in rows:
            anchor = r["last_pay"] or r["created"]
            try:
                adt = datetime.fromisoformat(anchor)
            except (ValueError, TypeError):
                continue
            if adt + timedelta(days=ACCOUNT_TTL_DAYS) < now_dt:
                ids.append(r["id"])
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        # remember which emails were removed (so login can explain the deletion)
        stamp = now_dt.isoformat(timespec="seconds")
        for r in con.execute(f"SELECT email FROM users WHERE id IN ({marks})", ids):
            con.execute("INSERT OR REPLACE INTO deleted_accounts(email, deleted_at) VALUES(?,?)",
                        (r["email"], stamp))
        for r in con.execute(
                f"SELECT photo FROM pages WHERE user_id IN ({marks}) AND photo IS NOT NULL", ids):
            try:
                os.remove(os.path.join(UPLOAD_DIR, r["photo"]))
            except OSError:
                pass
        con.execute(f"DELETE FROM pages    WHERE user_id IN ({marks})", ids)
        con.execute(f"DELETE FROM payments WHERE user_id IN ({marks})", ids)
        con.execute(f"DELETE FROM users    WHERE id      IN ({marks})", ids)
        con.commit()
    finally:
        con.close()

def maybe_purge():
    """Run the purge at most once an hour (no scheduler needed for this app)."""
    import time
    if time.time() - _last_purge[0] > 3600:
        _last_purge[0] = time.time()
        try:
            purge_expired()
        except Exception:
            pass

def account_anchor(user):
    """Timestamp the 7-day window counts from: latest successful payment, else signup."""
    last = q("SELECT MAX(created) AS c FROM payments WHERE user_id=? AND status IN ('paid','test')",
             (user["id"],), one=True)
    if last and last["c"]:
        return last["c"], True
    return user["created"], False

def account_days_left(user):
    """Whole days remaining before this account auto-deletes."""
    anchor, _paid = account_anchor(user)
    try:
        base = datetime.fromisoformat(anchor)
    except (ValueError, TypeError, KeyError):
        return ACCOUNT_TTL_DAYS
    left = (base + timedelta(days=ACCOUNT_TTL_DAYS)) - datetime.utcnow()
    return max(0, left.days + (1 if left.seconds else 0))

def _resolve_secret_key():
    """Prefer an explicit SECRET_KEY. If the host does not provide one, generate a
    strong key once and persist it, so the app is never left with a guessable
    default and never blocks a deployment."""
    if not _weak_secret(app.secret_key):
        return "env"
    con = sqlite3.connect(DB_PATH)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        row = con.execute("SELECT value FROM settings WHERE key='secret_key'").fetchone()
        if row and row[0] and len(row[0]) >= 32:
            app.secret_key = row[0]
            return "stored"
        generated = os.urandom(32).hex()
        con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('secret_key',?)",
                    (generated,))
        con.commit()
        # re-read in case another worker won the race, so all workers agree
        row = con.execute("SELECT value FROM settings WHERE key='secret_key'").fetchone()
        app.secret_key = row[0] if row else generated
        return "generated"
    finally:
        con.close()


SECRET_SOURCE = _resolve_secret_key()

purge_expired()   # clean up once on boot
_preflight()      # report configuration state; enters setup mode if unusable

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(_e=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()

def q(sql, args=(), one=False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    cur.close()
    return (rows[0] if rows else None) if one else rows

def x(sql, args=()):
    db = get_db()
    cur = db.execute(sql, args)
    db.commit()
    return cur.lastrowid

# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def now():
    return datetime.utcnow().isoformat(timespec="seconds")

def current_user():
    uid = session.get("uid")
    return q("SELECT * FROM users WHERE id=?", (uid,), one=True) if uid else None

def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not session.get("uid"):
            flash("Please log in to continue.", "info")
            return redirect(url_for("login", next=request.path))
        return fn(*a, **kw)
    return wrapper

def user_is_paid(uid):
    """True once the account has been activated with a successful payment."""
    return bool(q("SELECT 1 FROM payments WHERE user_id=? AND status IN ('paid','test') LIMIT 1",
                  (uid,), one=True))

def was_deleted(email):
    """If this email belonged to an account we auto-removed, return when (else None)."""
    r = q("SELECT deleted_at FROM deleted_accounts WHERE email=?", (email,), one=True)
    return r["deleted_at"] if r else None

def paid_required(fn):
    """Gate the builder behind an activated (paid) account."""
    @wraps(fn)
    def wrapper(*a, **kw):
        if not session.get("uid"):
            flash("Please log in to continue.", "info")
            return redirect(url_for("login", next=request.path))
        if not user_is_paid(session["uid"]):
            return redirect(url_for("activate", next=request.path))
        return fn(*a, **kw)
    return wrapper

def owned_page(pid):
    p = q("SELECT * FROM pages WHERE id=?", (pid,), one=True)
    if not p or p["user_id"] != session.get("uid"):
        abort(404)
    return p

def make_slug(recipient):
    base = re.sub(r"[^a-z0-9]+", "-", recipient.lower()).strip("-") or "love"
    while True:
        slug = f"{base}-{uuid.uuid4().hex[:4]}"
        if not q("SELECT 1 FROM pages WHERE slug=?", (slug,), one=True):
            return slug

def valid_pin(p):
    return bool(re.fullmatch(r"\d{6}", p or ""))

def save_photo(file):
    if not file or not file.filename:
        return None
    ext = file.filename.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_EXT:
        flash("Photo must be a JPG, PNG or WEBP.", "error")
        return None
    file.seek(0, os.SEEK_END)
    size = file.tell()
    file.seek(0)
    if size > PHOTO_MAX_MB * 1024 * 1024:
        flash(f"That photo is a bit heavy — please keep it under {PHOTO_MAX_MB} MB.", "error")
        return None
    fname = f"{uuid.uuid4().hex}.{ext}"
    file.save(os.path.join(UPLOAD_DIR, fname))
    return fname

def collect_content(tkey, form):
    """Validate + collect template-specific fields. Returns (content, errors)."""
    t, content, errors = TEMPLATES[tkey], {}, []
    for f in t["fields"]:
        val = (form.get(f["key"]) or "").strip()
        if f.get("required") and not val:
            errors.append(f"“{f['label']}” is required.")
        if f["type"] == "date" and val:
            try:
                datetime.strptime(val, "%Y-%m-%d")
            except ValueError:
                errors.append(f"“{f['label']}” isn't a valid date.")
        if f["type"] == "datetime" and val:
            ok = False
            for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
                try:
                    datetime.strptime(val, fmt); ok = True; break
                except ValueError:
                    pass
            if not ok:
                errors.append(f"“{f['label']}” isn't a valid date & time.")
        if f["type"] == "select":
            opts = [o[0] for o in f["options"]]
            val = val if val in opts else opts[0]
        content[f["key"]] = val
    return content, errors

def render_page(p, c, demo=False, preview=False):
    return render_template(f"viewers/{p['template']}.html",
                           p=p, c=c, demo=demo, preview=preview, price=PRICE_INR)

def page_link(p):
    return request.host_url.rstrip("/") + url_for("view_page", slug=p["slug"])

def wa_share_url(p):
    msg = (f"💝 I made something special, just for you.\n\n"
           f"Open this: {page_link(p)}\n"
           f"Your secret code: {p['pin']}\n\n"
           f"— {p['sender']}")
    return "https://wa.me/?text=" + quote(msg)

def publish(pid):
    x("UPDATE pages SET status='published', published=? WHERE id=?", (now(), pid))

@app.before_request
def _account_maintenance():
    maybe_purge()
    # if this session points at an account that no longer exists (expired/deleted), sign out
    if session.get("uid") and not q("SELECT 1 FROM users WHERE id=?", (session["uid"],), one=True):
        session.clear()

@app.context_processor
def inject_globals():
    u = current_user()
    days_left, paid = None, False
    if u:
        _anchor, paid = account_anchor(u)
        days_left = account_days_left(u)
    return dict(brand=BRAND, price=PRICE_INR, mrp=MRP_INR,
                user=u, TEMPLATES=TEMPLATES, CATEGORIES=CATEGORIES,
                payments_live=PAYMENTS_LIVE, payments_mode=PAYMENTS_MODE,
                photo_max_mb=PHOTO_MAX_MB,
                account_ttl_days=ACCOUNT_TTL_DAYS,
                account_days_left=days_left, account_paid=paid,
                support_email=SUPPORT_EMAIL, legal_name=LEGAL_NAME,
                business_city=BUSINESS_CITY, business_addr=BUSINESS_ADDR,
                jurisdiction=JURISDICTION, legal_updated=LEGAL_UPDATED,
                site_url=SITE_URL, is_admin=bool(u and ADMIN_EMAIL and
                                                 u["email"].lower() == ADMIN_EMAIL.lower()))

# --------------------------------------------------------------------------
# Public pages
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# Production hardening
# --------------------------------------------------------------------------
@app.after_request
def _security_headers(resp):
    """Sensible defaults. Razorpay checkout and Google Fonts are allowed explicitly."""
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy",
                            "geolocation=(), camera=(), payment=(self)")
    if IS_PROD:
        resp.headers.setdefault("Strict-Transport-Security",
                                "max-age=31536000; includeSubDomains")
    # published pages are the product — let them be cached briefly, never the dashboard
    if request.path.startswith("/static/"):
        resp.headers.setdefault("Cache-Control", "public, max-age=604800")
    elif request.path.startswith(("/dashboard", "/activate", "/edit", "/create")):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# --- simple in-process rate limiting (per worker; fine at this scale) -------
_hits = {}

def rate_limited(bucket, limit, window_s):
    """True if this client has exceeded `limit` attempts in `window_s` seconds."""
    import time
    ip = (request.headers.get("X-Forwarded-For", request.remote_addr or "?")
          .split(",")[0].strip())
    key = f"{bucket}:{ip}"
    now_t = time.time()
    hits = [t for t in _hits.get(key, []) if now_t - t < window_s]
    hits.append(now_t)
    _hits[key] = hits
    if len(_hits) > 4000:                      # keep the dict from growing forever
        for k in [k for k, v in _hits.items() if not v or now_t - v[-1] > 3600]:
            _hits.pop(k, None)
    return len(hits) > limit


# --- ops endpoints ---------------------------------------------------------
@app.route("/healthz")
def healthz():
    """Always 200 while the process is alive so a misconfigured deploy still goes
    live and can show its setup page — the payload says whether it is usable."""
    try:
        q("SELECT 1", one=True)
    except Exception:                          # noqa: BLE001
        return {"status": "degraded", "database": "unavailable"}, 503
    if SETUP_PROBLEMS:
        return {"status": "setup_required", "brand": BRAND,
                "problems": len(SETUP_PROBLEMS)}, 200
    return {"status": "ok", "brand": BRAND, "payments":
            "live" if PAYMENTS_LIVE else "test"}, 200

@app.route("/robots.txt")
def robots():
    body = ("User-agent: *\n"
            "Allow: /\n"
            "Disallow: /dashboard\n"
            "Disallow: /activate\n"
            "Disallow: /create\n"
            "Disallow: /edit\n"
            "Disallow: /admin\n"
            "Disallow: /p/\n"                  # keep private pages out of search
            "Disallow: /success\n"
            f"Sitemap: {SITE_URL.rstrip('/')}/sitemap.xml\n")
    return app.response_class(body, mimetype="text/plain")

@app.route("/sitemap.xml")
def sitemap():
    base = SITE_URL.rstrip("/")
    urls = [base + "/", base + "/terms", base + "/privacy",
            base + "/refund", base + "/contact"]
    urls += [f"{base}/demo/{k}" for k in TEMPLATES]
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls) +
            "</urlset>\n")
    return app.response_class(body, mimetype="application/xml")


# --- legal pages (Razorpay requires these to be live before activation) ----
@app.route("/terms")
def terms():
    return render_template("legal/terms.html")

@app.route("/privacy")
def privacy():
    return render_template("legal/privacy.html")

@app.route("/refund")
def refund():
    return render_template("legal/refund.html")

@app.route("/contact")
def contact():
    return render_template("legal/contact.html")


# --- lightweight admin (sales at a glance) ---------------------------------
@app.route("/admin")
@login_required
def admin():
    u = current_user()
    if not ADMIN_EMAIL or u["email"].lower() != ADMIN_EMAIL.lower():
        abort(404)
    stats = dict(
        users=q("SELECT COUNT(*) c FROM users", one=True)["c"],
        activated=q("""SELECT COUNT(DISTINCT user_id) c FROM payments
                       WHERE status IN ('paid','test')""", one=True)["c"],
        pages=q("SELECT COUNT(*) c FROM pages", one=True)["c"],
        revenue=(q("""SELECT COALESCE(SUM(amount),0) s FROM payments
                      WHERE status='paid'""", one=True)["s"] or 0) // 100,
        test_count=q("SELECT COUNT(*) c FROM payments WHERE status='test'", one=True)["c"],
    )
    recent = q("""SELECT p.created, p.amount, p.status, p.payment_id, u.email, u.name
                  FROM payments p LEFT JOIN users u ON u.id = p.user_id
                  WHERE p.status IN ('paid','test')
                  ORDER BY p.created DESC LIMIT 40""")
    by_tpl = q("""SELECT template, COUNT(*) c FROM pages
                  GROUP BY template ORDER BY c DESC""")
    return render_template("admin.html", stats=stats, recent=recent, by_tpl=by_tpl)


@app.route("/")
def index():
    return render_template("index.html")

@app.route("/demo/<tkey>")
def demo(tkey):
    if tkey not in TEMPLATES:
        abort(404)
    p = dict(template=tkey, recipient="Priya", sender="Rahul", photo=None, slug="demo")
    return render_page(p, DEMO_PAGES[tkey]["content"], demo=True)

# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------
@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST" and rate_limited("signup", 5, 900):
        flash("Too many sign-up attempts. Please try again shortly.", "error")
        return render_template("signup.html")
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        pw = request.form.get("password") or ""
        if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Please enter your name and a valid email.", "error")
        elif len(pw) < 6:
            flash("Password must be at least 6 characters.", "error")
        elif q("SELECT 1 FROM users WHERE email=?", (email,), one=True):
            flash("That email is already registered — try logging in.", "error")
        else:
            uid = x("INSERT INTO users(name,email,pw,created) VALUES(?,?,?,?)",
                    (name, email, generate_password_hash(pw), now()))
            x("DELETE FROM deleted_accounts WHERE email=?", (email,))
            session["uid"] = uid
            flash(f"Welcome to {BRAND}, {name.split()[0]}! 💝", "ok")
            return redirect(url_for("activate", next=request.args.get("next", "")))
    return render_template("signup.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        pw = request.form.get("password") or ""
        if rate_limited("login", 8, 300):
            flash("Too many attempts. Please wait a few minutes and try again.", "error")
            return render_template("login.html")
        u = q("SELECT * FROM users WHERE email=?", (email,), one=True)
        if u and check_password_hash(u["pw"], pw):
            session["uid"] = u["id"]
            flash(f"Welcome back, {u['name'].split()[0]}!", "ok")
            return redirect(request.args.get("next") or url_for("dashboard"))
        if not u and was_deleted(email):
            flash(f"That account was automatically removed after {ACCOUNT_TTL_DAYS} days. "
                  "Just sign up again to start fresh — it only takes a moment. 💝", "info")
            return redirect(url_for("signup"))
        flash("Wrong email or password.", "error")
    return render_template("login.html")

@app.route("/login/email", methods=["POST"])
def login_email():
    """Passwordless login: email the user a one-time login link."""
    if rate_limited("maglink", 5, 900):
        flash("Too many link requests. Please wait a few minutes.", "error")
        return redirect(url_for("login"))
    email = (request.form.get("email") or "").strip().lower()
    nxt = request.form.get("next") or ""
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        flash("Please enter a valid email address.", "error")
        return redirect(url_for("login"))
    token = login_serializer.dumps(email)
    link = url_for("login_link", token=token, _external=True)
    if nxt:
        link += "?next=" + quote(nxt)
    sent = send_email(
        email, f"Your {BRAND} sign-in link",
        _email_shell(
            f"Sign in to {BRAND}",
            "You asked to sign in without a password. Use the button below to continue.",
            "Sign in", link,
            "This link works once and expires in 30 minutes. "
            "If you did not request it, no action is needed."),
        text=(f"Sign in to {BRAND}\n\n"
              "You asked to sign in without a password. Open this address to continue:\n"
              f"{link}\n\n"
              "This link works once and expires in 30 minutes. "
              "If you did not request it, no action is needed."))
    if sent:
        flash("Check your inbox — we've emailed you a login link. ✉️", "ok")
        return redirect(url_for("login"))
    # No SMTP configured yet: show the link so login still works.
    app.logger.info("Magic login link for %s -> %s", email, link)
    return render_template("login_link.html", link=link, email=email,
                           smtp_ready=EMAIL_READY, smtp_error=_last_smtp_error[0])

@app.route("/login/link/<token>")
def login_link(token):
    """Consume a magic link: log in (creating the account if new)."""
    try:
        email = login_serializer.loads(token, max_age=1800)   # 30 minutes
    except SignatureExpired:
        flash("That login link has expired — please request a new one.", "error")
        return redirect(url_for("login"))
    except BadSignature:
        flash("That login link isn't valid.", "error")
        return redirect(url_for("login"))
    email = email.strip().lower()
    u = q("SELECT * FROM users WHERE email=?", (email,), one=True)
    if u:
        uid = u["id"]
        first = u["name"].split()[0] if u["name"] else "there"
    else:                       # passwordless sign-up
        name = (email.split("@")[0] or "Friend")[:40]
        uid = x("INSERT INTO users(name,email,pw,created) VALUES(?,?,?,?)",
                (name, email, generate_password_hash(uuid.uuid4().hex), now()))
        x("DELETE FROM deleted_accounts WHERE email=?", (email,))
        first = name
    session["uid"] = uid
    flash(f"You're in, {first}! 💝", "ok")
    return redirect(request.args.get("next") or url_for("dashboard"))

@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    """Start password recovery: email the user a reset link."""
    if request.method == "POST":
        if rate_limited("forgot", 5, 900):
            flash("Too many reset requests. Please wait a few minutes.", "error")
            return redirect(url_for("forgot"))
        email = (request.form.get("email") or "").strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Please enter a valid email address.", "error")
            return redirect(url_for("forgot"))
        u = q("SELECT * FROM users WHERE email=?", (email,), one=True)
        if u:
            token = reset_serializer.dumps(email)
            link = url_for("reset_password", token=token, _external=True)
            sent = send_email(
                email, f"Reset your {BRAND} password",
                _email_shell(
                    "Reset your password",
                    f"We received a request to reset the password for your {BRAND} account. "
                    "Use the button below to choose a new one.",
                    "Choose a new password", link,
                    "This link works once and expires in 30 minutes. If you did not request "
                    "it, you can ignore this message and your password stays unchanged."),
                text=(f"Reset your {BRAND} password\n\n"
                      f"We received a request to reset the password for your {BRAND} account. "
                      "Open this address to choose a new one:\n"
                      f"{link}\n\n"
                      "This link works once and expires in 30 minutes. If you did not request "
                      "it, you can ignore this message and your password stays unchanged."))
            if sent:
                flash("Check your inbox — we've emailed you a reset link. ✉️", "ok")
                return redirect(url_for("login"))
            app.logger.info("Password reset link for %s -> %s", email, link)
            return render_template("reset_link.html", link=link, email=email,
                                   smtp_ready=EMAIL_READY, smtp_error=_last_smtp_error[0])
        if was_deleted(email):
            flash(f"That account was removed after {ACCOUNT_TTL_DAYS} days — "
                  "sign up again to start fresh. 💝", "info")
            return redirect(url_for("signup"))
        flash("We couldn't find an account with that email.", "error")
        return redirect(url_for("forgot"))
    return render_template("forgot.html")

@app.route("/reset/<token>", methods=["GET", "POST"])
def reset_password(token):
    """Finish password recovery: verify the token and set a new password."""
    try:
        email = reset_serializer.loads(token, max_age=1800)   # 30 minutes
    except SignatureExpired:
        flash("That reset link has expired — please request a new one.", "error")
        return redirect(url_for("forgot"))
    except BadSignature:
        flash("That reset link isn't valid.", "error")
        return redirect(url_for("forgot"))
    email = email.strip().lower()
    u = q("SELECT * FROM users WHERE email=?", (email,), one=True)
    if not u:
        flash("That account no longer exists — please sign up again.", "info")
        return redirect(url_for("signup"))
    if request.method == "POST":
        pw = request.form.get("password") or ""
        pw2 = request.form.get("password2") or ""
        if len(pw) < 6:
            flash("Password must be at least 6 characters.", "error")
        elif pw != pw2:
            flash("Those two passwords don't match.", "error")
        else:
            x("UPDATE users SET pw=? WHERE id=?", (generate_password_hash(pw), u["id"]))
            session["uid"] = u["id"]
            flash("Password updated — you're logged in. 💝", "ok")
            return redirect(url_for("dashboard"))
    return render_template("reset.html", token=token, email=email)

@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out. Come back soon 💌", "info")
    return redirect(url_for("index"))

# --------------------------------------------------------------------------
# Create / edit pages
# --------------------------------------------------------------------------
@app.route("/create")
@paid_required
def choose():
    return render_template("choose.html")

@app.route("/create/<tkey>", methods=["GET", "POST"])
@paid_required
def create(tkey):
    if tkey not in TEMPLATES:
        abort(404)
    t = TEMPLATES[tkey]
    if request.method == "POST":
        recipient = (request.form.get("recipient") or "").strip()
        sender = (request.form.get("sender") or "").strip()
        pin = (request.form.get("pin") or "").strip()
        content, errors = collect_content(tkey, request.form)
        if not recipient or not sender:
            errors.append("Both names are required.")
        if not valid_pin(pin):
            errors.append("PIN must be exactly 6 digits.")
        photo = None
        if t.get("needs_photo"):
            photo = save_photo(request.files.get("photo"))
            if not photo:
                errors.append("Please upload a photo for the puzzle.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("customize.html", t=t, tkey=tkey, p=None,
                                   c=request.form), 400
        pid = x("""INSERT INTO pages(user_id,template,slug,recipient,sender,pin,
                   photo,content,status,created) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (session["uid"], tkey, make_slug(recipient), recipient, sender,
                 pin, photo, json.dumps(content), "draft", now()))
        publish(pid)                     # account is paid → page goes live right away
        return redirect(url_for("success", pid=pid))
    return render_template("customize.html", t=t, tkey=tkey, p=None, c=None)

@app.route("/edit/<int:pid>", methods=["GET", "POST"])
@paid_required
def edit(pid):
    p = owned_page(pid)
    tkey, t = p["template"], TEMPLATES[p["template"]]
    if request.method == "POST":
        recipient = (request.form.get("recipient") or "").strip()
        sender = (request.form.get("sender") or "").strip()
        pin = (request.form.get("pin") or "").strip()
        content, errors = collect_content(tkey, request.form)
        if not recipient or not sender:
            errors.append("Both names are required.")
        if not valid_pin(pin):
            errors.append("PIN must be exactly 6 digits.")
        photo = p["photo"]
        if t.get("needs_photo"):
            new_photo = save_photo(request.files.get("photo"))
            if new_photo:
                photo = new_photo
            if not photo:
                errors.append("Please upload a photo for the puzzle.")
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            x("""UPDATE pages SET recipient=?,sender=?,pin=?,photo=?,content=?
                 WHERE id=?""",
              (recipient, sender, pin, photo, json.dumps(content), pid))
            if p["status"] != "published":
                publish(pid)
            flash("Saved. 💾", "ok")
            return redirect(url_for("dashboard"))
    return render_template("customize.html", t=t, tkey=tkey, p=p,
                           c=json.loads(p["content"]))

@app.route("/delete/<int:pid>", methods=["POST"])
@login_required
def delete(pid):
    owned_page(pid)
    x("DELETE FROM pages WHERE id=?", (pid,))
    flash("Page deleted.", "info")
    return redirect(url_for("dashboard"))

@app.route("/preview/<int:pid>")
@login_required
def preview(pid):
    p = owned_page(pid)
    if p["status"] == "published":
        return redirect(url_for("view_page", slug=p["slug"]))
    return render_page(dict(p), json.loads(p["content"]), preview=True)

# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------
@app.route("/dashboard")
@login_required
def dashboard():
    if not user_is_paid(session["uid"]):
        return redirect(url_for("activate"))
    pages = q("SELECT * FROM pages WHERE user_id=? ORDER BY created DESC",
              (session["uid"],))
    items = []
    for p in pages:
        items.append(dict(p, link=page_link(p), wa=wa_share_url(p)))
    return render_template("dashboard.html", pages=items)

# --------------------------------------------------------------------------
# Account activation  (one payment unlocks the builder for ACCOUNT_TTL_DAYS)
# Razorpay when keys are set, simulated test-mode otherwise.
# --------------------------------------------------------------------------
@app.route("/activate")
@login_required
def activate():
    renew = user_is_paid(session["uid"])
    order, order_error = None, None
    amount_paise = PRICE_INR * 100

    if PAYMENTS_LIVE:
        if amount_paise < 100:                      # Razorpay minimum is 100 paise
            app.logger.error("PRICE_INR=%s is below Razorpay's 1 rupee minimum", PRICE_INR)
            order_error = "Checkout is misconfigured. Please contact support."
        else:
            # reuse a recent unpaid order for this user instead of creating a new one
            # on every page view (avoids piling up abandoned orders)
            existing = q("""SELECT * FROM payments
                            WHERE user_id=? AND status='created' AND amount=?
                              AND created > ?
                            ORDER BY id DESC LIMIT 1""",
                         (session["uid"], amount_paise,
                          (datetime.utcnow() - timedelta(minutes=20)).isoformat(timespec="seconds")),
                         one=True)
            if existing:
                order = {"id": existing["order_id"], "amount": existing["amount"]}
            else:
                try:
                    order = rzp.order.create(dict(
                        amount=amount_paise, currency="INR",
                        receipt=f"acct_{session['uid']}_{uuid.uuid4().hex[:8]}",
                        notes=dict(user_id=str(session["uid"]), kind="account")))
                    x("""INSERT INTO payments(user_id,page_id,order_id,amount,status,created)
                         VALUES(?,?,?,?,?,?)""",
                      (session["uid"], None, order["id"], amount_paise, "created", now()))
                except Exception as exc:            # noqa: BLE001
                    msg = str(exc)
                    if "authentication" in msg.lower() or "401" in msg:
                        app.logger.error("Razorpay auth failed — check your API keys: %s", msg)
                        order_error = ("Payments are temporarily unavailable. "
                                       "Our team has been notified.")
                    else:
                        app.logger.error("Razorpay order creation failed: %s", msg)
                        order_error = ("We couldn't reach the payment gateway just now. "
                                       "Please try again in a moment.")

    return render_template("activate.html", order=order, rzp_key=RZP_KEY,
                           renew=renew, order_error=order_error,
                           next=request.args.get("next", ""))

@app.route("/activate/verify", methods=["POST"])
@login_required
def activate_verify():
    if not PAYMENTS_LIVE:
        abort(404)
    params = dict(
        razorpay_order_id=(request.form.get("razorpay_order_id") or "").strip(),
        razorpay_payment_id=(request.form.get("razorpay_payment_id") or "").strip(),
        razorpay_signature=(request.form.get("razorpay_signature") or "").strip())

    # missing fields -> reject outright, never mark as paid
    if not all(params.values()):
        app.logger.warning("Verify called with missing fields by user %s", session.get("uid"))
        flash("That payment could not be confirmed. Please try again.", "error")
        return redirect(url_for("activate"))

    # signature must be genuine: HMAC-SHA256(order_id|payment_id, KEY_SECRET)
    try:
        rzp.utility.verify_payment_signature(params)
    except Exception:                               # noqa: BLE001
        app.logger.warning("Signature mismatch for order %s (user %s)",
                           params["razorpay_order_id"], session.get("uid"))
        flash("Payment verification failed. If money was deducted it will be "
              "auto-refunded by Razorpay. Please try again.", "error")
        return redirect(url_for("activate"))

    # the order must be one we created for THIS user — blocks replaying someone else's
    row = q("SELECT * FROM payments WHERE order_id=? AND user_id=?",
            (params["razorpay_order_id"], session["uid"]), one=True)
    if not row:
        app.logger.warning("Verified signature for unknown order %s (user %s)",
                           params["razorpay_order_id"], session.get("uid"))
        flash("We couldn't match that payment to your account. Please contact support.", "error")
        return redirect(url_for("activate"))

    if row["status"] != "paid":                     # idempotent: a replay changes nothing
        x("UPDATE payments SET payment_id=?, status='paid' WHERE order_id=?",
          (params["razorpay_payment_id"], params["razorpay_order_id"]))
        app.logger.info("Payment captured: order=%s payment=%s user=%s",
                        params["razorpay_order_id"], params["razorpay_payment_id"],
                        session["uid"])

    flash("Account activated — your surprises are unlocked! 💝", "ok")
    return redirect(request.form.get("next") or url_for("dashboard"))

@app.route("/activate/failed", methods=["POST"])
@login_required
def activate_failed():
    """Called by the frontend when Razorpay reports payment.failed, so the
    abandoned order is recorded rather than left dangling as 'created'."""
    oid = (request.form.get("order_id") or "").strip()
    reason = (request.form.get("reason") or "")[:200]
    if oid:
        row = q("SELECT * FROM payments WHERE order_id=? AND user_id=?",
                (oid, session["uid"]), one=True)
        if row and row["status"] == "created":
            x("UPDATE payments SET status='failed' WHERE order_id=?", (oid,))
        app.logger.info("Payment failed: order=%s user=%s reason=%s",
                        oid, session["uid"], reason)
    return {"ok": True}, 200

@app.route("/activate/demo", methods=["POST"])
@login_required
def activate_demo():
    """Simulated activation — only when PAYMENTS_MODE=simulate."""
    if PAYMENTS_MODE != "simulate":
        abort(404)
    x("""INSERT INTO payments(user_id,page_id,order_id,payment_id,amount,status,created)
         VALUES(?,?,?,?,?,?,?)""",
      (session["uid"], None, f"acct_{uuid.uuid4().hex[:10]}",
       f"pay_test_{uuid.uuid4().hex[:10]}", PRICE_INR * 100, "test", now()))
    flash("Account activated (test mode). 💝", "ok")
    return redirect(request.form.get("next") or url_for("dashboard"))

@app.route("/activate/free", methods=["POST"])
@login_required
def activate_free():
    """Grant access without payment — only when PAYMENTS_MODE=free."""
    if PAYMENTS_MODE != "free":
        abort(404)
    x("""INSERT INTO payments(user_id,page_id,order_id,payment_id,amount,status,created)
         VALUES(?,?,?,?,?,?,?)""",
      (session["uid"], None, f"free_{uuid.uuid4().hex[:10]}", None, 0, "test", now()))
    flash("You're all set — go make something lovely. 💝", "ok")
    return redirect(request.form.get("next") or url_for("dashboard"))

@app.route("/razorpay/webhook", methods=["POST"])
def razorpay_webhook():
    """Server-to-server confirmation from Razorpay — publishes a page even if the
    payer closed the tab before returning. Configure the URL + secret in the
    Razorpay dashboard (Settings -> Webhooks) and set RAZORPAY_WEBHOOK_SECRET."""
    if not (rzp and RZP_WEBHOOK_SECRET):
        abort(404)
    body = request.get_data(as_text=True)
    signature = request.headers.get("X-Razorpay-Signature", "")
    try:
        rzp.utility.verify_webhook_signature(body, signature, RZP_WEBHOOK_SECRET)
    except Exception:
        abort(400)
    data = json.loads(body or "{}")
    event = data.get("event", "")
    payload = data.get("payload", {})
    entity = (payload.get("payment", {}).get("entity")
              or payload.get("order", {}).get("entity") or {})
    order_id = entity.get("order_id") or entity.get("id")
    payment_id = entity.get("id")
    if event in ("payment.captured", "order.paid") and order_id:
        row = q("SELECT * FROM payments WHERE order_id=?", (order_id,), one=True)
        if row and row["status"] != "paid":
            x("UPDATE payments SET payment_id=?, status='paid' WHERE order_id=?",
              (payment_id, order_id))
            if row["page_id"]:
                publish(row["page_id"])
    return ("", 200)

@app.route("/success/<int:pid>")
@login_required
def success(pid):
    p = owned_page(pid)
    if p["status"] != "published":
        return redirect(url_for("dashboard"))
    return render_template("success.html", p=p, t=TEMPLATES[p["template"]],
                           link=page_link(p), wa=wa_share_url(p))

# --------------------------------------------------------------------------
# The locked page itself
# --------------------------------------------------------------------------
def is_unlocked(slug):
    return slug in session.get("unlocked", [])

@app.route("/p/<slug>")
def view_page(slug):
    p = q("SELECT * FROM pages WHERE slug=?", (slug,), one=True)
    if not p:
        abort(404)
    if p["status"] != "published":
        if p["user_id"] == session.get("uid"):
            return redirect(url_for("preview", pid=p["id"]))
        abort(404)
    if is_unlocked(slug) or p["user_id"] == session.get("uid"):
        return render_page(dict(p), json.loads(p["content"]))
    return render_template("lock.html", p=p, error=session.pop(f"err_{slug}", None))

@app.route("/p/<slug>/unlock", methods=["POST"])
def unlock(slug):
    p = q("SELECT * FROM pages WHERE slug=? AND status='published'", (slug,), one=True)
    if not p:
        abort(404)
    pin = (request.form.get("pin") or "").strip()
    if not pin:  # fall back to six separate boxes
        pin = "".join((request.form.get(f"d{i}") or "").strip() for i in range(1, 7))
    if rate_limited(f"pin", 25, 600):
        flash("Too many attempts. Please wait a few minutes. 💗", "error")
        return redirect(url_for("view_page", slug=slug))
    attempts = session.get(f"att_{slug}", 0)
    if pin == p["pin"]:
        unlocked = session.get("unlocked", [])
        if slug not in unlocked:
            unlocked.append(slug)
        session["unlocked"] = unlocked
        session.pop(f"att_{slug}", None)
        return redirect(url_for("view_page", slug=slug))
    attempts += 1
    session[f"att_{slug}"] = attempts
    session[f"err_{slug}"] = ("Hmm, that's not it. Ask them for the code again 😄"
                              if attempts >= 4 else
                              "That code doesn't match. Try again ❤️")
    return redirect(url_for("view_page", slug=slug))

# --------------------------------------------------------------------------
@app.errorhandler(404)
def not_found(_e):
    return render_template("404.html"), 404

@app.errorhandler(413)
def too_large(_e):
    flash(f"That file is too large. Please keep photos under {PHOTO_MAX_MB} MB.", "error")
    return redirect(request.referrer or url_for("index")), 302

@app.errorhandler(500)
def server_error(e):
    app.logger.exception("Unhandled error: %s", e)
    return render_template("500.html"), 500

if IS_PROD:                     # surface warnings/errors in the platform log
    import logging
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    app.logger.setLevel(logging.INFO)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5050)),
            debug=bool(os.environ.get("FLASK_DEBUG")))
