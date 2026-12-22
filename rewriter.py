import json
import logging
import requests
from io import BytesIO
from PIL import Image
from dotenv import dotenv_values

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

_client = None


def _get_client():
    global _client
    if _client is None:
        import os
        key = os.getenv("GEMINI_API_KEY") or dotenv_values(".env").get("GEMINI_API_KEY")
        _client = genai.Client(api_key=key)
    return _client


MODEL = "gemini-2.5-flash"

# Resultado vacío que main.py interpreta como "no publicar"
_RESULTADO_NO_PUBLICABLE = {
    "es_publicable": False,
    "title": "",
    "body_html": "",
    "instagram_caption": "",
    "whatsapp_text": "",
    "categoria": "",
    "region": "Argentina",
    "ig_relevancia": 1,
}


def check_watermark(image_url: str) -> bool:
    """
    Usa Gemini Vision para detectar si una imagen tiene marca de agua.
    Retorna True si tiene marca de agua, False si esta limpia.
    """
    try:
        resp = requests.get(image_url, timeout=10)
        resp.raise_for_status()
        img = Image.open(BytesIO(resp.content))

        response = _get_client().models.generate_content(
            model=MODEL,
            contents=[
                img,
                "Does this image have a visible watermark from a news agency or media outlet? Answer only YES or NO."
            ],
        )
        answer = response.text.strip().upper()
        has_watermark = answer.startswith("YES")
        if has_watermark:
            logger.info(f"Marca de agua detectada en: {image_url}")
        return has_watermark
    except Exception as e:
        # En caso de error (ej: cuota Gemini agotada) conservamos la imagen.
        # El filtro por URL (_url_parece_logo) ya descartó los casos obvios antes de llegar acá.
        logger.warning(f"No se pudo verificar marca de agua — imagen conservada: {e}")
        return False


def rewrite_article(title: str, original_text: str, source_name: str, sin_citar: bool = False) -> dict:
    """
    Evalua si el articulo es publicable y, de serlo, lo reescribe con Gemini.

    Retorna dict con 'es_publicable' (bool).
    Si es False, no se publica en ningun canal.
    Con sin_citar=True la nota sale como propia, sin nombrar al medio de origen.
    """
    regla_sin_citar = (
        "\nREGLA OBLIGATORIA: es una nota propia de Ahora Noticias. NO nombres a "
        f"{source_name} como fuente ni a ningun otro medio, y no incluyas enlaces. Las declaraciones "
        "se atribuyen solo a quien las dijo, nunca como dichas a Ahora Noticias. No agregues datos "
        "que no esten en el texto original.\n"
    ) if sin_citar else ""
    prompt = f"""Sos redactor de un medio de noticias argentino llamado Ahora Noticias, con sede en Santiago del Estero.

INSTRUCCION IMPORTANTE: Primero evalua si el texto fuente tiene suficiente contenido para escribir una nota periodistica completa. Devuelve es_publicable=false (y los otros campos en blanco) si el texto:
1) Esta cortado o termina abruptamente sin punto final
2) Es solo una lista de numeros (sorteos, resultados sin editorial)
3) Tiene indicios de paywall ("suscribite para leer", "contenido exclusivo")
4) Tiene menos de 4 parrafos reales de informacion periodistica
5) Es publicidad, spam o sin valor noticioso
6) Es irrelevante para audiencia argentina (loterias de Mexico, sorteos extranjeros)

NOTA: El texto puede comenzar con metadata de navegacion web (links, menus). Ignoralos y evalua solo el contenido periodistico real.

CRITERIOS DE RELEVANCIA (ig_relevancia):
- NOTICIAS NACIONALES IMPORTANTES (politica nacional, economia, dolar, inflacion, elecciones, escandalo politico, desastres, crimen organizado, deportes de alto impacto como Mundial o Copa America): SIEMPRE 8-10 puntos. NUNCA se deben descartar.
- NOTICIAS DE SANTIAGO DEL ESTERO o LA BANDA (municipio, obras, eventos, cultura local): 5-8 puntos segun impacto.
- NOTICIAS INTERNACIONALES relevantes para Argentina (acuerdos FMI, Trump, vecinos): 6-8 puntos.
- Contenido menor o muy local sin impacto general: 3-5 puntos.

Si SI es publicable, reescribi completamente la noticia de {source_name} con tus propias palabras, en espanol rioplatense, de forma clara y profesional. NO copies frases textuales del original.
{regla_sin_citar}
Campos a completar si es_publicable=true:
- titulo: titulo nuevo, atractivo y original
- cuerpo_html: cuerpo completo en HTML con parrafos <p>, minimo 4 parrafos
- caption_instagram: caption de Instagram. REGLAS: (1) Primera linea = GOLPE EMOCIONAL antes del "ver mas": dato duro, cifra concreta, nombre propio + hecho. Tiene que generar reaccion visceral — dolor, indignacion, orgullo, sorpresa. Sin rodeos. (2) 2-4 oraciones con los datos mas importantes de la nota, tono directo como habla un santiagueno. (3) Termina SIEMPRE con pregunta al lector: "¿Vos que opinas?", "¿Lo sabias?", "¿Que hace falta para que cambie esto?". (4) Maximo 5 hashtags relevantes al final. (5) NO usar frases como "Te contamos", "Enterate", "La noticia de hoy", "En nuestro portal".
- caption_facebook: caption para Facebook. REGLAS ESTRICTAS: (1) Primera linea OBLIGATORIA = gancho EMOCIONAL puro: usa dato impactante, cifra, nombre propio, verbo fuerte — genera indignacion, tristeza, sorpresa o esperanza. EVITA frases debiles como "Te contamos" o "Enterate". EJEMPLOS buenos: "Tenia 3 años y no llego a tiempo." / "El gobierno le corto la beca a 50.000 jovenes." / "Kicillof le planto cara a Milei en plena Casa Rosada." (2) 2-3 oraciones desarrollando el hecho con dato concreto. (3) Cierra con pregunta que invite a comentar o compartir. (4) Sin hashtags. (5) Maximo 450 caracteres en total.
- texto_whatsapp: texto corto maximo 500 caracteres
- categoria: UNA de estas: Politica, Economia, Salud, Medio Ambiente, Tecnologia, Sociedad, Seguridad, Deportes, Cultura. O nombre del pais si es internacional.
- tags: lista de 3 a 5 palabras clave o frases cortas (maximo 3 palabras cada una) que representen los temas mas importantes de la nota. Deben ser terminos concretos: nombres propios, lugares, conceptos, instituciones. Ejemplo: ["Javier Milei", "presupuesto 2025", "ajuste fiscal", "Argentina"]. NUNCA incluir el nombre del medio fuente.
- region: exactamente "Argentina", "Latinoamerica" o "Internacional"
- ig_relevancia: puntaje 1-10 para audiencia argentina. 10=maximo impacto. 7-9=importante. 4-6=moderado. 1-3=irrelevante.
- es_catastrofe: true SOLO si region es "Internacional" o "Latinoamerica" Y el hecho es una catastrofe de impacto excepcional: desastre climatico (terremoto, inundacion masiva, incendio forestal a escala nacional, tsunami, huracan devastador), crisis financiera sistemica (default de un pais, colapso bancario, crash de mercados), crisis humanitaria grave (guerra con miles de desplazados, hambruna, pandemia), o evento con consecuencias directas para Argentina. Para noticias argentinas o internacionales rutinarias, siempre false.

TITULO ORIGINAL: {title}

TEXTO ORIGINAL:
{original_text[:12000]}"""

    try:
        response = _get_client().models.generate_content(
            model=MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema={
                    "type": "object",
                    "properties": {
                        "es_publicable": {"type": "boolean"},
                        "titulo": {"type": "string"},
                        "cuerpo_html": {"type": "string"},
                        "caption_instagram": {"type": "string"},
                        "caption_facebook": {"type": "string"},
                        "texto_whatsapp": {"type": "string"},
                        "categoria": {"type": "string"},
                        "tags": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "region": {
                            "type": "string",
                            "enum": ["Argentina", "Latinoamerica", "Internacional"],
                        },
                        "ig_relevancia": {"type": "integer"},
                        "es_catastrofe": {"type": "boolean"},
                    },
                    "required": ["es_publicable"],
                },
                temperature=0.7,
            ),
        )

        data = json.loads(response.text)
        es_publicable = bool(data.get("es_publicable", False))

        if not es_publicable:
            logger.info(f"  [GEMINI] Contenido NO publicable: {title[:70]}")
            return _RESULTADO_NO_PUBLICABLE

        titulo = data.get("titulo", "").strip()
        cuerpo = data.get("cuerpo_html", "").strip()
        if not titulo or not cuerpo:
            logger.warning(f"  [GEMINI] Respuesta incompleta — descartando: {title[:70]}")
            return _RESULTADO_NO_PUBLICABLE

        raw_tags = data.get("tags", [])
        tags = [t.strip() for t in raw_tags if isinstance(t, str) and t.strip()][:5]

        return {
            "es_publicable": True,
            "title": titulo,
            "body_html": cuerpo,
            "instagram_caption": data.get("caption_instagram", ""),
            "facebook_caption": data.get("caption_facebook", ""),
            "whatsapp_text": data.get("texto_whatsapp", ""),
            "categoria": data.get("categoria", "").strip(),
            "tags": tags,
            "region": data.get("region", "Argentina").strip(),
            "ig_relevancia": int(data.get("ig_relevancia", 5)),
            "es_catastrofe": bool(data.get("es_catastrofe", False)),
        }

    except Exception as e:
        # Fallback NUNCA publica contenido crudo — siempre descarta.
        # Errores de la API (503 sobrecarga, 429 cuota, timeouts) son temporales:
        # se marcan para que main.py NO dé la nota por vista y la reintente.
        logger.error(f"Rewriter error para '{title[:60]}': {e}")
        return {**_RESULTADO_NO_PUBLICABLE, "error_temporal": True}


# ════════════════════════════════════════════════════════════════════════════
# FÚTBOL ARGENTINO — nota propia a partir de varios medios (acuerdo AFA)
# ════════════════════════════════════════════════════════════════════════════

def rewrite_futbol(fuentes: list[dict]) -> dict:
    """
    fuentes: [{"source", "url", "title", "text"}, ...] — notas de distintos medios
    sobre el mismo hecho. Devuelve una nota original que cruza los datos y cita
    a cada medio, o es_publicable=False si no es fútbol argentino o no alcanza.
    """
    nombres = ", ".join(f["source"] for f in fuentes)
    bloques = "\n\n".join(
        f"=== MEDIO {i}: {f['source']} ===\nTITULO: {f['title']}\nTEXTO:\n{f['text'][:7000]}"
        for i, f in enumerate(fuentes, 1)
    )
    prompt = f"""Sos redactor de la seccion Futbol de Ahora Noticias, diario argentino con sede en Santiago del Estero. Tus notas tambien las toma la AFA, asi que tienen que ser precisas, neutrales con todos los clubes y bien escritas.

Abajo hay {len(fuentes)} nota(s) de distintos medios sobre el mismo hecho. Usalas solo como material de consulta.

1) Decidi si es publicable. es_publicable=false si:
   - NO es sobre futbol argentino. SI cuenta: Liga Profesional, Primera Nacional y todo el ascenso, Torneo Federal y ligas regionales, futbol femenino, Copa Argentina, clubes argentinos en copas internacionales, Seleccion Argentina de todas las categorias, AFA, y futbolistas o tecnicos argentinos en el exterior. NO cuenta: otros deportes, ligas extranjeras sin protagonista argentino.
   - Es publicidad, apuestas, una lista de resultados sin contexto, o el texto esta cortado o detras de paywall.
   - No hay informacion suficiente para una nota de al menos 4 parrafos.

2) Si es publicable, escribi UNA nota original:
   - Redactada de cero con tus palabras, en espanol rioplatense, sin copiar frases de los medios.
   - Cruza los datos de todos los textos. Si uno aporta un dato que otro no, sumalo. Si se contradicen, usa el dato mas firme o aclara que todavia no esta confirmado.
   - Es una nota PROPIA de Ahora Noticias: NO nombres ni cites a los medios de los que salio la informacion (nada de "segun Ole", "informo TyC Sports", "de acuerdo con Infobae") y no pongas lista de fuentes.
   - Las declaraciones se atribuyen solo a quien las dijo y donde las dijo sin nombrar al medio ("dijo en conferencia de prensa", "declaro en una entrevista", "publico en sus redes"). NUNCA des a entender que las dijo a Ahora Noticias ni inventes una entrevista propia. Los comunicados oficiales de la Liga o los clubes se pueden nombrar como tales.
   - AFA: Ahora Noticias tiene un acuerdo con la AFA e informa en su app. Cuando el dato venga de un comunicado o anuncio oficial de la AFA, redactalo como informacion que la AFA le brindo a Ahora Noticias ("la AFA informo a Ahora Noticias que..."). Esto vale solo para anuncios oficiales de la AFA, no para declaraciones de dirigentes o jugadores en otros medios.
   - Agrega contexto que este EN LOS TEXTOS (posicion en la tabla, proximo partido, antecedentes). NUNCA inventes resultados, fechas, cifras, declaraciones ni nombres que no aparezcan en los textos.
   - Titulo informativo y atractivo, sin clickbait ni signos de exclamacion. Maximo 110 caracteres.
   - Bajada de una oracion con el dato principal.
   - Cuerpo en HTML: 5 a 8 parrafos <p>, se permite un <h2> intermedio. Sin enlaces.
   - Si la nota menciona un club de Santiago del Estero (Central Cordoba, Mitre, Guemes, Sarmiento de La Banda), destacalo.
   - tags: 3 a 5 (jugadores, tecnicos, torneo, estadio). NO incluyas nombres de medios ni la palabra Futbol.
   - relevancia: 1-10 para el publico futbolero argentino (Seleccion, Boca, River, finales y clasicos: 8-10; Liga Profesional: 6-8; ascenso y regional: 4-7).

{bloques}"""

    try:
        response = _get_client().models.generate_content(
            model=MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema={
                    "type": "object",
                    "properties": {
                        "es_publicable": {"type": "boolean"},
                        "titulo": {"type": "string"},
                        "bajada": {"type": "string"},
                        "cuerpo_html": {"type": "string"},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "relevancia": {"type": "integer"},
                    },
                    "required": ["es_publicable"],
                },
                temperature=0.6,
            ),
        )
        data = json.loads(response.text)
        if not data.get("es_publicable"):
            return {"es_publicable": False}
        titulo = (data.get("titulo") or "").strip()
        cuerpo = (data.get("cuerpo_html") or "").strip()
        bajada = (data.get("bajada") or "").strip()
        if not titulo or len(cuerpo) < 600:
            return {"es_publicable": False}
        if bajada:
            cuerpo = f"<p><strong>{bajada}</strong></p>\n{cuerpo}"
        tags = [t.strip() for t in data.get("tags", []) if isinstance(t, str) and t.strip()][:5]
        return {
            "es_publicable": True,
            "title": titulo,
            "bajada": bajada,
            "body_html": cuerpo,
            "tags": tags,
            "relevancia": int(data.get("relevancia", 5) or 5),
        }
    except Exception as e:
        logger.error(f"rewrite_futbol error ({nombres}): {e}")
        return {"es_publicable": False, "error_temporal": True}
