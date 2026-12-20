"""
News Auto-Publisher
Monitorea RSS de diarios, reescribe con IA y publica en WordPress, Facebook, Instagram y WhatsApp.
Instagram: de lo publicado en la web se eligen las notas en tendencia (ver tendencias.py),
en ventanas horarias de Argentina (6-9h, 12-15h, 21-00h).
"""
import os
import re
import ssl
import socket
import time
import logging
import schedule
import tempfile
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

import config
import database
from scraper import fetch_entries, extract_article
from rewriter import rewrite_article
from flyer_generator import generate_flyer
from image_resolver import resolve_news_image
import tendencias
from publishers import wordpress, facebook, instagram, whatsapp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("autopublisher.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("main")


# ── Deduplicación semántica por similitud de palabras clave ──────────────────
# Detecta cuando dos artículos de distintas fuentes cubren el mismo tema.

DEDUP_HOURS = 12              # ventana de comparación (horas atrás)
DEDUP_THRESHOLD = 0.38        # similitud Jaccard para duplicado (post-rewrite)
DEDUP_THRESHOLD_PRE = 0.50    # umbral más estricto para pre-filtro (sin gastar API)
MIN_BODY_CHARS = 300          # mínimo de texto en el cuerpo reescrito para publicar
MIN_RELEVANCE_SCORE = 3       # ig_relevancia mínimo para publicar en cualquier canal

_STOPWORDS_ES = {
    "el", "la", "los", "las", "un", "una", "unos", "unas",
    "de", "del", "al", "en", "con", "por", "para", "que", "segun",
    "se", "lo", "le", "les", "su", "sus", "y", "o", "a", "e",
    "es", "son", "fue", "era", "ha", "han", "hay", "no", "ni",
    "si", "ya", "mas", "pero", "como", "muy", "bien", "aqui",
    "cuando", "donde", "quien", "cual", "cuales", "sobre", "ante",
    "tras", "entre", "durante", "desde", "hasta", "tambien",
    "este", "esta", "estos", "estas", "ese", "esa", "esos", "esas",
    "aquel", "todo", "toda", "todos", "todas", "otro", "otra",
    "mismo", "misma", "cada", "nuevo", "nueva", "gran", "solo",
    "tras", "junto", "luego", "pese", "tras", "segun", "ante",
}


def _palabras_clave(titulo: str) -> set[str]:
    sin_tildes = unicodedata.normalize("NFD", titulo)
    sin_tildes = "".join(c for c in sin_tildes if unicodedata.category(c) != "Mn")
    limpio = re.sub(r"[^\w\s]", " ", sin_tildes.lower())
    return {p for p in limpio.split() if len(p) > 3 and p not in _STOPWORDS_ES}


def _jaccard(titulo_a: str, titulo_b: str) -> float:
    a = _palabras_clave(titulo_a)
    b = _palabras_clave(titulo_b)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def es_tema_duplicado(
    nuevo_titulo: str,
    titulos_recientes: list[str],
    umbral: float = DEDUP_THRESHOLD,
) -> tuple[bool, str, float]:
    mejor_sim = 0.0
    mejor_titulo = ""
    for titulo in titulos_recientes:
        sim = _jaccard(nuevo_titulo, titulo)
        if sim > mejor_sim:
            mejor_sim = sim
            mejor_titulo = titulo
    return mejor_sim >= umbral, mejor_titulo, round(mejor_sim, 2)


def _cuerpo_valido(body_html: str) -> bool:
    texto = re.sub(r"<[^>]+>", "", body_html or "").strip()
    return len(texto) >= MIN_BODY_CHARS


# ── Filtro de contenido irrelevante por título o URL ─────────────────────────

_TITULO_SPAM = [
    r"\bgana\s*gato\b",
    r"\bmelate\b",
    r"\btris\b",
    r"\bpoblanito\b",
    r"n[uú]meros?\s+ganadores?",
    r"resultados?\s+(del?|de\s+la)\s+sorteo",
    r"\bboleto\s+ganador\b",
]

_INFOBAE_URL_SKIP = [
    r"infobae\.com/america/",
    r"infobae\.com/en/",
]

MAX_NO_ARGENTINA_POR_CICLO = 1

_CADENA3_AUTOPROMOCIONAL = [
    r"\bcadena\s*3\b",
    r"\bel\s+show\s+del\s+mediod[ií]a\b",
    r"\bv[ií]a\s+pa[ií]s\b",
    r"\bla\s+ma[ñn]ana\s+de\s+cadena\b",
    r"\bprimera\s+tarde\b",
    r"\bariel\s+rod[rí]guez\b",
    r"\bnuestro\s+(programa|equipo|conductor)\b",
]


def _es_irrelevante(titulo: str, url: str, source_name: str) -> bool:
    titulo_lower = titulo.lower()
    for patron in _TITULO_SPAM:
        if re.search(patron, titulo_lower):
            return True
    if source_name == "Infobae":
        for patron in _INFOBAE_URL_SKIP:
            if re.search(patron, url):
                return True
    if source_name == "Cadena 3":
        for patron in _CADENA3_AUTOPROMOCIONAL:
            if re.search(patron, titulo_lower):
                logger.debug(f"  [CADENA3] Contenido propio descartado: {titulo[:60]}")
                return True
    return False


REGION_PRIORITY = {"Argentina": 0, "Latinoamerica": 1, "Internacional": 2}


def _region_sort_key(item):
    return REGION_PRIORITY.get(item.get("region", "Argentina"), 2)


IG_POSTING_WINDOWS = [
    (6, 9),
    (12, 15),
    (21, 24),
]
IG_MAX_PER_RUN = 2
IG_DAILY_LIMIT = 50
# Toda nota publicada en la web con relevancia IA >= IG_CANDIDATO_MIN queda como
# candidata. Al llegar la ventana horaria se publica la de mayor puntaje de
# tendencia (tendencias.py) que supere IG_TREND_MIN.
IG_CANDIDATO_MIN = 5
IG_TREND_MIN = 8.0
IG_CANDIDATO_HORAS = 8          # una candidata más vieja ya no es noticia para IG
IG_RELEVANCE_MIN_MUNICIPAL = 4
IG_MUNICIPAL_SOURCES = {"Santiago Ciudad", "Municipalidad La Banda"}
TZ_AR = ZoneInfo("America/Argentina/Buenos_Aires")


def _is_ig_window() -> bool:
    hora = datetime.now(TZ_AR).hour   # el runner de GitHub está en UTC
    return any(start <= hora < end for start, end in IG_POSTING_WINDOWS)


def _ssl_ok() -> bool:
    """Verifica que ahoranoticias.com.ar tenga SSL válido antes de intentar publicar en IG."""
    try:
        ctx = ssl.create_default_context()
        with ctx.wrap_socket(socket.socket(), server_hostname="ahoranoticias.com.ar") as s:
            s.settimeout(10)
            s.connect(("ahoranoticias.com.ar", 443))
        return True
    except ssl.SSLCertVerificationError as e:
        logger.warning(f"Instagram bloqueado: certificado SSL de ahoranoticias.com.ar inválido — {e}")
        return False
    except Exception as e:
        logger.warning(f"Instagram bloqueado: no se pudo conectar a ahoranoticias.com.ar — {e}")
        return False


# ── Procesamiento de fuentes ──────────────────────────────────────────────────

def process_source(source: dict, titulos_recientes: list[str], no_argentina_count: list = None):
    logger.info(f"Procesando fuente: {source['name']}")
    entries = fetch_entries(source, max_items=source.get("max_articles", config.MAX_ARTICLES_PER_RUN))

    pending = []
    for entry in entries:
        if not wordpress.wp_disponible():
            logger.warning("  WordPress bloqueado — las notas restantes quedan para el próximo ciclo.")
            break
        url = entry["url"]
        if not url:
            continue
        if database.is_published(url):
            logger.debug(f"Ya publicado: {url}")
            continue

        logger.info(f"Nueva noticia: {entry['title'][:80]}")

        if _es_irrelevante(entry["title"], url, source["name"]):
            logger.info(f"  [IRRELEVANTE] Descartado por título/URL: {entry['title'][:70]}")
            database.mark_seen(url, entry["title"], source["name"])
            continue

        dup_pre, titulo_sim_pre, sim_pre = es_tema_duplicado(
            entry["title"], titulos_recientes, umbral=DEDUP_THRESHOLD_PRE
        )
        if dup_pre:
            logger.info(
                f"  [PRE-DEDUP] Tema ya cubierto (sim={sim_pre}) — saltando sin reescribir:\n"
                f"    NUEVO:     {entry['title'][:70]}\n"
                f"    YA EXISTE: {titulo_sim_pre[:70]}"
            )
            database.mark_seen(url, entry["title"], source["name"])
            continue

        article = extract_article(
            url, source["name"], entry["title"], entry["summary"],
            full_text=entry.get("full_text"),
            image_url=entry.get("image_url"),
        )
        if not article:
            logger.warning(f"  [CONTENIDO] Insuficiente o error al extraer: {url}")
            database.mark_seen(url, entry["title"], source["name"])
            continue

        rewritten = rewrite_article(article.title, article.full_text, source["name"])

        if rewritten.get("error_temporal"):
            # La IA no respondió (503/429/timeout): no se descarta, se reintenta en el próximo ciclo
            logger.info(f"  [IA NO DISPONIBLE] Se reintenta en el próximo ciclo: {entry['title'][:70]}")
            continue

        if not rewritten.get("es_publicable", False):
            logger.info(
                f"  [NO PUBLICABLE] Gemini rechazó el contenido: "
                f"{(rewritten.get('title') or entry['title'])[:70]}"
            )
            database.mark_seen(url, rewritten.get("title") or entry["title"], source["name"])
            continue

        if not _cuerpo_valido(rewritten["body_html"]):
            logger.warning(
                f"  [CUERPO] Contenido insuficiente tras reescritura — saltando: "
                f"{rewritten['title'][:70]}"
            )
            database.mark_seen(url, rewritten["title"], source["name"])
            continue

        if rewritten.get("ig_relevancia", 5) < MIN_RELEVANCE_SCORE:
            logger.info(
                f"  [RELEVANCIA] Score {rewritten.get('ig_relevancia')}/10 muy bajo — no se publica: "
                f"{rewritten['title'][:70]}"
            )
            database.mark_seen(url, rewritten["title"], source["name"])
            continue

        duplicado, titulo_similar, similitud = es_tema_duplicado(
            rewritten["title"], titulos_recientes
        )
        if duplicado:
            logger.info(
                f"  [POST-DEDUP] Tema repetido (sim={similitud}) — saltando:\n"
                f"    NUEVO:     {rewritten['title'][:70]}\n"
                f"    YA EXISTE: {titulo_similar[:70]}"
            )
            database.mark_seen(url, rewritten["title"], source["name"])
            continue

        region = rewritten.get("region", "Argentina")

        if region in ("Internacional", "Latinoamerica"):
            if not rewritten.get("es_catastrofe", False):
                logger.info(
                    f"  [INTERNACIONAL] Descartado — no es catástrofe: {rewritten['title'][:60]}"
                )
                database.mark_seen(url, rewritten["title"], source["name"])
                continue
            if no_argentina_count is not None and no_argentina_count[0] >= MAX_NO_ARGENTINA_POR_CICLO:
                logger.info(
                    f"  [CUOTA] Límite internacional alcanzado ({MAX_NO_ARGENTINA_POR_CICLO}/ciclo) "
                    f"— saltando: {rewritten['title'][:60]}"
                )
                database.mark_seen(url, rewritten["title"], source["name"])
                continue

        pending.append({
            "url": url,
            "article": article,
            "rewritten": rewritten,
            "region": region,
        })

    pending.sort(key=_region_sort_key)
    if pending:
        logger.info(f"  → Orden: {[p['region'] for p in pending]}")

    processed = 0
    for item in pending:
        url = item["url"]
        article = item["article"]
        rewritten = item["rewritten"]
        categoria = rewritten.get("categoria", "")
        ig_score = rewritten.get("ig_relevancia", 5)

        # 1. Resolver imagen con validación completa (técnica + semántica + visual Gemini)
        img_result = resolve_news_image(
            title=rewritten["title"],
            summary=rewritten.get("whatsapp_text", ""),
            article_url=url,
            article_image_url=article.image_url,
        )

        if img_result["status"] != "VALIDATED":
            logger.warning(
                f"  → Sin imagen validada — redes sociales bloqueadas. "
                f"Razones: {img_result.get('rejection_reasons', [])[:2]}"
            )
            imagen_limpia = None
            imagen_validada = False
        else:
            imagen_limpia = img_result["image_url"]
            imagen_validada = True
            logger.info(
                f"  → Imagen validada | estrategia={img_result['strategy']} "
                f"| score={img_result['final_score']:.0f}"
            )

        # 2. Subir foto original a WordPress como imagen destacada
        wp_post_id = None
        wp_post_url = None
        media_id = None
        media_url = None

        if imagen_limpia:
            media_id, media_url = wordpress.upload_image(
                image_url=imagen_limpia,
                filename=f"foto-{datetime.now().strftime('%Y%m%d%H%M%S')}.jpg",
            )

        # 3. Publicar en WordPress
        cat_id = None
        if rewritten.get("categoria"):
            cat_id = wordpress.get_or_create_category(rewritten["categoria"])

        tag_ids = []
        if rewritten.get("tags"):
            tag_ids = wordpress.get_or_create_tags(rewritten["tags"])

        wp_post_id, wp_post_url = wordpress.create_post(
            title=rewritten["title"],
            body_html=rewritten["body_html"],
            original_url=url,
            source_name=source["name"],
            featured_media_id=media_id,
            categories=[cat_id] if cat_id else None,
            tags=tag_ids if tag_ids else None,
        )

        if not wp_post_id or not wp_post_url:
            logger.error(
                f"WordPress falló para '{rewritten['title'][:60]}' — "
                f"cancelando FB/IG/WA. Queda pendiente para el próximo ciclo."
            )
            # NO se marca como vista: si fue un problema del hosting, se reintenta.
            if not wordpress.wp_disponible():
                break
            continue

        # 4. WhatsApp — puede publicar sin imagen
        wa_sent = whatsapp.send_to_channel(
            text=rewritten["whatsapp_text"],
            wp_post_url=wp_post_url,
        )

        # GUARD CLAUSE: no publicar en redes sociales sin imagen validada
        if not imagen_validada:
            logger.warning(
                f"SOCIAL_PUBLICATION_BLOCKED: imagen no validada para "
                f"'{rewritten['title'][:60]}'. Publicado solo en WP + WA."
            )
            database.mark_published(
                url=url,
                title=rewritten["title"],
                source=source["name"],
                wp_post_id=str(wp_post_id) if wp_post_id else None,
                fb_post_id=None,
                ig_post_id=None,
                wa_sent=wa_sent,
            )
            titulos_recientes.append(rewritten["title"])
            if rewritten.get("region", "Argentina") != "Argentina" and no_argentina_count is not None:
                no_argentina_count[0] += 1
            processed += 1
            time.sleep(5)
            continue

        # 5. Publicar en Facebook (imagen validada garantizada)
        fb_image = media_url or imagen_limpia
        fb_post_id = facebook.post_link(
            title=rewritten["title"],
            wp_post_url=wp_post_url,
            original_url=url,
            image_url=fb_image,
            caption=rewritten.get("facebook_caption"),
        )

        # 6. Dejar como candidata a Instagram. El flyer se genera recién si la nota
        #    resulta elegida por tendencia (publish_ig_queue), así no se sube un flyer
        #    a WordPress por cada nota.
        ig_encolado = False
        es_municipal = source["name"] in IG_MUNICIPAL_SOURCES
        ig_min = IG_RELEVANCE_MIN_MUNICIPAL if es_municipal else IG_CANDIDATO_MIN
        if ig_score >= ig_min and imagen_limpia:
            ig_encolado = database.ig_queue_add(
                url=url,
                title=rewritten["title"],
                ig_caption=rewritten["instagram_caption"],
                flyer_public_url=None,
                relevance_score=ig_score,
                source=source["name"],
                image_url=imagen_limpia,
                categoria=categoria,
            )
            logger.info(f"  → IG candidata: relevancia={ig_score}/10")
        else:
            logger.info(f"  → IG omitido: relevancia={ig_score}/10 (mínimo {ig_min})")

        # 7. Registrar en DB
        database.mark_published(
            url=url,
            title=rewritten["title"],
            source=source["name"],
            wp_post_id=str(wp_post_id) if wp_post_id else None,
            fb_post_id=str(fb_post_id) if fb_post_id else None,
            ig_post_id=None,
            wa_sent=wa_sent,
        )

        logger.info(
            f"Publicado: WP={wp_post_id} | FB={fb_post_id} | "
            f"IG={'candidata' if ig_encolado else 'omitido'} | WA={wa_sent}"
        )
        titulos_recientes.append(rewritten["title"])

        if rewritten.get("region", "Argentina") != "Argentina" and no_argentina_count is not None:
            no_argentina_count[0] += 1

        processed += 1
        time.sleep(2)

    logger.info(f"  → {source['name']}: {processed} artículos nuevos publicados")


def _seleccionar_ig(limit: int) -> list[dict]:
    """
    Puntúa las candidatas por tendencia AHORA (la cobertura crece con las horas)
    y devuelve las mejores, intercalando municipales y generales como antes.
    """
    candidatas = database.ig_queue_get_candidates(max_age_hours=IG_CANDIDATO_HORAS)
    if not candidatas:
        return []
    vistos = database.get_recent_titles_with_source(hours=tendencias.COBERTURA_HORAS)
    trends = tendencias.google_trends()

    municipales, generales = [], []
    for c in candidatas:
        score, detalle = tendencias.puntaje(
            c["title"] or "", c.get("source", ""), c.get("relevance_score", 0), vistos, trends
        )
        c["trend_score"] = score
        c["trend_detalle"] = detalle
        if c.get("source", "") in IG_MUNICIPAL_SOURCES:
            if (c.get("relevance_score") or 0) >= IG_RELEVANCE_MIN_MUNICIPAL:
                municipales.append(c)
        elif score >= IG_TREND_MIN:
            generales.append(c)

    generales.sort(key=lambda c: c["trend_score"], reverse=True)
    municipales.sort(key=lambda c: c["trend_score"], reverse=True)
    for c in generales[:5]:
        logger.info(
            f"  IG ranking: {c['trend_score']:>4} | rel={c['relevance_score']} "
            f"| medios={len(c['trend_detalle']['medios'])} "
            f"| trends={'sí' if c['trend_detalle']['google_trends'] else 'no'} | {c['title'][:60]}"
        )

    last_was_municipal = database.ig_queue_last_posted_source() in IG_MUNICIPAL_SOURCES
    order = [generales, municipales] if (last_was_municipal or not municipales) else [municipales, generales]
    result, i = [], 0
    while len(result) < limit and (generales or municipales):
        primary, secondary = order[i % 2], order[(i + 1) % 2]
        result.append(primary.pop(0) if primary else secondary.pop(0))
        i += 1
    return result


def _flyer_para(item: dict) -> str | None:
    """Usa el flyer ya subido o lo genera y lo sube a WordPress."""
    if item.get("flyer_public_url"):
        return item["flyer_public_url"]
    if not wordpress.wp_disponible():
        return None
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
        flyer_path = tmp.name
    try:
        generate_flyer(
            title=item["title"],
            source_name=item.get("source", ""),
            article_image_url=item.get("image_url"),
            template_path=config.FLYER_TEMPLATE_PATH,
            output_path=flyer_path,
            categoria=item.get("categoria") or "",
        )
        _, flyer_url = wordpress.upload_image(
            image_path=flyer_path,
            filename=f"flyer-{datetime.now().strftime('%Y%m%d%H%M%S')}.jpg",
        )
        if flyer_url:
            database.ig_queue_update_flyer(item["original_url"], flyer_url, item.get("trend_score"))
        return flyer_url
    except Exception as e:
        logger.error(f"Error generando flyer para IG: {e}")
        return None
    finally:
        try:
            os.unlink(flyer_path)
        except Exception:
            pass


def publish_ig_queue():
    """
    En ventana horaria de IG (hora Argentina), publica las candidatas con mayor
    puntaje de tendencia. Máximo IG_MAX_PER_RUN por ciclo y IG_DAILY_LIMIT por día.
    """
    if not _is_ig_window():
        logger.debug("Fuera de ventana horaria de Instagram.")
        return
    if not _ssl_ok():
        return  # mensaje ya logueado en _ssl_ok()

    posts_hoy = database.ig_queue_count_today()
    restantes_dia = IG_DAILY_LIMIT - posts_hoy
    if restantes_dia <= 0:
        logger.warning(f"Instagram: límite diario alcanzado ({posts_hoy}/{IG_DAILY_LIMIT}).")
        return

    elegidas = _seleccionar_ig(min(IG_MAX_PER_RUN, restantes_dia))
    if not elegidas:
        logger.info(f"Instagram: ninguna candidata supera el puntaje de tendencia ({IG_TREND_MIN}).")
        return

    logger.info(
        f"Ventana IG activa ({datetime.now(TZ_AR).strftime('%H:%M')} AR) | "
        f"hoy={posts_hoy}/{IG_DAILY_LIMIT} | publicando {len(elegidas)}"
    )
    for item in elegidas:
        flyer_url = _flyer_para(item)
        if not flyer_url:
            logger.warning(f"  ✗ IG sin flyer (WordPress no disponible): {item['title'][:60]}")
            continue
        ig_post_id = instagram.post_image(
            image_path=None,
            caption=item["ig_caption"],
            public_image_url=flyer_url,
        )
        if ig_post_id:
            database.ig_queue_mark_posted(item["original_url"], ig_post_id)
            logger.info(
                f"  ✓ IG publicado: {item['title'][:60]} "
                f"(tendencia={item['trend_score']}) ID={ig_post_id}"
            )
        else:
            logger.warning(f"  ✗ IG falló: {item['title'][:60]}")
        time.sleep(4)


def _contar_publicados() -> int:
    import sqlite3
    try:
        with sqlite3.connect(database.DB_PATH) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE wp_post_id IS NOT NULL"
            ).fetchone()
            return row[0] if row else 0
    except Exception:
        return 0


def run_cycle():
    logger.info("=" * 60)
    logger.info(f"Iniciando ciclo: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    titulos_recientes = database.get_recent_titles(hours=DEDUP_HOURS)
    # Notas que ya publicó el bot de fútbol (futbol.py): no repetirlas desde Infobae, Clarín, etc.
    try:
        import futbol
        titulos_recientes += futbol._titulos_db(futbol.FUTBOL_DB, DEDUP_HOURS)
    except Exception as e:
        logger.debug(f"No se pudieron leer títulos de fútbol: {e}")
    logger.info(f"Deduplicador cargado: {len(titulos_recientes)} títulos de las últimas {DEDUP_HOURS}h")

    no_argentina_count = [0]
    publicados_tanda = [0]

    if not wordpress.check_wp_api():
        logger.error(
            "━━━ WordPress no acepta al bot (ver motivo arriba). No se procesan fuentes en este "
            "ciclo para no gastar IA ni perder notas: quedan para el próximo. ━━━"
        )
        publish_ig_queue()
        return

    original_process = process_source

    def _tracked_process(source, titulos_recientes, no_argentina_count):
        antes = _contar_publicados()
        original_process(source, titulos_recientes, no_argentina_count)
        publicados_tanda[0] += _contar_publicados() - antes

    for source in config.NEWS_SOURCES:
        try:
            _tracked_process(source, titulos_recientes, no_argentina_count)
        except Exception as e:
            logger.error(f"Error procesando {source['name']}: {e}")
        if not wordpress.wp_disponible():
            logger.error("WordPress bloqueado — se corta la tanda.")
            break
        time.sleep(1)

    logger.info(
        f"━━━ RESUMEN TANDA ━━━ "
        f"Publicados: {publicados_tanda[0]} | "
        f"Internacionales (catástrofes): {no_argentina_count[0]}/{MAX_NO_ARGENTINA_POR_CICLO}"
    )

    provincias_cubiertas = {s.get("provincia") for s in config.NEWS_SOURCES if s.get("provincia")}
    logger.info(f"Provincias monitoreadas: {len(provincias_cubiertas)} | {sorted(provincias_cubiertas)}")

    publish_ig_queue()

    logger.info("Ciclo finalizado.")


def main():
    logger.info("News Auto-Publisher iniciado.")
    database.init_db()
    facebook.resolve_page_token()  # verifica Page Token vs User Token al arranque

    run_cycle()

    schedule.every(config.CHECK_INTERVAL_MINUTES).minutes.do(run_cycle)
    logger.info(f"Corriendo cada {config.CHECK_INTERVAL_MINUTES} minutos...")

    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    main()
