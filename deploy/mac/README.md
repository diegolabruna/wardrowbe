# Wardrowbe en la Mac

`ropa.labruna.net` corre acá con docker compose (OrbStack) desde el 2026-12-15. Antes estaba en
el k3s (`argo-config/manifests/wardrowbe`); allá quedó apagado, ver el README de ese directorio.

```
Celular ──► Cloudflare (Access: PIN por email + passkey) ──► túnel wardrowbe-mac ──► cloudflared
                                                                    │ /api/v1          │ resto
                                                                    ▼                  ▼
                                    Postgres, Redis ◄── backend:8000 ◄──────────── frontend:3000
                                                        worker, image-worker
```

- No publica puertos en la Mac: cloudflared sale hacia Cloudflare y recibe por ahí.
- Access sigue igual que antes (es del lado de Cloudflare, no le importa dónde está el origen),
  y el login de la app sigue contra el OIDC de Access con la misma URL.
- Las rutas del túnel están en `cloudflared.yml`, como el Ingress del cluster: `/api/v1` directo
  al backend, el resto a la web.
- `.env` (git-ignored, 600) tiene los secretos que eran `wardrowbe-secrets` del cluster, el token
  del túnel (`cloudflared tunnel token wardrowbe-mac`) y `WARDROWBE_SHA`, el commit cuya imagen
  corre.

## Operación

Todo desde este directorio:

```sh
docker compose ps
docker compose logs -f backend
docker compose logs -f worker          # etiquetado con IA
docker compose logs -f cloudflared     # el túnel
docker compose exec postgres psql -U wardrobe -d wardrobe
docker compose down                    # apagar (los datos quedan en los volúmenes)
docker compose up -d                   # prender
```

Los contenedores tienen `restart: unless-stopped`: vuelven solos cuando arranca OrbStack. Para
que el sitio esté arriba, la Mac tiene que estar prendida, despierta y con OrbStack abierto.

## Actualizar

Cada push a `main` del fork publica `ghcr.io/diegolabruna/wardrowbe:{backend,frontend}-sha-<commit>`
(workflow *Fork deploy*). Cuando termine:

```sh
sed -i '' "s/^WARDROWBE_SHA=.*/WARDROWBE_SHA=$(git rev-parse origin/main)/" .env
docker compose pull && docker compose up -d   # `migrate` corre alembic antes del backend
```

## Backup

Los datos viven en los volúmenes `wardrowbe_pgdata` y `wardrowbe_uploads` de OrbStack. No hay
backup automático (en el cluster iba a R2 todos los días). A mano:

```sh
docker compose exec -T postgres pg_dump -U wardrobe -d wardrobe | gzip > ~/wardrowbe-$(date +%F).sql.gz
docker compose run --rm --no-deps -T --entrypoint tar backend -C /data/uploads -cf - . > ~/wardrowbe-fotos-$(date +%F).tar
```
