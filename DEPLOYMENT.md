# Deploying Hyperlocal Service Booking on Render and Neon

This guide uses a Render Free web service and a Neon Free PostgreSQL database.
SQLite remains the default for local development. Production requires
PostgreSQL; the application refuses to start if `APP_ENV=production` and
`DATABASE_URL` does not select PostgreSQL. No database is created or migrated
by these instructions until you explicitly run the Alembic command below.

Render Free is intended for hobby and demo use, not production-critical
services. Free services can sleep and their local filesystem is temporary.
Keep persistent application data in Neon, not in a file on Render.

## 1. Run locally with SQLite

From the project folder, install the regular dependencies and start the app:

```powershell
python -m pip install -r requirements.txt
$env:APP_ENV = "development"
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
python app.py
```

When `DATABASE_URL` is unset, development uses the existing SQLite database in
`instance/`. Do not point local commands at a production database unless you
intend to access that database.

## 2. Create a Neon PostgreSQL database

1. Create a Neon account and a new Free project in the Neon dashboard. Choose
   a region near your Render service to reduce network delay.
2. Open the project's **Connect** dialog and select the application's
   connection string. Prefer the pooled connection option (its hostname
   includes `-pooler`) for the threaded web app.
3. To select the driver, use `postgresql+pg8000://` at the start of the URL
   for the pure-Python pg8000 driver, or `postgresql+psycopg://` for psycopg.
   A standard `postgresql://` URL continues to select psycopg. The pg8000
   connection helper enforces certificate and hostname-verified TLS, maps
   Neon-style `sslmode` to that TLS context, and ignores the libpq-only
   `channel_binding` option that pg8000 does not accept.
4. Keep the connection string private. Do not paste it into source files,
   `DEPLOYMENT.md`, a checked-in `.env` file, screenshots, or Git commits.

Neon Free currently documents 1 GB storage per project, 100 compute hours per
project each month, and 5 GB monthly transfer per project. An idle compute can
scale to zero after five minutes and needs to wake on the next connection.
Plan for quotas and limits to change; check Neon's plan page before setup.

## 3. Create the Render web service

1. In Render, choose **New + → Web Service**, then connect the GitHub
   repository containing this project.
2. Select the `main` branch and the Python runtime.
3. Set the build command to:

   ```sh
   pip install -r requirements.txt -r requirements-production.txt
   ```

4. Set the start command to:

   ```sh
   gunicorn --worker-class gthread --workers 1 --threads 100 --bind 0.0.0.0:$PORT app:app
   ```

   Render provides `PORT` for the web service. Binding to `0.0.0.0` makes the
   service reachable by Render's router. Keep exactly one Gunicorn worker:
   Flask-SocketIO's Gunicorn deployment does not support multiple workers
   without additional shared coordination. The application uses Socket.IO's
   `threading` mode, and `simple-websocket` is installed for WebSocket support.

5. Create the service, then set its environment variables in **Environment**
   in the Render dashboard. Do not put secret values in the build or start
   command.

## 4. Set Render environment variables securely

Set these values in the Render dashboard's environment settings. To run the
app with pg8000, set `DATABASE_URL` to the Neon URL with the
`postgresql+pg8000://` driver prefix. For psycopg, use
`postgresql+psycopg://` (or the existing default `postgresql://` form).

| Variable | Value |
| --- | --- |
| `APP_ENV` | `production` |
| `DATABASE_URL` | The private Neon PostgreSQL connection string from step 2 |
| `SECRET_KEY` | A newly generated, long random value |

Generate a secret locally and paste the output directly into Render's secret
environment field:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Do not commit or send the generated value. Do not share the Neon URL. Render
sets `PORT` automatically; do not set a fixed port. Production forces debug
mode off and secure session cookies on. Serve the site over Render HTTPS.

The app rejects production startup if `SECRET_KEY` is missing or the database
backend is not PostgreSQL. It does not fall back to SQLite in production.

## 5. Initialize the PostgreSQL schema explicitly

The app does not run Alembic migrations automatically at startup. Run
migrations explicitly against the intended Neon database. The migration
history defines the schema; inspect the current `alembic upgrade head` before
running it. Run this against a new, empty Neon database. If you need to bring
existing SQLite records, stop here and follow the separate reviewed
SQLite-to-PostgreSQL migration procedure; do not initialize over data you need
to preserve.

Install the project dependencies locally, then run this PowerShell command.
It prompts for the database URL without echoing it or putting it in command
history. To use pg8000, enter the direct Neon URL with the
`postgresql+pg8000://` driver prefix; for psycopg, use the standard Neon URL or
its `postgresql+psycopg://` form. Use a direct (non-pooled) endpoint for schema
migrations.

```powershell
python -c "import getpass,os; os.environ['DATABASE_URL']=getpass.getpass('Neon DATABASE_URL: '); from alembic.config import Config; from alembic import command; command.upgrade(Config('alembic.ini'),'head')"
```

To see the applied revision later, use the same hidden-prompt pattern with
`command.current(Config('alembic.ini'))`. Never run a migration command against
production unless the target URL has been checked carefully.

## 6. Verify PostgreSQL connectivity

After setting Render variables and deploying, inspect the Render service logs
for successful startup. The app's production startup requires PostgreSQL. To
check a database directly from a trusted local terminal, use a hidden prompt
and a read-only query:

```powershell
python -c "import getpass,os; os.environ['DATABASE_URL']=getpass.getpass('Neon DATABASE_URL: '); from sqlalchemy import create_engine,text; from database_urls import prepare_database_url; url,options=prepare_database_url(os.environ['DATABASE_URL']); engine=create_engine(url,**options); connection=engine.connect(); print(connection.execute(text('SELECT current_database(), current_user')).one()); connection.close(); engine.dispose()"
```

The command prints the database and role names only. Keep the URL private and
do not use this check with a production URL unless you intend to connect to
that database.

## 7. Verify real-time chat

After the schema is initialized and the web service is live:

1. Create or use a test customer and a test worker, then create a booking
   assigned to that worker.
2. Open the same booking in two separate browser sessions, one signed in as
   the customer and one as the assigned worker.
3. Send a short message from each session. Confirm it appears in the other
   session promptly and remains in the conversation after a page refresh.
4. Confirm an unrelated account cannot open that booking's chat.

Use test accounts and bookings for this check. Render's one-worker threaded
setup supports this project's current Socket.IO configuration; this guide
does not configure multiple web instances or a Socket.IO message queue.

## Free-tier behavior and data safety

- **Render sleep and cold starts:** Free web services sleep after 15 minutes
  without inbound HTTP or WebSocket traffic. A sleeping service can take about
  a minute to wake on a request. This can interrupt real-time availability
  expectations and makes Free unsuitable for production-critical use.
- **Render storage:** The Free service filesystem is ephemeral and can be
  cleared on restart, redeploy, or spin-down. Free web services do not include
  persistent disks. Do not store the SQLite database or user uploads there.
- **Render usage:** Free service hours, build minutes, and outbound bandwidth
  are quota-limited. Check the current Render dashboard and plan documentation
  for your workspace's limits and suspension behavior.
- **Neon compute and storage:** Free compute scales to zero while idle and
  wakes when used. Storage, compute-hours, and transfer are limited by the
  current plan. A sleeping database can add delay to the first request.
- **Backups and recovery:** Neon Free currently lists limited restore history
  (up to six hours, subject to its plan limits) and one manual snapshot. These
  limits are not a substitute for an independent backup. Make and securely
  store regular PostgreSQL dumps outside this repository, and test restoring
  them. Never include database dumps or connection strings in Git.

Provider limits change. Check the official current documentation before
creating services:

- [Render Free services and limitations](https://render.com/docs/free)
- [Render web services](https://render.com/docs/web-services)
- [Render environment variables](https://render.com/docs/environment-variables)
- [Neon plans and quotas](https://neon.com/docs/introduction/plans)
- [Neon connection pooling](https://neon.com/docs/connect/connection-pooling)
- [Flask-SocketIO deployment](https://flask-socketio.readthedocs.io/en/latest/deployment.html)
