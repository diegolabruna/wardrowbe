#!/usr/bin/env bash
# Writes secrets.env (random passwords) and an empty cloudflared.env next to this script.
# Fill in the OIDC client, the AI key and the tunnel token afterwards. Both files are git-ignored.
set -euo pipefail
cd "$(dirname "$0")"

if [ -e secrets.env ]; then
  echo "secrets.env already exists, leaving it alone." >&2
  exit 1
fi

umask 077
pg_password=$(openssl rand -hex 16)
cat > secrets.env <<SECRETS
postgres-password=${pg_password}
database-url=postgresql+asyncpg://wardrobe:${pg_password}@postgres:5432/wardrobe
nextauth-secret=$(openssl rand -hex 32)
backend-secret-key=$(openssl rand -hex 32)
# Cloudflare Access SaaS (OIDC) application: Client ID and Client secret.
oidc-client-id=
oidc-client-secret=
# API key of the AI provider in config.env (a Gemini key from Google AI Studio by default).
ai-api-key=
SECRETS

if [ ! -e cloudflared.env ]; then
  printf '# Tunnel token from Zero Trust > Networks > Tunnels > your tunnel > Docker command.\ntoken=\n' > cloudflared.env
fi

echo "Wrote secrets.env and cloudflared.env. Fill in oidc-client-id, oidc-client-secret, ai-api-key and token."
