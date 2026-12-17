import json
import os
import time
import requests
import base64
import logging
import config

logger = logging.getLogger(__name__)

# ── Freno de emergencia ──────────────────────────────────────────────────────
# Si el hosting responde 429 (rate limit) o no contesta, dejamos de mandarle
# pedidos por el resto del ciclo. Seguir insistiendo solo alarga el bloqueo
# del escudo anti-bots y gasta el tiempo del workflow.
_wp_bloqueado = False
_wp_motivo = ""


def wp_disponible() -> bool:
    return not _wp_bloqueado


def _bloquear(motivo: str):
    global _wp_bloqueado, _wp_motivo
    if not _wp_bloqueado:
        logger.error(f"WordPress BLOQUEADO para este ciclo: {motivo}. No se envían más pedidos.")
    _wp_bloqueado = True
    _wp_motivo = motivo


def _registrar_error(e: Exception):
    """Activa el freno si el error es de rate limit o de conexión CONTRA WordPress
    (no por fallas al bajar una imagen de otro sitio)."""
    req = getattr(e, "request", None)
    req_url = getattr(req, "url", "") or ""
    wp_host = config.WP_URL.split("//")[-1].split("/")[0] if config.WP_URL else ""
    if wp_host and wp_host not in req_url:
        return
    if isinstance(e, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
        _bloquear(f"sin respuesta ({type(e).__name__})")
    elif isinstance(e, requests.exceptions.HTTPError) and e.response is not None \
            and e.response.status_code == 429:
        _bloquear("429 Too Many Requests")


def check_wp_api() -> bool:
    """
    Pedido autenticado liviano para saber si el hosting acepta al bot.
    Se llama al inicio del ciclo: si falla, no se reescribe nada con IA
    (para no gastar cuota) y las notas quedan para el ciclo siguiente.
    """
    try:
        r = requests.get(
            f"{config.WP_URL}/wp-json/wp/v2/users/me",
            headers=_auth_header(), params={"_fields": "id"}, timeout=15,
        )
        if r.status_code == 429:
            _bloquear("429 Too Many Requests (chequeo inicial)")
            return False
        if r.status_code in (401, 403):
            _bloquear(f"credenciales rechazadas ({r.status_code})")
            return False
        if "application/json" not in r.headers.get("Content-Type", ""):
            _bloquear(f"respuesta no JSON (posible desafío anti-bot, HTTP {r.status_code})")
            return False
        r.raise_for_status()
        return True
    except Exception as e:
        _bloquear(f"chequeo inicial falló: {e}")
        return False


def _post_with_retry(url: str, headers: dict, data=None, json_data=None, timeout: int = 30, max_retries: int = 2) -> requests.Response:
    """POST con un reintento ante 429 solo si el servidor indica Retry-After corto."""
    if _wp_bloqueado:
        raise requests.exceptions.ConnectionError(f"WordPress bloqueado: {_wp_motivo}")
    resp = None
    for attempt in range(max_retries):
        resp = requests.post(url, headers=headers, data=data, json=json_data, timeout=timeout)
        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After", "")
            if attempt < max_retries - 1 and retry_after.isdigit() and int(retry_after) <= 20:
                logger.warning(f"WordPress 429 — reintentando en {retry_after}s")
                time.sleep(int(retry_after))
                continue
            _bloquear("429 Too Many Requests")
        return resp
    return resp


# ── Caché de etiquetas y categorías ──────────────────────────────────────────
# Antes cada nota hacía ~12 pedidos solo para buscar/crear sus 5 etiquetas y la
# categoría. Guardamos nombre → ID en un JSON que se commitea con la DB.
TERMS_CACHE_PATH = "wp_terms_cache.json"
_terms_cache = None


def _cache() -> dict:
    global _terms_cache
    if _terms_cache is None:
        try:
            with open(TERMS_CACHE_PATH, encoding="utf-8") as f:
                _terms_cache = json.load(f)
        except Exception:
            _terms_cache = {}
        _terms_cache.setdefault("tags", {})
        _terms_cache.setdefault("categories", {})
    return _terms_cache


def _cache_set(kind: str, name: str, term_id: int):
    c = _cache()
    c[kind][name.strip().lower()] = term_id
    try:
        tmp = TERMS_CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False, indent=0, sort_keys=True)
        os.replace(tmp, TERMS_CACHE_PATH)
    except Exception as e:
        logger.debug(f"No se pudo guardar caché de términos: {e}")


def _get_or_create_term(kind: str, name: str) -> int | None:
    """kind: 'tags' o 'categories'. Retorna el ID (lo crea si no existe)."""
    key = name.strip().lower()
    if not key:
        return None
    cached = _cache()[kind].get(key)
    if cached:
        return cached
    if _wp_bloqueado:
        return None
    try:
        url = f"{config.WP_URL}/wp-json/wp/v2/{kind}"
        resp = requests.get(url, headers=_auth_header(), params={"search": name, "per_page": 10}, timeout=10)
        resp.raise_for_status()
        for term in resp.json():
            if term["name"].strip().lower() == key:
                _cache_set(kind, name, term["id"])
                return term["id"]
        headers = {**_auth_header(), "Content-Type": "application/json"}
        resp = requests.post(url, data=json.dumps({"name": name}), headers=headers, timeout=10)
        if resp.status_code == 400 and resp.json().get("code") == "term_exists":
            term_id = resp.json().get("data", {}).get("term_id")
            if term_id:
                _cache_set(kind, name, term_id)
            return term_id
        resp.raise_for_status()
        term_id = resp.json().get("id")
        logger.info(f"WordPress: {kind} creado '{name}' ID={term_id}")
        if term_id:
            _cache_set(kind, name, term_id)
        return term_id
    except Exception as e:
        _registrar_error(e)
        logger.warning(f"WordPress get_or_create {kind} ('{name}') error: {e}")
        return None


def _auth_header() -> dict:
    credentials = f"{config.WP_USERNAME}:{config.WP_APP_PASSWORD}"
    token = base64.b64encode(credentials.encode()).decode()
    return {"Authorization": f"Basic {token}"}


def upload_image(image_path: str = None, filename: str = "foto.jpg", image_url: str = None) -> tuple:
    """
    Sube una imagen a la Media Library de WordPress.
    Acepta un archivo local (image_path) o una URL remota (image_url).
    Retorna (media_id, media_url).
    """
    try:
        api_url = f"{config.WP_URL}/wp-json/wp/v2/media"

        if image_url and not image_path:
            # Descargar la imagen desde la URL y subirla
            r = requests.get(image_url, timeout=15)
            r.raise_for_status()
            img_data = r.content
            # Detectar extensión
            ct = r.headers.get("Content-Type", "image/jpeg")
            ext = "jpg" if "jpeg" in ct or "jpg" in ct else ct.split("/")[-1]
            filename = f"foto.{ext}"
        else:
            with open(image_path, "rb") as f:
                img_data = f.read()

        headers = {
            **_auth_header(),
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Type": "image/jpeg",
        }
        resp = _post_with_retry(api_url, headers=headers, data=img_data, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        media_id = data.get("id")
        media_url = data.get("source_url", "")
        logger.info(f"WordPress: imagen subida, media ID={media_id}")
        return media_id, media_url
    except Exception as e:
        _registrar_error(e)
        logger.error(f"WordPress upload_image error: {e}")
        return None, None


def get_or_create_category(name: str) -> int | None:
    """Retorna el ID de la categoría WP (la crea si no existe). Usa caché local."""
    return _get_or_create_term("categories", name)


def get_or_create_tag(name: str) -> int | None:
    """Retorna el ID del tag WP (lo crea si no existe). Usa caché local."""
    return _get_or_create_term("tags", name)


def get_or_create_tags(names: list) -> list:
    """Retorna lista de IDs de tags para los nombres dados."""
    ids = []
    for name in names:
        tag_id = get_or_create_tag(name)
        if tag_id:
            ids.append(tag_id)
    return ids


def create_post(
    title: str,
    body_html: str,
    original_url: str,
    source_name: str,
    featured_media_id: int = None,
    sticky: bool = False,
    categories: list = None,
    tags: list = None,
    fuentes: list = None,
    sin_fuente: bool = False,
) -> str | None:
    """
    Crea un post en WordPress.
    Retorna (post_id, post_url) o (None, None) si falla.
    """
    try:
        if sin_fuente:
            # Nota propia de Ahora Noticias (fútbol): sin pie de fuentes
            attribution = ""
        elif fuentes and len(fuentes) > 1:
            # Nota armada con varios medios: se cita a todos
            links = ", ".join(
                f'<a href="{u}" target="_blank" rel="noopener">{n}</a>' for n, u in fuentes
            )
            attribution = f"<p><em>Fuentes: {links}</em></p>"
        else:
            attribution = (
                f'<p><em>Fuente original: <a href="{original_url}" target="_blank" rel="noopener">'
                f"{source_name}</a></em></p>"
            )
        full_content = body_html + attribution

        # Si hay una nota fijada a mano en la portada, no destacar notas nuevas
        if sticky and get_pinned_post_ids() != []:
            logger.info("WordPress: hay nota con etiqueta 'Portada fija' (o no se pudo verificar); la nota nueva no se destaca")
            sticky = False

        payload = {
            "title": title,
            "content": full_content,
            "status": "publish",
            "sticky": sticky,
        }
        if featured_media_id:
            payload["featured_media"] = featured_media_id
        if categories:
            payload["categories"] = categories
        if tags:
            payload["tags"] = tags

        url = f"{config.WP_URL}/wp-json/wp/v2/posts"
        headers = {
            **_auth_header(),
            "Content-Type": "application/json",
        }
        resp = _post_with_retry(url, headers=headers, json_data=payload, timeout=30)
        resp.raise_for_status()
        post_data = resp.json()
        post_id = str(post_data["id"])
        post_url = post_data.get("link", "")
        logger.info(f"WordPress: post creado ID={post_id} URL={post_url}")
        return post_id, post_url
    except Exception as e:
        _registrar_error(e)
        logger.error(f"WordPress create_post error: {e}")
        return None, None


def get_posts_by_category(category_id: int, per_page: int = 20) -> list[dict]:
    """Retorna posts de una categoría ordenados por fecha desc."""
    try:
        url = f"{config.WP_URL}/wp-json/wp/v2/posts"
        params = {"categories": category_id, "per_page": per_page, "orderby": "date", "order": "desc", "status": "publish"}
        resp = requests.get(url, headers=_auth_header(), params=params, timeout=15)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logger.warning(f"WordPress get_posts_by_category({category_id}) error: {e}")
        return []


def delete_post(post_id: int) -> bool:
    """Elimina un post de WordPress (lo mueve a papelera)."""
    try:
        url = f"{config.WP_URL}/wp-json/wp/v2/posts/{post_id}"
        resp = requests.delete(url, headers=_auth_header(), params={"force": True}, timeout=15)
        resp.raise_for_status()
        logger.info(f"WordPress: post ID={post_id} eliminado")
        return True
    except Exception as e:
        logger.warning(f"WordPress delete_post({post_id}) error: {e}")
        return False


def get_sticky_post_ids() -> list[int]:
    """Retorna los IDs de todos los posts actualmente marcados como sticky."""
    try:
        url = f"{config.WP_URL}/wp-json/wp/v2/posts"
        params = {"sticky": True, "per_page": 20, "status": "publish"}
        resp = requests.get(url, headers=_auth_header(), params=params, timeout=15)
        resp.raise_for_status()
        return [p["id"] for p in resp.json()]
    except Exception as e:
        logger.warning(f"WordPress get_sticky_post_ids error: {e}")
        return []


def set_sticky(post_id: int, sticky: bool) -> bool:
    """Cambia el estado sticky de un post existente."""
    try:
        url = f"{config.WP_URL}/wp-json/wp/v2/posts/{post_id}"
        headers = {**_auth_header(), "Content-Type": "application/json"}
        resp = requests.post(url, data=json.dumps({"sticky": sticky}), headers=headers, timeout=15)
        resp.raise_for_status()
        return True
    except Exception as e:
        logger.warning(f"WordPress set_sticky({post_id}, {sticky}) error: {e}")
        return False


PINNED_TAG_SLUG = "portada-fija"  # etiqueta "Portada fija" en WordPress


def get_pinned_post_ids() -> list[int] | None:
    """
    IDs de las notas publicadas con la etiqueta "Portada fija" (fijadas a mano).
    Retorna [] si no hay ninguna y None si no se pudo consultar.
    """
    try:
        base = f"{config.WP_URL}/wp-json/wp/v2"
        resp = requests.get(f"{base}/tags", headers=_auth_header(),
                            params={"slug": PINNED_TAG_SLUG}, timeout=10)
        resp.raise_for_status()
        tags = resp.json()
        if not tags:
            return []
        resp = requests.get(f"{base}/posts", headers=_auth_header(),
                            params={"tags": tags[0]["id"], "per_page": 20, "status": "publish"},
                            timeout=15)
        resp.raise_for_status()
        return [p["id"] for p in resp.json()]
    except Exception as e:
        logger.warning(f"WordPress get_pinned_post_ids error: {e}")
        return None


FUTBOL_TAG_ID = 234        # etiqueta "Fútbol"
DEPORTES_CATEGORY_ID = 66  # categoría "Deportes"


def _es_futbol(post_ids: list[int]) -> set[int] | None:
    """
    De post_ids, devuelve los que son de fútbol/deportes (etiqueta Fútbol o
    categoría Deportes). None si no se pudo consultar.
    """
    if not post_ids:
        return set()
    try:
        resp = requests.get(
            f"{config.WP_URL}/wp-json/wp/v2/posts", headers=_auth_header(),
            params={"include": ",".join(str(int(p)) for p in post_ids),
                    "per_page": 100, "_fields": "id,tags,categories"},
            timeout=15)
        resp.raise_for_status()
        return {p["id"] for p in resp.json()
                if FUTBOL_TAG_ID in p.get("tags", [])
                or DEPORTES_CATEGORY_ID in p.get("categories", [])}
    except Exception as e:
        logger.warning(f"WordPress _es_futbol error: {e}")
        return None


def rotate_sticky_posts(new_post_ids: list[int] = None, max_sticky: int = 4):
    """
    Mantiene el hero con los max_sticky posts más recientes.

    - Fútbol/Deportes no se destaca en la portada (pedido de Esteban, 17-dic-2026):
      se publica igual pero sin sticky. Si una nota de fútbol es prioridad
      nacional, se fija a mano con la etiqueta "Portada fija".

    - Si alguna nota tiene la etiqueta "Portada fija", esa manda: queda como única
      destacada y no se destacan notas nuevas hasta que se le quite la etiqueta.
    - Si no, marca los new_post_ids como sticky y quita el sticky a los más viejos
      (ID menor) hasta dejar solo max_sticky.
    - Llamable sin argumentos: solo limpia/rota los stickies existentes.
    """
    pinned = get_pinned_post_ids()
    if pinned is None:
        logger.warning("WordPress: no se pudo verificar 'Portada fija'; no se tocan los destacados")
        return

    if pinned:
        logger.info(f"WordPress: portada fija {pinned}; no se destacan notas nuevas")
        current = get_sticky_post_ids()
        for pid in pinned:
            if pid not in current:
                set_sticky(pid, True)
        for pid in set(current) | {int(p) for p in (new_post_ids or [])}:
            if pid not in pinned:
                set_sticky(pid, False)
        return

    # Marcar los nuevos como sticky (salvo fútbol/deportes)
    nuevos = [int(p) for p in (new_post_ids or [])]
    futbol = _es_futbol(nuevos)
    if futbol is None:
        logger.warning("WordPress: no se pudo verificar si las notas son de fútbol; no se destacan")
        nuevos = []
    for pid in nuevos:
        if pid in futbol:
            logger.info(f"WordPress: post ID={pid} es de fútbol/deportes; no se destaca")
            continue
        if set_sticky(pid, True):
            logger.info(f"WordPress: post ID={pid} marcado como destacado")

    # Obtener lista actualizada de todos los stickies y sacar fútbol/deportes
    current = get_sticky_post_ids()
    futbol_actual = _es_futbol(current) or set()
    for pid in futbol_actual:
        if set_sticky(pid, False):
            logger.info(f"WordPress: sticky quitado a post ID={pid} (fútbol/deportes)")
    current = [p for p in current if p not in futbol_actual]
    if len(current) <= max_sticky:
        return

    # Quitar sticky a los más viejos (ID menor = publicado antes)
    sorted_ids = sorted(current, reverse=True)  # desc: más reciente primero
    to_remove = sorted_ids[max_sticky:]
    for pid in to_remove:
        set_sticky(pid, False)
        logger.info(f"WordPress: sticky quitado a post ID={pid} (excede máx {max_sticky})")
