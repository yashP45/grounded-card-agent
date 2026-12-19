# Deployment

**Live:** https://card-agent.siteagentify.com. It opens on a login page: user `panel`, password in `~/grounded-card-agent/.panel-login` on the VM.

## Shape
```
browser ──HTTPS :443──> nginx (host, shared with other sites)
                        /card-agent/api/*  ──> 127.0.0.1:8030  api  (FastAPI + agent, Docker)
                        /card-agent*       ──> 127.0.0.1:3150  web  (Next.js, Docker)
```
- **Host.** VM `brbik-vm`, Ubuntu 24.04 on ARM64. Both images are built on the VM.
- **Containers.** They listen on 127.0.0.1 only, so nginx is the single public entry point. Oracle Cloud's firewall leaves only ports 80, 443 and 22 open anyway.
- **nginx.** The site has its own server block for `card-agent.siteagentify.com` (`deploy/nginx-card-agent-site.conf`). `/` redirects to `/card-agent`. The block includes one snippet (`deploy/nginx-card-agent.conf`, installed as `/etc/nginx/snippets/card-agent.conf`). No other site is touched. There is no by-IP route, so the password is never sent over plain HTTP.
- **Login.** nginx checks every request with `auth_request` against the API's `/auth/check`, which validates a signed, HttpOnly, Secure session cookie that lasts 12 hours (`src/api/auth.py`). Only the login page, its static assets and `POST /login` are public. `PANEL_PASSWORD` and `SESSION_SECRET` are in `~/grounded-card-agent/.env.panel` on the VM (`chmod 600`, gitignored). To change the password, edit that file and run `docker compose up -d api`. Locally there is no nginx, so nothing is enforced.
- **TLS.** A Let's Encrypt certificate is issued by certbot's webroot method (`/var/www/letsencrypt`), the same way as the VM's other sites. certbot's timer renews it, and the VM's `reload-nginx` deploy hook picks up the new certificate. The site file redirects HTTP to HTTPS.
- **DNS.** An A record `card-agent` → 140.245.235.251 in Vercel DNS, where siteagentify.com is hosted.
- **Same origin.** The UI calls the API under the same path, so the browser reuses the login and no CORS is involved.
- **Streaming.** `proxy_buffering off` lets the SSE progress events through as they happen.
- **Secrets.** `.env` lives only on the VM (`chmod 600`). `.dockerignore` keeps it out of the images.
- **Volumes.** The embedding model and traces are kept in named volumes (`card-agent_cache`, `card-agent_traces`), so they survive rebuilds.
- **Fault switches.** `DEMO_MODE=true` is set in `docker-compose.yml` so the panel can use them. That is acceptable only because the site is behind the login.

## Redeploy after a change
From the repo on your machine (only committed files are shipped):
```
git archive --format=tar HEAD | ssh brbik-vm 'tar -x -C ~/grounded-card-agent'
ssh brbik-vm 'cd ~/grounded-card-agent && docker compose up -d --build'
```
If the nginx snippet or site file changed:
```
ssh brbik-vm 'sudo cp ~/grounded-card-agent/deploy/nginx-card-agent.conf /etc/nginx/snippets/card-agent.conf && sudo cp ~/grounded-card-agent/deploy/nginx-card-agent-site.conf /etc/nginx/sites-available/card-agent.siteagentify.com && sudo nginx -t && sudo systemctl reload nginx'
```

## Operate
```
ssh brbik-vm 'cd ~/grounded-card-agent && docker compose ps && docker compose logs -f api'
ssh brbik-vm 'docker run --rm -v card-agent_traces:/t alpine tail -n 3 /t/$(date -u +%F).jsonl'  # latest traces
```

## Roll back or remove
```
ssh brbik-vm 'cd ~/grounded-card-agent && docker compose down'            # stop (volumes kept)
ssh brbik-vm 'sudo rm /etc/nginx/sites-enabled/card-agent.siteagentify.com && sudo nginx -t && sudo systemctl reload nginx'
```
The default site is unchanged; earlier backups of it are in `~/nginx-backups/` on the VM.

## Known limits
- **One host.** There is no replica or health-based restart beyond Docker's `restart: unless-stopped`.
- **Credit.** Every question spends OpenRouter credit. When the credit runs out, the site answers with the safe fallback message (HTTP 402 is handled, not shown as an error).
