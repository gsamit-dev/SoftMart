SOFTMART - PROJECT WITH EXISTING DATA
====================================

This package includes the original SQLite database, media files, private_media
files, Django apps, templates, migrations, and project URLs.

PRIVATE DATA AND CREDENTIALS
----------------------------
The local .env is ignored by Git and contains no credentials in this package.
The .env.example file is a safe development template. A Gmail App Password
that was previously included in an archive should be revoked and replaced.
Keep the database and private_media files private; they may contain customer
and order data.

WINDOWS QUICK START
-------------------
1. Extract this folder to a new location.
2. Double-click runserver.bat.
3. The script creates .venv and a local .env from .env.example if needed,
   installs requirements, checks Django, applies migrations, and starts server.
4. Open http://127.0.0.1:8000/.

MANUAL SETUP
------------
From a terminal in this outer folder:

  py -m venv .venv
  .venv\Scripts\activate
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
  python SoftMart\manage.py check
  python SoftMart\manage.py test
  python SoftMart\manage.py migrate
  python SoftMart\manage.py runserver

DATABASE NOTES
--------------
- Do not delete SoftMart\db.sqlite3, run `flush`, or delete migrations.
- Back up db.sqlite3 before applying migrations.
- settings.py loads .env from this outer folder. The launcher creates it from
  .env.example when missing. Add newly generated email credentials locally if
  you need email delivery.
- Use the activated .venv interpreter so installed requirements are available.

ORDER RESERVATION EXPIRY
------------------------
Unpaid catalog orders expire after 30 minutes by default. Checkout, cart,
product, payment, and order-history requests also run the cleanup opportunistically.
For reliable background cleanup in production, schedule this command every
5 minutes (Windows Task Scheduler or cron):

  python SoftMart\manage.py expire_unpaid_orders --limit 500

CONFIGURATION
-------------
Email credentials and GEMINI_API_KEY are blank in the safe template. Configure
them locally if you use email delivery or Gemini features.
For production, set DJANGO_DEBUG=False, a unique DJANGO_SECRET_KEY of at least
50 characters, and DJANGO_ALLOWED_HOSTS.
Passwords must be at least 12 characters and pass Django's common-password and user-similarity checks. HTTPS redirects, secure cookies, and
HSTS are enabled automatically when DEBUG is False.
When deployed behind a reverse proxy, set DJANGO_TRUST_X_FORWARDED_PROTO=true and configure the proxy to overwrite X-Forwarded-Proto. The header is not trusted by default.
Production also requires a shared cache backend. Configure SOFTMART_CACHE_BACKEND
and SOFTMART_CACHE_LOCATION for Redis or another shared backend. Local memory and
file-based caches are rejected in production so rate limits work across workers.
