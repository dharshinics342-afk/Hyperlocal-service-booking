# Production deployment

This project keeps Flask, SQLite, and Flask-SocketIO's existing `threading`
mode. Local development remains unchanged. Production uses Gunicorn's threaded
worker with `simple-websocket` for WebSocket transport.

## Local development

Install the regular requirements and run the app on a development machine:

```powershell
python -m pip install -r requirements.txt
$env:APP_ENV = "development"
python app.py
```

Development defaults to debug mode and an ephemeral local secret. This secret
changes after an app restart, which can sign local users out. To run locally
without the debugger, set `$env:FLASK_DEBUG = "false"` before starting.

## Production environment

Use a persistent secret from your deployment platform's secret manager. Do not
put the secret in source control, this guide, or a checked-in environment file.
Set these variables in the hosting environment:

```text
APP_ENV=production
SECRET_KEY=<set securely through the host's secret manager>
COOKIE_SECURE=true
```

Production refuses to start without `SECRET_KEY`, disables debug mode, and
forces the session cookie's Secure flag on. Terminate HTTPS at the host or a
trusted reverse proxy, and forward WebSocket upgrade requests to the app.

Install dependencies on a supported Linux production host:

```sh
python -m pip install -r requirements.txt -r requirements-production.txt
```

Start one Gunicorn worker process with threaded requests:

```sh
gunicorn --worker-class gthread --workers 1 --threads 100 --bind 127.0.0.1:8000 app:app
```

Configure the HTTPS reverse proxy to pass normal HTTP requests and `/socket.io`
requests to `127.0.0.1:8000`, including the HTTP/1.1 `Upgrade` and `Connection`
headers and with proxy buffering disabled for Socket.IO. Keep the server bound
to a private interface behind that proxy.

The one-worker command is intentional: Flask-SocketIO's Gunicorn deployment
requires one worker per process. Scaling to multiple processes or hosts needs
sticky sessions and a shared Socket.IO message queue such as Redis, plus a
corresponding app configuration change; that is not configured in this project.

## SQLite data

Keep `instance/hyperlocal_service_booking.sqlite3` on persistent storage and
include it in the host's backup plan. Do not place the database on an ephemeral
filesystem. Back up the existing database before deploying code that runs its
startup schema initialization. The startup migration is designed to preserve
existing records, but deployment backups remain necessary for recovery.

## Deployment checks

- Confirm the host reports `APP_ENV=production`, a non-empty secret, and HTTPS.
- Check that an HTTPS session cookie includes `Secure`, `HttpOnly`, and
  `SameSite=Lax`.
- Test a real Socket.IO connection and message exchange through the reverse
  proxy, including WebSocket upgrade handling.
- Verify the host can write to the persistent `instance` directory and has
  enough disk space for SQLite and backups.
