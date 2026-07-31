# 💝 Ustegify

**Personalized romantic surprise pages, locked with a secret 6-digit code.**

A complete, ready-to-earn Flask business: couples sign up, pick a template, personalize it with their names / message / photo, pay once (UPI, cards, netbanking via Razorpay), and get a private link + PIN to share with their partner. Only the person with the code can unlock the page.

## The 23 templates

| Template | Experience |
|---|---|
| 🎂 Happy Birthday | Balloons rise, they tap the candles to blow them out, confetti falls, the message appears |
| 🎈 Birthday Bash | Bright party theme: pop balloons, blow out the cake (hold-to-blow **or** blow into the mic), then unwrap a gift box to reveal your message, age badge and wish |
| 💞 Happy Anniversary | Live counter of days/hours/minutes/seconds together + milestone chips |
| 💌 Surprise Message | A wax-sealed envelope they tap open — hearts burst out, message types itself |
| ✨ Animated Name | Their name lights up letter by letter, then your love lines fade in |
| 🖋️ Digital Love Letter | Break the wax seal, the letter writes itself on aged paper |
| 🧩 Photo Jigsaw | Upload your own photo (up to 2 MB, with live preview) and they solve a 3×3 / 4×4 puzzle — with a live move counter and timer — to unlock the hidden message |
| 🎟️ Scratch Card | Scratch off golden foil with a finger to reveal the confession |
| ⏳ Midnight Countdown | Live countdown to the big moment — fireworks + message at zero (great sent the night before) |
| 🌟 Reasons I Love You | A deck of golden cards they flip one by one, each hiding a reason |
| 📮 Open When… Letters | A shelf of sealed mini-letters: open when you're sad, when you miss me… |
| 🎡 Wheel of Love | A carnival wheel of real promises and date ideas — spin and fate decides |
| 🧠 Couples Quiz | "How well do you know me?" with a score ring, tier titles and your message |
| 💍 The Big Question | One question, two buttons — and the "No" button literally runs away |
| 🌌 Written in the Stars | They connect glowing stars to draw your heart constellation in the night sky |
| 🫶 Happy Friendship Day | A bright friendship-day card — they high-five you back to set off the confetti, then your message |
| 📜 Best-Friend Certificate | An official certificate of best-friendship — they tap the gold wax seal to make it official and reveal your citation |
| 🔭 The Sky That Night | The real night sky from your chosen date — drag to rotate the star wheel, tap to trace six real constellations (Orion, Ursa Major, Cassiopeia, Cygnus, Scorpius, Leo), with the moon phase calculated for that exact date |
| 🪐 You Are My Universe | A living solar system with them as the sun — planets orbit at Kepler-style speeds and each one holds a reason you love them |
| 🌠 Make a Wish | A meteor shower they tap to catch — every shooting star carries one of your wishes, collected into a wish jar |
| 🧬 Sequenced | Their name written in real codons — unzip the double helix, transcribe DNA to mRNA (U replaces T), then watch the ribosome translate it one amino acid at a time using the standard genetic code |
| 🧫 The Genetics of Us | Three real Punnett squares from genotypes you both pick — flip each cell to reveal the offspring genotype, phenotype and true probability ratios |
| 🧠 Love, Biochemically | A firing synapse: release dopamine, oxytocin, serotonin and norepinephrine across the cleft, each with its real formula, pathway and the moment that triggers it |

Templates are grouped into seven categories on the landing page — **Celebrations, Messages & letters, Friendship, Astronomy, Biology, Games & puzzles, Special moments** — with filter chips and NEW badges.

**Shared polish across every template:** a celebration chime (Web Audio, mute toggle that remembers the choice), gentle haptic feedback, a subtle ambient background of floating hearts/sparkles, and a soft tap-ripple. All of it respects the visitor's "reduced motion" setting. The whole site and every viewer is mobile-friendly (safe-area spacing, no-zoom inputs, responsive grids).

Photo size cap is configurable via the `PHOTO_MAX_MB` env var (default **2**).

Every template has a **free public demo** on the landing page (pre-filled with sample data) — that's your sales funnel. Creating a personal page requires signup, and publishing requires payment.

## Quick start (local)

```bash
pip install -r requirements.txt
python app.py
# → http://localhost:5050
```

No Razorpay keys needed for local testing — checkout runs in **test mode** with a "Simulate payment" button so you can walk the whole funnel end-to-end: **signup → activate (pay once) → personalize → publish → success page → locked link → PIN unlock**. Payment happens **once, at account activation** — after that the user creates and publishes as many pages as they like, free, for the whole access window.

## Going live with real payments (Razorpay)

A **test Key ID** is already wired into `.env` (`rzp_test_TI2YWBEINLMCIo`). To take real UPI/card/etc. payments you still need the matching **Key Secret**, which Razorpay shows only once when the key is created:

1. Sign in at dashboard.razorpay.com → **Settings → API Keys**.
2. Find the key `rzp_test_TI2YWBEINLMCIo` (or **Regenerate** it if you no longer have the secret — regenerating gives you a new secret and invalidates the old one).
3. Put the secret in `.env` (local) and in your Railway variables (production):

```
RAZORPAY_KEY_ID=rzp_test_TI2YWBEINLMCIo
RAZORPAY_KEY_SECRET=<your key secret>
```

The moment **both** are set, the "Simulate payment" button is replaced by real **Razorpay Checkout**, which shows every method enabled on your account — **UPI (GPay/PhonePe/Paytm), credit & debit cards, netbanking and wallets** — and every payment's signature is verified server-side before the account is activated. Test cards/UPI work with `rzp_test_` keys (test UPI id: `success@razorpay`); swap to `rzp_live_` keys after KYC to charge real money.

> The Key **ID** is safe to expose (it appears in the browser during checkout). The Key **Secret** must never be committed — keep it in `.env` (git-ignored) or Railway variables only.

### Testing payments (test mode)

With `rzp_test_` keys the simulate button disappears and real Razorpay Checkout opens, but no money
moves. Start the app, sign up, and you land on `/activate`. Click the pay button and use any of:

| Method | Test credential |
|---|---|
| UPI | `success@razorpay` (succeeds) · `failure@razorpay` (fails) |
| Card | `4111 1111 1111 1111`, any future expiry, any CVV, OTP `1234` |
| Netbanking | pick any bank, then choose Success or Failure on their test page |

Then confirm: the dashboard shows your account active, and `/admin` lists the transaction.
Cancelling the popup shows "Payment cancelled — nothing has been charged" and leaves the account
inactive, which is also worth testing.

**Webhook (recommended).** So a page still publishes if the buyer closes the tab right after paying, add a webhook in Razorpay (**Settings → Webhooks**) pointing at `https://<your-domain>/razorpay/webhook`, subscribe to `payment.captured`, set a secret, and add it as `RAZORPAY_WEBHOOK_SECRET`.

## Email login (passwordless)

Users can log in two ways: the classic **email + password**, or a **magic link** — they enter just their email and get a one-time login link (this also signs up brand-new users). Links are signed and expire after 30 minutes.

- With SMTP configured, the link is **emailed**.
- Without SMTP, the link is **shown on screen** (and logged), so login works immediately in testing and on a fresh Railway deploy.

There are two ways to send, and the app auto-picks the first one that's configured:

**1. Brevo HTTPS API — recommended.** SMTP ports (587/465) are blocked by many ISPs and hosts, which shows up as a `timed out` error. The Brevo API sends over HTTPS (port 443) instead, so it just works. In Brevo go to **SMTP & API -> API Keys -> Generate a new API key** (it starts with `xkeysib-`, and is *different* from the SMTP key), then set:

```
BREVO_API_KEY=xkeysib-...your api key...
SMTP_FROM=info@yourdomain.com   # a sender you've verified in Brevo
```

That's all it needs — no host/port/login. `SMTP_FROM` is used as the sender.

**2. Plain SMTP** (any provider — Brevo, Gmail app password, Hostinger, Zoho, Mailgun…). Set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`. The app uses implicit SSL on port **465** and STARTTLS on **587**, so either works. Examples — Brevo: `smtp-relay.brevo.com` / 587; Hostinger: `smtp.hostinger.com` / 465 (full email as user, mailbox password); Gmail: `smtp.gmail.com` / 587 with an app password.

Run `python test_email.py you@inbox.com` to test whichever method you configured — it prints the exact result or error.

## Email deliverability (staying out of spam)

The app already sends correctly-formed mail: a display-name From, `Reply-To`, `Date`, a unique
`Message-ID` on your domain, `Auto-Submitted`, `List-Unsubscribe`, and a genuine plain-text part
alongside the HTML. That fixes the message-level causes of spam filing.

The remaining causes are DNS, and they matter more than anything in the code. For
`contact.astro-gyan.com`, add these in your DNS host:

1. **SPF** — one TXT record on the sending domain authorising your relay, e.g.
   `v=spf1 include:_spf.hostinger.com ~all` (use `include:spf.brevo.com` if you send via Brevo).
   Never publish two SPF records; merge them into one.
2. **DKIM** — enable it in your mail provider and paste the CNAME/TXT keys it gives you. This is
   the single biggest win: unsigned mail from a new domain is treated with suspicion.
3. **DMARC** — a TXT record at `_dmarc.contact.astro-gyan.com`, starting gently:
   `v=DMARC1; p=none; rua=mailto:info@contact.astro-gyan.com`

Then send yourself a test and check the result at mail-tester.com — it scores the message and
names anything still missing. Also expect a short warm-up period: brand-new domains have no
sending reputation, so early mail is filtered more aggressively until real people open it.

## Pricing visibility

Payment is a one-time account activation. Once an account is activated, **every mention of price
and payment disappears** across the whole site — the footer strip, the hero and closing calls to
action, the pricing section, the "how do I pay" FAQ, and the banner on demo pages. The builder's
submit button reads "Create the page" rather than anything about paying. Visitors who have not
activated still see the full pricing pitch. This is driven by the `account_paid` flag available in
every template.

## Password recovery & deleted accounts

- **Forgot password.** The login page has a **Forgot your password?** link → user enters their email → gets a one-time reset link (emailed if SMTP is set, otherwise shown on screen) → sets a new password and is logged straight in. Links are signed and expire after 30 minutes.
- **Deleted-account recognition.** When the 7-day cleanup removes an account, it keeps a tiny tombstone (just the email + date — no personal data or pages). So if someone later tries to log in or reset a password for an account that was auto-deleted, they get a clear message — *"That account was automatically removed after 7 days — just sign up again to start fresh"* — instead of a confusing "wrong password." Signing up again with that email clears the tombstone.

## Config (environment variables)

Copy `.env.example` to `.env` for local dev (it's git-ignored). On Railway, set these under the service's **Variables** tab.

| Variable | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | dev value | Flask session signing — **must** change in production |
| `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` | empty | Enables live payments when **both** are set |
| `RAZORPAY_WEBHOOK_SECRET` | empty | Enables the `/razorpay/webhook` endpoint |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASS` / `SMTP_FROM` | empty | Emails magic login links (else shown on screen) |
| `PRICE_INR` | `99` | Price per page |
| `MRP_INR` | `299` | Struck-through "regular" price |
| `DATABASE_PATH` | `./ustegify.db` | SQLite location (point at a mounted volume in prod) |
| `PHOTO_MAX_MB` | `2` | Max size of an uploaded jigsaw photo |
| `ACCOUNT_TTL_DAYS` | `7` | Days an account lives before it auto-deletes |
| `PORT` | `5050` | Port (Railway/Render set this automatically) |

### Account validity (auto-cleanup)

Accounts live for **7 days** (default), then auto-delete along with everything they own — pages, uploaded photos and payment records — and any published links stop working. Payment is a **one-time account activation** (not per page): a user pays once to unlock the builder, then creates and publishes unlimited pages for free during the window. The 7-day clock is anchored on that activation payment; activating again from the dashboard ('Extend') resets it to another 7 days. Accounts that sign up but never activate are cleared 7 days after signup. Cleanup runs opportunistically (at most once an hour on request traffic, plus once on boot), so no cron/scheduler is required. The signup page, success page and dashboard all show users how long they have left. Change the window with `ACCOUNT_TTL_DAYS` (set it very high to effectively keep accounts forever).

## Payment modes

Set `PAYMENTS_MODE` to control checkout when Razorpay keys are absent:

| Mode | Behaviour |
|---|---|
| `pending` *(default)* | Shows "Payment integration is pending" — nobody can activate. Demos stay public. |
| `simulate` | Test button that activates without charging. |
| `free` | Grants access free — useful for a soft launch or beta. |
| *(automatic)* | Setting `RAZORPAY_KEY_ID` + `RAZORPAY_KEY_SECRET` switches to real checkout and overrides this. |

## Railway variables (all optional — the app boots without any of them)

`.env` is git-ignored and **never deploys** — Railway reads only its own Variables tab.

**`SECRET_KEY` is recommended but no longer required.** If the host does not supply one, the app
generates a strong key on first boot and stores it in the database, so it is never left with a
guessable default. The catch: if the database is reset (any redeploy without a mounted volume) the
key changes and everyone is signed out. Setting it explicitly makes it stable:

```
SECRET_KEY=<python -c "import secrets;print(secrets.token_hex(32))">
```

The rest, when you are ready for them:

```
RAZORPAY_KEY_ID=rzp_test_...        # or rzp_live_ after KYC
RAZORPAY_KEY_SECRET=...
RAZORPAY_WEBHOOK_SECRET=...         # a password you invent, matching the dashboard webhook
SMTP_HOST=smtp.hostinger.com
SMTP_PORT=465
SMTP_USER=hello@ustegify.com
SMTP_PASS=...
SMTP_FROM=hello@ustegify.com
ADMIN_EMAIL=hello@ustegify.com
SITE_URL=https://ustegify.com
DATABASE_PATH=/data/ustegify.db     # requires a mounted Volume
```

### If something is misconfigured

The app no longer dies on a bad configuration — that only produced an opaque "healthcheck failed"
with the explanation buried in logs. Instead it boots into **setup mode**: the healthcheck passes so
the deploy goes live, and every page shows a configuration screen naming exactly what is missing.
Sign-ups and payments are blocked while that screen is showing, and the session key is randomised so
nothing is left insecure. Fix the variable, redeploy, and the site comes up normally.

`/healthz` reports which state it is in: `{"status":"ok"}` when healthy,
`{"status":"setup_required"}` when it needs configuration, and a 503 if the database is unreachable.

## Go-live checklist

Work top to bottom. Items 1–4 are required before Razorpay will let you accept real money.

1. **Legal pages are live** — `/terms`, `/privacy`, `/refund`, `/contact` ship with the app and are
   linked in the footer of every page. Razorpay checks these exist during merchant activation.
   Edit the wording in `templates/legal/` and set `LEGAL_NAME`, `SUPPORT_EMAIL`, `BUSINESS_CITY`,
   `BUSINESS_ADDRESS`, `JURISDICTION` and `LEGAL_UPDATED` to your real details.
2. **`SECRET_KEY`** — generate a real one; the app now refuses to boot in production with a
   placeholder, a short key, or the default. `python -c "import secrets;print(secrets.token_hex(32))"`
3. **Razorpay live keys** — `RAZORPAY_KEY_ID` + `RAZORPAY_KEY_SECRET` after KYC, plus
   `RAZORPAY_WEBHOOK_SECRET` with a webhook pointed at `https://yourdomain/razorpay/webhook`.
4. **Email authentication** — SPF, DKIM and DMARC on your sending domain, or reset links land in spam.
5. **Persistent volume** — mount one and set `DATABASE_PATH=/data/ustegify.db`, or every deploy wipes
   your customers.
6. **`ADMIN_EMAIL`** — set it to your own email to unlock `/admin`. Leave it blank and the page 404s
   for everyone, including you.
7. **`SITE_URL`** — used for `robots.txt` and `sitemap.xml`.

## What's already hardened

- **Security headers** on every response: `X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy`, `Permissions-Policy`, and HSTS in production.
- **Session cookies** are HTTP-only, `SameSite=Lax`, and Secure (https-only) in production.
- **Rate limiting** on sign-in, sign-up, magic links, password resets and PIN attempts, so the
  brute-force paths are all covered.
- **No caching** of dashboard, builder or activation pages; long caching for static assets.
- **Error handling** — friendly 404 and 500 pages, oversized uploads caught and explained, and
  unhandled errors logged rather than shown to the customer.
- **`/healthz`** returns 200 with a live database check — point your host's health check at it.
- **SEO & sharing** — `robots.txt` (private pages excluded from search), `sitemap.xml`, canonical
  URLs, and Open Graph tags so links shared on WhatsApp show a proper preview card.
- **`/admin`** — revenue, activations, sign-up conversion, recent transactions and most popular
  templates, gated to a single email address.

## Deploy on Railway

1. Push this folder to a GitHub repo (the included `.gitignore` keeps `.env`, the SQLite DB and uploads out of git).
2. On railway.app → **New Project → Deploy from GitHub repo** → pick the repo. Railway auto-detects Python (Nixpacks) and uses `railway.json` / `Procfile` to start `gunicorn app:app`.
3. **Variables tab:** add `SECRET_KEY`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and any SMTP vars. (Railway sets `PORT` for you.)
4. **Add a Volume** (service → **Volumes** → mount at `/data`) and set `DATABASE_PATH=/data/ustegify.db` so the database survives redeploys. Uploaded photos live in `static/uploads`; for long-term durability either mount that path to the volume too or move photo storage to Cloudinary/S3 later.
5. Generate a public domain (**Settings → Networking → Generate Domain**), then point your Razorpay webhook at `https://<that-domain>/razorpay/webhook`.

`SECRET_KEY` handy generator: `python -c "import secrets;print(secrets.token_hex(32))"`.

## Deploy on Render

Same idea: Build `pip install -r requirements.txt`, Start `gunicorn app:app`, add the env vars, and attach a Persistent Disk at `/data` with `DATABASE_PATH=/data/ustegify.db`.

## Project structure

```
app.py                    # all backend logic: auth, catalog, payments, lock
templates/
  base.html, index.html   # site chrome + landing page with demos
  signup/login/dashboard/choose/customize/pay/success/404
  lock.html               # the 6-digit PIN screen partners see
  viewers/                # the 7 gift experiences (self-contained pages)
    _chrome.html          # shared demo-CTA / preview banner / confetti
static/css/main.css       # site design system
static/uploads/           # user photos (jigsaw)
```

## Making it yours

- **Price:** change `PRICE_INR` / `MRP_INR` env vars — the whole site updates.
- **Brand:** rename `BRAND` in `app.py` and adjust colors in `static/css/main.css` (`:root` tokens at the top).
- **Add a template:** add one entry to the `TEMPLATES` dict in `app.py` (name, emoji, tagline, thumb gradient, fields) + one demo entry in `DEMO_PAGES` + one file in `templates/viewers/<key>.html`. The chooser, form, payment and lock flow pick it up automatically.
- **Testimonials on the landing page are placeholders** — replace them with real customer quotes as they come in.

## Business ideas baked in

- Templates are organised into seven categories (Celebrations, Messages & letters, Friendship, Astronomy, Biology, Games & puzzles, Special moments) with filter chips on the landing page, and every celebration moment plays a soft chime (Web Audio — no files, mutable by the viewer).
- Every published page carries a tiny "made with 💝 Ustegify" credit → viral loop.
- WhatsApp share button pre-fills the link + PIN message → frictionless for the Indian market.
- "Launch offer" pricing (₹299 → ₹99) creates urgency; raise the price as demand grows.
- Natural upsells later: premium templates at ₹199, custom music, photo galleries, custom domains (`priya.lovelock.in`).

## Notes for v2

- Add CSRF protection (Flask-WTF) before heavy public traffic.
- Move uploads to object storage (Cloudinary free tier is enough to start).
- Add a Razorpay webhook (`payment.captured`) as a backup to browser-side verification.
- Email receipts via a transactional email service.
