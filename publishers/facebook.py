import requests
import logging
import time
import config

logger = logging.getLogger(__name__)

GRAPH_URL = "https://graph.facebook.com/v19.0"
WP_DOMAIN = "ahoranoticias.com.ar"   # dominio propio — NUNCA linkear a otro

# Cache del token resuelto para la página (se calcula una sola vez por proceso).
_page_token_cache: dict = {}


def _graph_get(path: str, token: str, fields: str) -> dict | None:
    """GET a la Graph API. Devuelve el JSON o None si falla (nunca lanza)."""
    try:
        r = requests.get(
            f"{GRAPH_URL}/{path}",
            params={"fields": fields, "access_token": token},
            timeout=15,
        )
        if not r.ok:
            logger.warning(f"Facebook GET /{path} error {r.status_code}: {r.text[:300]}")
            return None
        return r.json()
    except Exception as e:
        # Solo el tipo: el mensaje de requests puede incluir la URL con el access_token.
        logger.warning(f"Facebook GET /{path} error de red: {type(e).__name__}")
        return None


def resolve_page_token(force: bool = False) -> str | None:
    """
    Verifica que META_ACCESS_TOKEN sea un Page Access Token de FB_PAGE_ID y
    devuelve el token que hay que usar para publicar en la página.

    - Si /me responde con el ID de la página → ya es Page Token, se usa tal cual.
    - Si /me responde con otro ID → es un User Access Token. Se loguea un error
      claro y se intenta obtener el Page Token desde /me/accounts (requiere
      pages_show_list + pages_manage_posts y que el usuario administre la página).
    - Si no se puede resolver, se devuelve el token original (se mantiene el
      fallback a /feed para no dejar de publicar).

    El resultado se cachea por proceso. Nunca loguea el token.
    """
    token = config.META_ACCESS_TOKEN
    page = str(config.FB_PAGE_ID or "").strip()

    if not force and "token" in _page_token_cache:
        return _page_token_cache["token"]

    resolved = token
    if not token:
        logger.error("Facebook: META_ACCESS_TOKEN no está configurado.")
    elif not page:
        logger.error("Facebook: FB_PAGE_ID no está configurado; no se puede verificar el token.")
    else:
        me = _graph_get("me", token, "id,name")
        if me is None:
            logger.error(
                "Facebook: no se pudo verificar META_ACCESS_TOKEN con /me "
                "(¿token vencido o inválido?). Se usará tal cual."
            )
        elif str(me.get("id")) == page:
            logger.info(f"Facebook: token OK — es Page Access Token de '{me.get('name')}' ({page}).")
        else:
            logger.error(
                f"Facebook: META_ACCESS_TOKEN NO es un Page Access Token de la página {page} "
                f"(/me devolvió id={me.get('id')}, probablemente un User Access Token). "
                "Con este token /photos falla y los posts salen SIN foto. "
                "Intentando obtener el Page Access Token desde /me/accounts..."
            )
            page_token = _page_token_from_accounts(token, page)
            if page_token:
                resolved = page_token
                logger.info(
                    f"Facebook: Page Access Token obtenido desde /me/accounts para la página {page}. "
                    "Se usará para publicar. Recomendado: guardarlo como META_ACCESS_TOKEN "
                    "(ver README, sección 'Page Access Token de Facebook')."
                )
            else:
                logger.error(
                    f"Facebook: no se pudo obtener el Page Access Token de la página {page} "
                    "desde /me/accounts. Revisá que el token tenga pages_show_list y "
                    "pages_manage_posts y que el usuario administre la página. "
                    "Se seguirá publicando con fallback a link post (sin foto)."
                )

    _page_token_cache["token"] = resolved
    return resolved


def _page_token_from_accounts(user_token: str, page_id: str) -> str | None:
    """Busca el access_token de page_id en /me/accounts (siguiendo la paginación)."""
    data = _graph_get("me/accounts", user_token, "id,name,access_token")
    for _ in range(20):  # tope de páginas por seguridad
        if not data:
            return None
        for acc in data.get("data", []):
            if str(acc.get("id")) == page_id and acc.get("access_token"):
                return acc["access_token"]
        next_url = (data.get("paging") or {}).get("next")
        if not next_url:
            return None
        try:
            r = requests.get(next_url, timeout=15)
            data = r.json() if r.ok else None
        except Exception as e:
            logger.warning(f"Facebook /me/accounts paginación error: {type(e).__name__}")
            return None
    return None


def _like_post(post_id: str, token: str) -> None:
    """
    Da 'Me gusta' al post desde la propia página inmediatamente después
    de publicarlo. Esto activa la señal de engagement en el algoritmo
    del New Pages Experience (NPE) de Facebook, que de lo contrario
    no distribuye posts API en el feed móvil sin engagement inicial.
    """
    try:
        r = requests.post(
            f"{GRAPH_URL}/{post_id}/likes",
            data={"access_token": token},
            timeout=15,
        )
        if r.ok:
            logger.info(f"Facebook: like propio agregado al post {post_id}")
        else:
            logger.warning(f"Facebook like error: {r.text[:100]}")
    except Exception as e:
        logger.warning(f"Facebook like error (no fatal): {e}")


def post_link(
    title: str,
    wp_post_url: str,
    original_url: str,
    image_url: str = None,
    caption: str = None,
) -> str | None:
    """
    Publica en Facebook apuntando a ahoranoticias.com.ar.

    GUARD CLAUSE DE IMAGEN: Esta función solo debe llamarse desde el pipeline
    principal cuando imagen_validada=True (validada por image_resolver.py).
    Sin imagen_url, se llama a _post_link_fallback como contingencia, pero
    el flujo normal garantiza que image_url siempre esté presente.

    Si hay imagen: publica como FOTO (endpoint /photos) con la URL como texto
    plano en el mensaje — el algoritmo de Meta no penaliza este formato como
    los link posts (3-5× más alcance orgánico). Da like propio al publicar.

    Si no hay imagen (no debería ocurrir en flujo normal): fallback a link post
    con warning prominente.

    REGLA CRÍTICA: si wp_post_url no es de nuestro sitio, se cancela.
    NUNCA se linkea a la fuente original.
    """
    link = (wp_post_url or "").strip()
    if not link or WP_DOMAIN not in link:
        logger.error(
            f"Facebook BLOQUEADO: '{link}' no pertenece a {WP_DOMAIN}. "
            f"Publicación cancelada para evitar linkear a fuentes externas."
        )
        return None

    page  = config.FB_PAGE_ID
    token = resolve_page_token()

    if image_url:
        return _post_photo(page, token, image_url, caption or title, link)
    else:
        # Esto no debería ocurrir en el flujo normal (image_resolver garantiza imagen validada)
        logger.warning(
            "Facebook: post_link llamado SIN imagen validada — "
            "esto no debería ocurrir en el flujo normal. Usando fallback de link post."
        )
        return _post_link_fallback(page, token, title, link, caption)


def _post_photo(page: str, token: str, image_url: str, caption: str, link: str) -> str | None:
    """
    Publica como foto (endpoint /photos). Mayor alcance orgánico que link posts
    porque Meta no detecta intención de sacar usuarios de la plataforma.
    La URL va como texto plano al final del mensaje.
    """
    message = f"{caption}\n\n🔗 {link}"
    try:
        r = requests.post(
            f"{GRAPH_URL}/{page}/photos",
            data={
                "url": image_url,
                "message": message,
                "access_token": token,
            },
            timeout=30,
        )
        r.raise_for_status()
        post_id = r.json().get("id") or r.json().get("post_id")
        logger.info(f"Facebook: foto publicada ID={post_id}")

        if post_id:
            time.sleep(2)
            _like_post(post_id, token)

        return post_id
    except requests.exceptions.HTTPError as e:
        resp_text = e.response.text[:400] if e.response is not None else "N/A"
        # Error 200 = publish_actions deprecado → el token es User Token, no Page Token
        if e.response is not None and e.response.status_code == 403 and '"code":200' in resp_text:
            logger.error(
                "Facebook /photos bloqueado: el token almacenado es un User Access Token. "
                "Regenerá META_ACCESS_TOKEN como Page Access Token con pages_manage_posts "
                "(ver README, sección 'Page Access Token de Facebook'). "
                "Intentando fallback a link post..."
            )
            return _post_link_fallback(page, token, caption, link)
        logger.error(f"Facebook photo post HTTP error: {e} | response={resp_text}")
        return None
    except Exception as e:
        logger.error(f"Facebook _post_photo error: {e}")
        return None


def _post_link_fallback(page: str, token: str, title: str, link: str, caption: str = None) -> str | None:
    """Fallback a link post cuando no hay imagen disponible."""
    message = caption or f"📰 {title}\n\nLeé la nota completa en nuestro sitio 👇"
    try:
        r = requests.post(
            f"{GRAPH_URL}/{page}/feed",
            data={
                "message": message,
                "link": link,
                "access_token": token,
            },
            timeout=30,
        )
        r.raise_for_status()
        post_id = r.json().get("id")
        logger.info(f"Facebook: link post (sin imagen) ID={post_id} | {link}")

        if post_id:
            time.sleep(2)
            _like_post(post_id, token)

        return post_id
    except requests.exceptions.HTTPError as e:
        logger.error(
            f"Facebook link fallback HTTP error: {e} | "
            f"response={e.response.text[:300] if e.response is not None else 'N/A'}"
        )
        return None
    except Exception as e:
        logger.error(f"Facebook _post_link_fallback error: {e}")
        return None


def delete_post(post_id: str) -> bool:
    """
    Elimina un post de Facebook por su ID (formato PAGE_ID_POST_ID o solo POST_ID).
    Retorna True si se eliminó correctamente.
    """
    token = resolve_page_token()
    try:
        r = requests.delete(
            f"{GRAPH_URL}/{post_id}",
            params={"access_token": token},
            timeout=15,
        )
        r.raise_for_status()
        success = r.json().get("success", False)
        if success:
            logger.info(f"Facebook: post eliminado ID={post_id}")
        else:
            logger.warning(f"Facebook: respuesta inesperada al eliminar {post_id}: {r.text[:200]}")
        return bool(success)
    except requests.exceptions.HTTPError as e:
        logger.error(
            f"Facebook delete_post HTTP error: {e} | "
            f"response={e.response.text[:300] if e.response is not None else 'N/A'}"
        )
        return False
    except Exception as e:
        logger.error(f"Facebook delete_post error: {e}")
        return False
