"""
Pasada diaria de noticias de Santiago del Estero.
Corre una vez al día, publica hasta 8 notas locales redactadas como propias
(sin citar medios) y deja la más importante como Destacado (sticky) en el hero.

El hosting admite pocos pedidos por hora desde GitHub: por eso cada nota usa
solo dos (foto y publicación) y, si responde 429, se corta la pasada. Las notas
que quedaron sin publicar no se marcan como vistas y entran en la próxima.

Uso:
    python _publicar_sde_diario.py [--max 8]
    python _publicar_sde_diario.py --simular   # redacta y muestra, sin tocar WordPress
"""
import argparse
import base64
import logging
import os
import re
import tempfile
import time
import unicodedata
from datetime import date, datetime
from io import BytesIO

from dotenv import load_dotenv
from PIL import Image

load_dotenv()

import config
import database
from image_resolver import resolve_news_image
from publishers import wordpress
from rewriter import rewrite_article
from scraper import extract_article, fetch_entries

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger("publicar_sde_diario")

MIN_CHARS = 300
DEDUP_THRESHOLD = 0.45
DEDUP_HOURS = 12
MIN_ANCHO_FOTO = 600
CATEGORIA = "Santiago del Estero"

# Fuentes de config.NEWS_SOURCES, en orden de prioridad para elegir el Destacado
_PRIORIDAD_FUENTE = {
    "El Liberal": 1,
    "Gobierno SDE": 2,
    "Santiago Ciudad": 3,
    "Municipalidad La Banda": 4,
}

# El Liberal mezcla notas nacionales e internacionales en su portada: solo se
# toman las que nombran a la provincia o a una de sus localidades.
_FUENTES_MIXTAS = {"El Liberal"}
_CANDIDATAS_MIXTAS = 15
# Con mayúsculas a propósito: "la banda" o "frías" en minúscula son otra cosa.
_SDE_RE = re.compile(
    r"Santiago del Estero|[Ss]antiague[nñ]|\bLa Banda\b|Termas de R[ií]o Hondo|\b(?:de|en) Fr[ií]as\b|"
    r"\bA[nñ]atuya\b|\bQuimil[ií]\b|\bMonte Quemado\b|\bLoreto\b|\bClodomira\b|\bForres\b|"
    r"\bPampa de los Guanacos\b|\bSuncho Corral\b"
)

_STOPWORDS = {
    "el","la","los","las","un","una","de","del","al","en","con","por","para",
    "que","se","lo","le","y","o","a","es","son","fue","ha","hay","no","si",
    "ya","pero","como","este","esta","ese","esa","todo","cada","nuevo","nueva",
}


def _palabras(titulo: str) -> set:
    s = unicodedata.normalize("NFD", titulo)
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return {p for p in s.split() if len(p) > 3 and p not in _STOPWORDS}


def _jaccard(a: str, b: str) -> float:
    wa, wb = _palabras(a), _palabras(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _es_duplicado(titulo: str, recientes: list[str]) -> bool:
    return any(_jaccard(titulo, t) >= DEDUP_THRESHOLD for t in recientes)


def _es_de_santiago(texto: str) -> bool:
    return bool(_SDE_RE.search(texto or ""))


def _recolectar() -> list[tuple[dict, dict]]:
    """
    Notas nuevas intercaladas (una de cada fuente por vuelta). La fuente que
    empieza cambia cada día, para que no salga siempre primero la misma cuando
    el hosting deja publicar pocas.
    """
    fuentes = [s for s in config.NEWS_SOURCES if s["name"] in _PRIORIDAD_FUENTE]
    inicio = date.today().toordinal() % len(fuentes)
    por_fuente = []
    for source in fuentes[inicio:] + fuentes[:inicio]:
        tope = _CANDIDATAS_MIXTAS if source["name"] in _FUENTES_MIXTAS else source.get("max_articles", 5)
        nuevas = [e for e in fetch_entries(source, max_items=tope)
                  if e.get("url") and len(e.get("title", "").strip()) >= 10
                  and not database.is_published(e["url"])]
        logger.info(f"Fuente {source['name']}: {len(nuevas)} notas nuevas")
        por_fuente.append([(source, e) for e in nuevas])

    vueltas = max((len(f) for f in por_fuente), default=0)
    return [f[i] for i in range(vueltas) for f in por_fuente if i < len(f)]


def _foto_incrustada(data_uri: str) -> str | None:
    """Guarda como JPG temporal una foto que viene en la respuesta (La Banda)."""
    try:
        img = Image.open(BytesIO(base64.b64decode(data_uri.split(",", 1)[1])))
        if img.width < MIN_ANCHO_FOTO:
            logger.info(f"  Foto descartada: {img.width}px de ancho")
            return None
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            img.convert("RGB").save(f, "JPEG", quality=90)
        return f.name
    except Exception as e:
        logger.warning(f"  Foto incrustada ilegible: {e}")
        return None


def _buscar_foto(entry: dict, article, nota: dict) -> dict:
    """Argumentos para wordpress.upload_image, o {} si no hay una foto válida."""
    if entry.get("image_data"):
        path = _foto_incrustada(entry["image_data"])
        return {"image_path": path} if path else {}
    img = resolve_news_image(title=nota["title"], summary=entry.get("summary", ""),
                             article_url=article.url, article_image_url=article.image_url)
    return {"image_url": img["image_url"]} if img["status"] == "VALIDATED" else {}


def run(max_articles: int = 8, simular: bool = False) -> int:
    database.init_db()
    logger.info(f"=== Pasada SDE diaria — máx {max_articles} notas{' (SIMULACIÓN)' if simular else ''} ===")

    recientes = database.get_recent_titles(hours=DEDUP_HOURS)
    candidatas = _recolectar()

    def descartar(url, titulo, fuente):
        if not simular:
            database.mark_seen(url, titulo, fuente)

    publicados: list[tuple[int, str, str]] = []  # (wp_id, título, fuente)
    errores_ia = 0

    for source, entry in candidatas:
        if len(publicados) >= max_articles:
            break
        fuente, url, title = source["name"], entry["url"].strip(), entry["title"].strip()

        if _es_duplicado(title, recientes):
            logger.info(f"  [DUP] {title[:60]}")
            descartar(url, title, fuente)
            continue

        article = extract_article(url, fuente, title, entry.get("summary", ""),
                                  full_text=entry.get("full_text"), image_url=entry.get("image_url"))
        if not article or len(article.full_text) < MIN_CHARS:
            logger.info(f"  [SIN TEXTO] {title[:60]}")
            descartar(url, title, fuente)
            continue
        if fuente in _FUENTES_MIXTAS and not _es_de_santiago(f"{title} {article.full_text}"):
            # No se marca como vista: la puede tomar el autopublicador general
            logger.info(f"  [NO ES DE SANTIAGO] {title[:60]}")
            continue

        nota = rewrite_article(article.title, article.full_text, fuente, sin_citar=True)
        if nota.get("error_temporal"):
            errores_ia += 1
            logger.warning(f"  [IA NO DISPONIBLE] queda para la próxima pasada: {title[:60]}")
            if errores_ia >= 2:
                logger.error("La IA no responde — se corta la pasada.")
                break
            continue
        if not nota["es_publicable"]:
            descartar(url, title, fuente)
            continue
        if _es_duplicado(nota["title"], recientes):
            logger.info(f"  [DUP tras redactar] {nota['title'][:60]}")
            descartar(url, nota["title"], fuente)
            continue

        foto = _buscar_foto(entry, article, nota)
        if not foto:
            logger.info(f"  [SIN FOTO] no se publica: {nota['title'][:60]}")
            descartar(url, nota["title"], fuente)
            continue
        try:
            if simular:
                logger.info(f"  [SIMULADA] [{fuente}] {nota['title']} | {len(nota['body_html'])} caracteres | "
                            f"foto: {foto.get('image_url') or 'incrustada'}")
                recientes.append(nota["title"])
                publicados.append((0, nota["title"], fuente))
                continue

            media_id, _ = wordpress.upload_image(
                filename=f"sde-{datetime.now().strftime('%Y%m%d%H%M%S')}.jpg", **foto)
        finally:
            if foto.get("image_path"):
                os.unlink(foto["image_path"])

        if not media_id:
            if not wordpress.wp_disponible():
                logger.error("WordPress bloqueado — se corta la pasada; lo pendiente queda para la próxima.")
                break
            logger.warning(f"  No se pudo subir la foto: queda para la próxima pasada: {nota['title'][:60]}")
            continue

        cat_id = wordpress.get_or_create_category(CATEGORIA)
        post_id, post_url = wordpress.create_post(
            title=nota["title"],
            body_html=nota["body_html"],
            original_url=url,
            source_name=fuente,
            featured_media_id=media_id,
            categories=[cat_id] if cat_id else None,
            sin_fuente=True,
        )
        if not post_id:
            if not wordpress.wp_disponible():
                logger.error("WordPress bloqueado — se corta la pasada; lo pendiente queda para la próxima.")
                break
            logger.error(f"  WordPress falló: queda para la próxima pasada: {nota['title'][:60]}")
            continue

        database.mark_published(url=url, title=nota["title"], source=fuente, wp_post_id=post_id)
        recientes.append(nota["title"])
        publicados.append((int(post_id), nota["title"], fuente))
        logger.info(f"  ✓ [{fuente}] {nota['title'][:65]} → {post_url}")
        time.sleep(1)

    logger.info(f"{'Simuladas' if simular else 'Publicadas'} en la pasada SDE: {len(publicados)}")

    if publicados and not simular and wordpress.wp_disponible():
        mejor_id, mejor_titulo, mejor_fuente = min(publicados, key=lambda p: _PRIORIDAD_FUENTE[p[2]])
        logger.info(f"Destacando: [{mejor_fuente}] {mejor_titulo[:65]} (ID={mejor_id})")
        wordpress.rotate_sticky_posts(new_post_ids=[mejor_id], max_sticky=4)

    return len(publicados)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--max", type=int, default=8)
    parser.add_argument("--simular", action="store_true", help="No toca WordPress ni la base")
    args = parser.parse_args()
    run(max_articles=args.max, simular=args.simular)
