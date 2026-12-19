# Immich Home-Lab
Self-hosted Immich photo platform for me & my family.

## What I Used for This
- Ubuntu
- Podman
- Caddy
- Tailscale
- restic
- rclone
- Python
- Bash
- cron

## Network Design
The outside internet shouldn't be able to access my Immich instance at all:

1.  The container binds to `127.0.0.1:[PORT]:[PORT]` in `compose.yml`, so the app is only reachable from the host itself.
2.  I run Caddy, which binds the service to my server's Tailscale IP. 
3.  The hostname only resolves WITHIN the tailnet too, so HTTP-01 or TLS-ALPN can't work (they'd need a connection to a CA to work). A DNS-01 challenge proves the zone control for my service, which should give a TXT record, giving a publicly trusted cert for my internal service.

See `Caddyfile.example`.

## Backup Design

Three copies, one offsite. Nightly at 03:00, ~1h after Immich's own DB dump.
