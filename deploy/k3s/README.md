# Wardrowbe en k3s con Cloudflare Zero Trust

Overlay de kustomize sobre `k8s/` para correr este fork en un k3s casero, publicado con un
Cloudflare Tunnel y con login por Cloudflare Access. No abre puertos ni usa Traefik ni cert-manager.

```
Celular ──► Cloudflare (Access: tu email + MFA) ──► Tunnel ──► cloudflared ──► frontend:3000
                                                                                   │ /api/v1
                                                                                   ▼
                                                      Postgres ◄── backend:8000 ──► IA (Gemini u otra)
                                                      Redis    ◄── worker, image-worker
```

El frontend ya hace de proxy de `/api/v1` al backend, así que el único servicio expuesto es
`frontend:3000`, y solo cloudflared puede llegar a él (`network-policy.yaml`).

## 1. Imágenes

1. Hacé fork de `Anyesh/wardrowbe` y subí esta rama a `main`.
2. En el fork, habilitá Actions. El workflow **Release** corre en cada push a `main` y publica
   `ghcr.io/<tu-usuario>/wardrowbe:backend-latest` y `:frontend-latest` (y `backend-sha-<commit>`).
   También abre PRs de release-please; si te molestan, desactivá ese job en `.github/workflows/release.yml`.
3. En `kustomization.yaml`, cambiá `YOUR_GITHUB_USER` por tu usuario en minúsculas.

**Imagen privada:** los paquetes de GHCR de un fork nacen privados. O lo hacés público
(Package settings → Change visibility; el código ya es público), o creás el pull secret y
descomentás el patch `imagePullSecrets` en `kustomization.yaml`:

```bash
kubectl create namespace wardrobe
kubectl -n wardrobe create secret docker-registry ghcr \
  --docker-server=ghcr.io --docker-username=<tu-usuario> --docker-password=<PAT con read:packages>
```

## 2. Cloudflare

**Tunnel.** Zero Trust → Networks → Tunnels → Create tunnel (cloudflared). Copiá el token y
agregá un *public hostname*, por ejemplo `ropa.tudominio.com` → `HTTP` →
`frontend.wardrobe.svc.cluster.local:3000`.
Si ya tenés un cloudflared corriendo en el cluster, usá ese tunnel: sacá `cloudflared.yaml` de
`kustomization.yaml` y asegurate de que sus pods tengan la etiqueta `app=cloudflared` (o ajustá
`network-policy.yaml`).

**Login (OIDC).** Access → Applications → Add an application → SaaS → OIDC:

- Redirect URL: `https://ropa.tudominio.com/api/auth/callback/oidc`
- Scopes: `openid`, `email`, `profile`
- Activá PKCE (la app lo usa).
- Policy: tu email (y MFA, como en el panel).

Copiá *Client ID*, *Client secret* e *Issuer*
(`https://<team>.cloudflareaccess.com/cdn-cgi/access/sso/oidc/<client-id>`).

**Opcional, recomendado:** una aplicación *Self-hosted* de Access sobre `ropa.tudominio.com` con la
misma policy, así nadie llega ni a la pantalla de login sin pasar por Cloudflare.

## 3. IA

Por defecto `config.env` usa Gemini por su API compatible con OpenAI, que tiene plan gratis: sacá
una API key en Google AI Studio y confirmá ahí el nombre del modelo Flash vigente. Ojo: en el plan
gratis Google puede usar lo que mandás para mejorar sus productos.

Cualquier API compatible con OpenAI sirve; el chequeo de compras necesita un modelo de visión que
acepte **varias imágenes en un mensaje** (Gemini, GPT-4o/4.1-mini, Qwen2.5-VL en Ollama…). Los
modelos de una sola imagen (moondream, llava) etiquetan bien pero el chequeo cae al modo
"solo por etiquetas".

## 4. Configurar y desplegar

```bash
cd deploy/k3s
./generate-secrets.sh          # crea secrets.env y cloudflared.env (ignorados por git)
$EDITOR secrets.env            # oidc-client-id, oidc-client-secret, ai-api-key
$EDITOR cloudflared.env        # token del tunnel
$EDITOR config.env             # dominio, issuer OIDC, modelo
cd ../..

kubectl kustomize deploy/k3s | less   # revisá lo que se va a aplicar
kubectl apply -k deploy/k3s
kubectl -n wardrobe get pods -w
```

Entrá a `https://ropa.tudominio.com`, iniciá sesión y cargá tu ropa en **Wardrobe** (acepta carga
masiva; la IA etiqueta cada prenda sola).

## 5. Actualizar

Cada push a `main` publica imágenes nuevas. Después:

```bash
kubectl -n wardrobe rollout restart deploy/backend deploy/worker deploy/image-worker deploy/frontend
```

## Chequeo de compras ("Shop")

Pestaña **Shop** en el celular (o *Shopping Check* en el menú). Sacás una foto de la prenda en la
tienda y la app:

1. La etiqueta igual que a tu ropa (tipo, color, estampado, material, estilo, formalidad).
2. Elige hasta 6 prendas tuyas que se le parecen por esas etiquetas (mismo rol en el cuerpo:
   una camisa compite con una remera, nunca con un jean).
3. Le muestra al modelo la foto nueva junto a esas 6, más una lista de tu otra ropa, y le pide
   cuánto se parece cada una, con qué combinaría y un veredicto: *ya lo tenés*, *pensalo* o *dale*.
4. Si esa segunda llamada falla, responde igual usando solo las etiquetas, y lo avisa.

La foto no se guarda. Si la comprás, **"I bought it"** la agrega a tu armario con el mismo
flujo que cualquier prenda.

Endpoint: `POST /api/v1/shopping/check` (multipart, campo `image`).
