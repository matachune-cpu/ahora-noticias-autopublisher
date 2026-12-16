import json
import time
import requests
import base64
import logging
import config

logger = logging.getLogger(__name__)


def _post_with_retry(url: str, headers: dict, data=None, json_data=None, timeout: int = 30, max_retries: int = 3) -> requests.Response:
    """POST con retry automático ante 429 (rate limit de WP), respetando Retry-After."""
    for attempt in range(max_retries):
        resp = requests.post(url, headers=headers, data=data, json=json_data, timeout=timeout)
        if resp.status_code == 429 and attempt < max_retries - 1:
            retry_after = resp.headers.get("Retry-After")
            if retry_after:
                try:
                    wait = min(int(retry_after), 60)  # cap at 60s to avoid blocking the workflow
                except ValueError:
                    wait = 30 * (attempt + 1)
            else:
                wait = 30 * (attempt + 1)  # 30s, 60s
            logger.warning(f"WordPress 429 rate limit — reintentando en {wait}s (intento {attempt + 1}/{max_retries})")
            time.sleep(wait)
            continue
        return resp
    return resp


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
        logger.error(f"WordPress upload_image error: {e}")
        return None, None


def get_or_create_category(name: str) -> int | None:
    """Retorna el ID de la categoría WP (la crea si no existe)."""
    try:
        url = f"{config.WP_URL}/wp-json/wp/v2/categories"
        # Buscar si ya existe
        resp = requests.get(url, headers=_auth_header(), params={"search": name, "per_page": 5}, timeout=10)
        resp.raise_for_status()
        for cat in resp.json():
            if cat["name"].lower() == name.lower():
                return cat["id"]
        # Crear si no existe
        headers = {**_auth_header(), "Content-Type": "application/json"}
        resp = requests.post(url, data=json.dumps({"name": name}), headers=headers, timeout=10)
        resp.raise_for_status()
        cat_id = resp.json().get("id")
        logger.info(f"WordPress: categoría creada '{name}' ID={cat_id}")
        return cat_id
    except Exception as e:
        logger.warning(f"WordPress get_or_create_category('{name}') error: {e}")
        return None


def get_or_create_tag(name: str) -> int | None:
    """Retorna el ID del tag WP (lo crea si no existe)."""
    try:
        url = f"{config.WP_URL}/wp-json/wp/v2/tags"
        resp = requests.get(url, headers=_auth_header(), params={"search": name, "per_page": 5}, timeout=10)
        resp.raise_for_status()
        for tag in resp.json():
            if tag["name"].lower() == name.lower():
                return tag["id"]
        headers = {**_auth_header(), "Content-Type": "application/json"}
        resp = requests.post(url, data=json.dumps({"name": name}), headers=headers, timeout=10)
        resp.raise_for_status()
        tag_id = resp.json().get("id")
        logger.info(f"WordPress: tag creado '{name}' ID={tag_id}")
        return tag_id
    except Exception as e:
        logger.warning(f"WordPress get_or_create_tag('{name}') error: {e}")
        return None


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
) -> str | None:
    """
    Crea un post en WordPress.
    Retorna (post_id, post_url) o (None, None) si falla.
    """
    try:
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


def rotate_sticky_posts(new_post_ids: list[int] = None, max_sticky: int = 4):
    """
    Mantiene el hero con los max_sticky posts más recientes.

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

    # Marcar los nuevos como sticky
    if new_post_ids:
        for pid in new_post_ids:
            if set_sticky(pid, True):
                logger.info(f"WordPress: post ID={pid} marcado como destacado")

    # Obtener lista actualizada de todos los stickies
    current = get_sticky_post_ids()
    if len(current) <= max_sticky:
        return

    # Quitar sticky a los más viejos (ID menor = publicado antes)
    sorted_ids = sorted(current, reverse=True)  # desc: más reciente primero
    to_remove = sorted_ids[max_sticky:]
    for pid in to_remove:
        set_sticky(pid, False)
        logger.info(f"WordPress: sticky quitado a post ID={pid} (excede máx {max_sticky})")
