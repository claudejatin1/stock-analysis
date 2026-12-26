# Deploying MarketLab

MarketLab is made for one person and one Groww account. Everyone who signs in sees the same account.

Run **one** server process. The live feed, paper account and alerts live in it, so do not add workers.

## Docker

```bash
cp .env.example .env      # fill in Groww credentials, MARKETLAB_APP_PASSWORD and MARKETLAB_ALLOWED_HOSTS
docker build -t marketlab .
docker run -d --name marketlab --restart unless-stopped \
  --env-file .env -e MARKETLAB_HOST=0.0.0.0 -p 127.0.0.1:8000:8000 -v marketlab-data:/data marketlab
```

`docker --env-file` keeps quotes as part of the value, so write values there **without** quotes.

Add your domain to `MARKETLAB_ALLOWED_HOSTS`, for example `market.example.com,localhost`.

## HTTPS

Put a proxy in front, and expose only the proxy. With Caddy:

```
market.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Caddy gets the certificate and passes WebSockets through. With nginx, also set `proxy_http_version 1.1`, the `Upgrade` and `Connection` headers, and `proxy_set_header Host $host`.

## Without Docker (systemd)

```ini
[Service]
User=marketlab
WorkingDirectory=/opt/stock-analysis
Environment=PYTHONPATH=backend
ExecStart=/opt/stock-analysis/.venv/bin/python -m marketlab.main
Restart=on-failure
[Install]
WantedBy=multi-user.target
```

Run `./start.sh` once first, to install and build. Give `.env` mode `600`.

## Database

SQLite is the default and is enough for one person. For PostgreSQL, `pip install "psycopg[binary]"` and set `MARKETLAB_DATABASE_URL`. The tables are created on first start. The backup button is for SQLite; use `pg_dump` for PostgreSQL.

## Network

The server needs `api.groww.in`, `growwapi-assets.groww.in` (instrument list) and `socket-api.groww.in` (live feed) over HTTPS. Groww may require a fixed IP address for keys that place orders; check their API page.

## Updating

`git pull`, then start it again. Download a backup from Data Manager first.
