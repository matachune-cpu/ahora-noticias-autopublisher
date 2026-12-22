import re
import feedparser
import requests
from bs4 import BeautifulSoup
from dataclasses import dataclass
from datetime import date
from typing import Optional
import logging

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-AR,es;q=0.9,en;q=0.8",
    # Sin "br": requests no descomprime Brotli si falta la librería, y los sitios
    # detrás de Cloudflare (El Liberal, sde.gob.ar) llegaban ilegibles.
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Cache-Control": "max-age=0",
}

JINA_URL = "https://r.jina.ai/"


def _fijar_encoding(resp: requests.Response):
    """
    Si el servidor declara el charset, se respeta. Si no, requests cae en
    ISO-8859-1 y salen símbolos: ahí se usa el detectado.
    """
    if "charset" not in resp.headers.get("Content-Type", "").lower():
        resp.encoding = resp.apparent_encoding or "utf-8"


@dataclass
class Article:
    url: str
    title: str
    summary: str
    full_text: str
    source_name: str
    image_url: Optional[str] = None


def fetch_entries(source: dict, max_items: int = 10) -> list[dict]:
    """Obtiene entradas según el tipo de fuente configurado."""
    if source.get("rss"):
        return _fetch_rss(source, max_items)
    elif source.get("labanda_api"):
        return _fetch_labanda_api(source, max_items)
    elif source.get("santiago_ciudad"):
        return _fetch_santiago_ciudad(source, max_items)
    elif source.get("sde_gobierno"):
        return _fetch_sde_gobierno(source, max_items)
    elif source.get("scrape_links"):
        return _fetch_by_scraping(source, max_items)
    return []


def _fetch_rss(source: dict, max_items: int) -> list[dict]:
    try:
        feed = feedparser.parse(source["rss"])
        entries = []
        for entry in feed.entries[:max_items]:
            entries.append({
                "url": entry.get("link", ""),
                "title": entry.get("title", ""),
                "summary": entry.get("summary", ""),
            })
        return entries
    except Exception as e:
        logger.error(f"RSS error for {source['name']}: {e}")
        return []


_MESES = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12,
}


def _parsear_fecha(texto: str) -> Optional[date]:
    """Lee fechas como '13 de diciembre del 2026' o '13 dic 2026'."""
    m = re.search(r"(\d{1,2})\s+(?:de\s+)?([a-záéíóú]{3,})\.?\s+(?:del?\s+)?(\d{4})", (texto or "").lower())
    if not m or m.group(2)[:3] not in _MESES:
        return None
    try:
        return date(int(m.group(3)), _MESES[m.group(2)[:3]], int(m.group(1)))
    except ValueError:
        return None


LABANDA_MAX_DIAS = 10  # el portal mantiene notas viejas en portada


def _fetch_labanda_api(source: dict, max_items: int) -> list[dict]:
    """
    Lee las noticias que el portal de la Municipalidad de La Banda carga en su
    portada (/api/portal/data). El texto completo viene en la respuesta; la foto
    viene incrustada (data:image/...) y se entrega en "image_data".
    """
    try:
        resp = requests.get(source["labanda_api"], headers=HEADERS, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        noticias = (data.get("data") or data).get("news", [])

        entries = []
        for n in noticias:
            art_id = n.get("id", "")
            title = (n.get("title") or "").strip()
            if not art_id or not title:
                continue

            fecha = _parsear_fecha(n.get("date", ""))
            if not fecha or (date.today() - fecha).days > LABANDA_MAX_DIAS:
                logger.info(f"La Banda: salteada por fecha ({n.get('date')}): {title[:60]}")
                continue

            soup = BeautifulSoup(n.get("content") or n.get("summary") or "", "lxml")
            full_text = re.sub(r"\s+", " ", soup.get_text(separator=" ", strip=True))

            imagen = n.get("imageUrl") or ""
            entries.append({
                "url": f"https://labanda.gob.ar/#/noticia/{art_id}",
                "title": title,
                "summary": n.get("summary") or "",
                "full_text": full_text,
                "image_url": imagen if imagen.startswith("http") else None,
                "image_data": imagen if imagen.startswith("data:image/") else None,
            })
            if len(entries) >= max_items:
                break

        logger.info(f"La Banda API: {len(entries)} noticias obtenidas")
        return entries
    except Exception as e:
        logger.error(f"La Banda API error: {e}")
        return []


def _fetch_santiago_ciudad(source: dict, max_items: int) -> list[dict]:
    try:
        resp = requests.get(source["url"], headers=HEADERS, timeout=15)
        resp.raise_for_status()
        _fijar_encoding(resp)
        soup = BeautifulSoup(resp.text, "lxml")

        h6_tags = soup.find_all("h6")
        seen = set()
        entries = []

        for h6 in h6_tags:
            title = h6.get_text(strip=True)
            if len(title) < 15:
                continue
            if re.match(r"^\d{1,2}[-/]\d{1,2}[-/]\d{4}$", title):
                continue

            parent = h6.find_parent(["div", "article", "li", "section"])
            href = None
            if parent:
                for a in parent.find_all("a", href=True):
                    if re.search(r"/noticias/\d+", a["href"]):
                        href = a["href"]
                        break
            if not href:
                for sib in h6.find_all_next("a", limit=3):
                    if re.search(r"/noticias/\d+", sib.get("href", "")):
                        href = sib["href"]
                        break

            if not href:
                continue
            if not href.startswith("http"):
                href = "https://www.santiagociudad.gov.ar" + href
            if href in seen:
                continue
            seen.add(href)

            # La imagen de la noticia siempre es /images/noticias/{ID}.jpg
            # El ID es el número al inicio del slug: /noticias/3208-este-viernes...
            image_url = None
            id_match = re.search(r"/noticias/(\d+)", href)
            if id_match:
                image_url = f"https://www.santiagociudad.gov.ar/images/noticias/{id_match.group(1)}.jpg"

            entries.append({"url": href, "title": title, "summary": "", "image_url": image_url})
            if len(entries) >= max_items:
                break

        logger.info(f"Santiago Ciudad scraping: {len(entries)} artículos encontrados")
        return entries
    except Exception as e:
        logger.error(f"Santiago Ciudad scraping error: {e}")
        return []


def _fetch_sde_gobierno(source: dict, max_items: int) -> list[dict]:
    """
    Scrapea el listado de noticias del Gobierno de Santiago del Estero (sde.gob.ar).
    Es un WordPress estándar: artículos en <article class="entry">,
    título en <h2 class="entry-title"><a>, imagen en primer <img>.
    """
    try:
        resp = requests.get(source["url"], headers=HEADERS, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")

        articles = soup.find_all("article", class_="entry")
        seen = set()
        entries = []

        for art in articles:
            title_el = art.find("h2", class_="entry-title")
            if not title_el:
                continue
            link_el = title_el.find("a", href=True)
            if not link_el:
                continue

            href = link_el["href"]
            title = link_el.get_text(strip=True)
            if not href or len(title) < 15 or href in seen:
                continue
            seen.add(href)

            img_el = art.find("img")
            image_url = None
            if img_el:
                image_url = img_el.get("src") or img_el.get("data-src") or img_el.get("data-lazy-src")
                if image_url and not image_url.startswith("http"):
                    image_url = None

            entries.append({
                "url": href,
                "title": title,
                "summary": "",
                "image_url": image_url,
            })
            if len(entries) >= max_items:
                break

        logger.info(f"Gobierno SDE scraping: {len(entries)} artículos encontrados")
        return entries
    except Exception as e:
        logger.error(f"Gobierno SDE scraping error: {e}")
        return []


def _fetch_by_scraping(source: dict, max_items: int) -> list[dict]:
    """Scrapea la portada del diario para obtener links de artículos recientes."""
    try:
        resp = requests.get(source["url"], headers=HEADERS, timeout=15)
        resp.raise_for_status()
        _fijar_encoding(resp)
        soup = BeautifulSoup(resp.text, "lxml")

        selector = source.get("article_selector", "article a")
        links = soup.select(selector)

        seen = set()
        entries = []
        for link in links:
            href = link.get("href", "")
            if not href:
                continue
            if not href.startswith("http"):
                href = source["url"].rstrip("/") + "/" + href.lstrip("/")
            if href in seen:
                continue
            title = re.sub(r"\s+", " ", link.get_text(" ", strip=True) or link.get("title", "")).strip()
            if len(title) < 15:
                continue  # link de la foto: el del título viene después
            seen.add(href)
            entries.append({"url": href, "title": title, "summary": ""})
            if len(entries) >= max_items:
                break

        logger.info(f"Scraping {source['name']}: {len(entries)} artículos encontrados")
        return entries
    except Exception as e:
        logger.error(f"Scraping error for {source['name']}: {e}")
        return []


def fetch_rss_entries(source: dict, max_items: int = 10) -> list[dict]:
    return fetch_entries(source, max_items)


MIN_ARTICLE_CHARS = 400


def extract_article(url: str, source_name: str, title: str, summary: str,
                    full_text: str = None, image_url: str = None) -> Optional[Article]:
    """
    Extrae el artículo completo.
    Si full_text e image_url ya vienen dados (ej: La Banda API),
    los usa directamente sin hacer scraping adicional.
    Intentos en orden: datos pre-cargados → scraping directo → Jina Reader → summary.
    """
    if full_text and len(full_text.strip()) >= MIN_ARTICLE_CHARS:
        return Article(
            url=url, title=title, summary=summary,
            full_text=full_text.strip(),
            source_name=source_name, image_url=image_url,
        )

    # Intento 1: scraping directo con headers de navegador completos
    extracted_image = image_url
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        _fijar_encoding(resp)
        soup = BeautifulSoup(resp.text, "lxml")

        for tag in soup(["nav", "footer", "script", "style", "aside", "iframe"]):
            tag.decompose()

        texto_util = _extract_text(soup).strip()
        extracted_image = image_url or _extract_image(soup, url)

        if len(texto_util) >= MIN_ARTICLE_CHARS:
            return Article(
                url=url, title=title, summary=summary,
                full_text=texto_util, source_name=source_name,
                image_url=extracted_image,
            )
        logger.warning(f"Scraping directo insuficiente ({len(texto_util)} chars): {url}")
    except Exception as e:
        logger.warning(f"Scraping directo falló ({e}), intentando Jina Reader: {url}")

    # Intento 2: Jina Reader (bypasa 403 y paywalls blandos)
    try:
        jina_resp = requests.get(
            JINA_URL + url,
            headers={"Accept": "text/plain", "User-Agent": HEADERS["User-Agent"]},
            timeout=20,
        )
        jina_resp.raise_for_status()
        texto_jina = jina_resp.text.strip()

        lineas = [l.strip() for l in texto_jina.splitlines() if len(l.strip()) > 40]
        texto_util = "\n".join(lineas)

        if len(texto_util) >= MIN_ARTICLE_CHARS:
            titulo_jina = title
            for linea in texto_jina.splitlines():
                if linea.startswith("# "):
                    titulo_jina = linea[2:].strip()
                    break
            logger.info(f"Jina Reader: extraído {len(texto_util)} chars de {url}")
            return Article(
                url=url,
                title=titulo_jina or title,
                summary=summary,
                full_text=texto_util,
                source_name=source_name,
                image_url=extracted_image,
            )
        logger.warning(f"Jina Reader insuficiente ({len(texto_util)} chars): {url}")
    except Exception as e:
        logger.warning(f"Jina Reader falló: {e}")

    if len((summary or "").strip()) >= MIN_ARTICLE_CHARS:
        return Article(
            url=url, title=title, summary=summary,
            full_text=summary.strip(), source_name=source_name,
            image_url=extracted_image,
        )

    logger.error(f"No se pudo extraer contenido del artículo: {url}")
    return None


def _clean_p(p) -> str:
    raw = p.get_text(separator=" ", strip=True)
    return re.sub(r" {2,}", " ", raw).strip()


def _extract_text(soup: BeautifulSoup) -> str:
    selectors = [
        "article",
        '[class*="article-body"]',
        '[class*="nota-cuerpo"]',
        '[class*="content-text"]',
        '[class*="article-content"]',
        "main",
    ]
    for selector in selectors:
        container = soup.select_one(selector)
        if container:
            paragraphs = container.find_all("p")
            parts = [_clean_p(p) for p in paragraphs if len(_clean_p(p)) > 40]
            text = "\n".join(parts)
            if len(text) > 200:
                return text

    paragraphs = soup.find_all("p")
    return "\n".join(_clean_p(p) for p in paragraphs if len(_clean_p(p)) > 40)


def _extract_image(soup: BeautifulSoup, base_url: str) -> Optional[str]:
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        return og_img["content"]

    for img in soup.find_all("img"):
        src = img.get("src", "")
        if src and any(ext in src.lower() for ext in [".jpg", ".jpeg", ".png", ".webp"]):
            if src.startswith("http"):
                return src
    return None
