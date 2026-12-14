SOFTMART - ORIGINAL PROJECT WITH EXISTING DATA
===============================================

This package retains the original SQLite database, media files,
private_media files, Django apps, templates, migrations, and project URLs.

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
3. Open http://127.0.0.1:8000/.

The script creates .venv if needed, installs requirements.txt, checks Django,
applies migrations, then starts the development server.

MANUAL SETUP
------------
From a terminal in this outer folder:

  py -m venv .venv
  .venv\Scripts\activate
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt
  python SoftMart\manage.py check
  python SoftMart\manage.py migrate
  python SoftMart\manage.py runserver

DATABASE NOTES
--------------
- Do not delete SoftMart\db.sqlite3, run `flush`, or delete migrations.
- Back up db.sqlite3 before applying migrations.
- The root .env is loaded by settings.py. The launcher creates it from
  .env.example if it is missing. Add newly generated email credentials locally
  if you need email delivery. Use the activated .venv interpreter
  when running Django so installed dependencies, including python-dotenv, are
  available.

ORDER RESERVATION EXPIRY
------------------------
Unpaid catalog orders expire after 30 minutes by default. For reliable
background cleanup in production, schedule this command every 5 minutes:

  python SoftMart\manage.py expire_unpaid_orders --limit 500

CONFIGURATION AND VALIDATION
----------------------------
Configure email credentials locally to enable email delivery. Configure a
valid GEMINI_API_KEY to use Gemini features.
Validation: from this outer project directory, run `python SoftMart\manage.py test`
to discover and execute the full automated suite. When deployed behind a TLS
terminating reverse proxy, set DJANGO_TRUST_X_FORWARDED_PROTO=true only if that
trusted proxy overwrites X-Forwarded-Proto before forwarding requests to Django.
