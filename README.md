# Ahora Noticias — Autopublicador

Autopublicador de noticias para [ahoranoticias.com.ar](https://ahoranoticias.com.ar):
WordPress, Facebook, Instagram y WhatsApp.

- Instalación y variables de entorno: [SETUP.md](SETUP.md)
- Documentación técnica: [DOCUMENTACION.md](DOCUMENTACION.md)
- Tests: `python -m unittest discover -s tests -v`

---

## Page Access Token de Facebook

Para que los posts de Facebook salgan **con foto** (endpoint `/{page-id}/photos`),
`META_ACCESS_TOKEN` tiene que ser un **Page Access Token** de la página `FB_PAGE_ID`.
Con un *User Access Token* Meta rechaza `/photos` (error 403, código 200) y el
sistema cae al fallback de link post **sin foto**.

### Cómo lo detecta el sistema

Al arrancar (`run_once.py` y `main.py`), `publishers/facebook.py` llama a
`resolve_page_token()`:

1. Consulta `GET /me` con el token. Si devuelve el ID de `FB_PAGE_ID`, el token es
   de página y se usa tal cual (`Facebook: token OK — es Page Access Token...`).
2. Si devuelve otro ID, es un User Token. Se loguea un **ERROR** claro
   (`META_ACCESS_TOKEN NO es un Page Access Token...`) y se intenta obtener el
   Page Token desde `GET /me/accounts`. Si lo encuentra, se usa para todo el ciclo.
3. Si no lo puede obtener, se loguea el motivo y se sigue publicando con el
   fallback a `/feed` (sin foto).

El paso 2 es un parche automático: lo correcto es guardar directamente un Page
Token de larga duración en el secret, siguiendo los pasos de abajo.

### Generar un Page Access Token de larga duración (no vence)

Necesitás el **App ID** y el **App Secret** de tu app (developers.facebook.com →
Tu App → Configuración → Básica) y ser administrador de la página.

**1. Token de usuario de corta duración**

En el [Graph API Explorer](https://developers.facebook.com/tools/explorer/):
elegí tu app, "User Token", y agregá los permisos:

- `pages_show_list`
- `pages_read_engagement`
- `pages_manage_posts`
- (para Instagram) `instagram_basic`, `instagram_content_publish`, `business_management`

Clic en **Generate Access Token** y aceptá el diálogo, seleccionando la página
de Ahora Noticias. Copiá el token (dura ~1 hora).

**2. Cambiarlo por un token de usuario de larga duración (~60 días)**

```bash
curl -G "https://graph.facebook.com/v19.0/oauth/access_token" \
  -d grant_type=fb_exchange_token \
  -d client_id=APP_ID \
  -d client_secret=APP_SECRET \
  -d fb_exchange_token=TOKEN_CORTO
```

La respuesta trae `access_token`: ese es el token de usuario largo.

**3. Obtener el Page Access Token desde /me/accounts**

```bash
curl -G "https://graph.facebook.com/v19.0/me/accounts" \
  -d fields=id,name,access_token \
  -d access_token=TOKEN_USUARIO_LARGO
```

Buscá la entrada cuyo `id` sea tu `FB_PAGE_ID` y copiá su `access_token`.
Un Page Token obtenido a partir de un token de usuario largo **no tiene
vencimiento** (se invalida si cambiás la contraseña, perdés el rol en la
página o revocás los permisos de la app).

**4. Verificarlo**

```bash
curl -G "https://graph.facebook.com/v19.0/me" \
  -d fields=id,name \
  -d access_token=PAGE_TOKEN
```

Tiene que devolver el ID y el nombre de la **página**. También podés pegarlo en el
[Access Token Debugger](https://developers.facebook.com/tools/debug/accesstoken/):
"Type" debe decir **Page** y "Expires" **Never**.

**5. Guardarlo**

- GitHub: Settings → Secrets and variables → Actions → `META_ACCESS_TOKEN`.
- Local: en `.env`, `META_ACCESS_TOKEN=...`.

> Nota: `META_ACCESS_TOKEN` también lo usa el publicador de Instagram. Un Page
> Token de la página vinculada a la cuenta de Instagram Business sirve para
> publicar en Instagram si se generó con `instagram_basic` e
> `instagram_content_publish`. Después de cambiarlo, revisá en el log del
> próximo ciclo que Facebook diga "token OK" y que Instagram publique bien.

Nunca subas el token al repo ni lo pegues en issues o logs.
