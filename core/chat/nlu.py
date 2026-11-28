"""
Comprensión de lenguaje natural en español para los asistentes (reglas, sin modelo externo).

Extrae del texto (escrito o transcrito de voz):
  · intención (confirmar, cancelar, ayuda, kpi, registrar, leer código, buscar lote, filtrar, buscar),
  · códigos (lotes, seriales, ITF-14 aunque vengan con espacios, QR/URL, documentos OC/PED/DSP/…),
  · rango de fechas (hoy, ayer, esta semana, mes pasado, últimos N días, nombre de mes),
  · pares variable = valor (pH 3,9 · temperatura 24 · brix 18 · humedad 78 …),
  · cantidades con unidad (1500 kg, 48 botellas),
  · estados del dominio por sinónimo.

Es deliberadamente predecible: si no entiende, lo dice y sugiere ejemplos. Se puede sustituir por
un modelo de lenguaje en el futuro sin cambiar los bots (misma interfaz `analizar`).
"""
import calendar
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.utils import timezone

MESES = {m: i for i, m in enumerate(
    ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre",
     "diciembre"], start=1)}
MESES["setiembre"] = 9

NUMEROS_PALABRA = {"cero": 0, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7,
                   "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "quince": 15, "veinte": 20,
                   "veinticuatro": 24, "treinta": 30, "cuarenta": 40, "cincuenta": 50, "cien": 100}

VARIABLES = {  # sinónimo normalizado → clave de lectura de proceso / inspección
    "ph": "PH", "temperatura de vapor": "TVAP", "vapor": "TVAP", "temperatura": "TEMP", "temp": "TEMP",
    "brix": "BRIX", "grados brix": "BRIX", "densidad": "DENS", "grado alcoholico": "ABV", "abv": "ABV",
    "alcohol": "ABV", "humedad": "HUM", "nivel": "NIVEL", "presion": "PRES", "impurezas": "IMPUREZAS",
    "materia seca": "MATERIA_SECA",
}

INTENCIONES = [
    ("confirmar", r"^(si|sí|confirmo|confirmar|confirma|dale|correcto|ok|hazlo|adelante)\b"),
    ("cancelar", r"^(no|cancela|cancelar|anula|olvidalo|detente)\b"),
    ("ayuda", r"\b(ayuda|que puedes|que sabes|opciones|como te uso|ejemplos)\b"),
    ("registrar", r"\b(registra|registrar|registre|anota|anotar|dicta|dictar|apunta|conteo|contar|conte|"
                  r"recepcion de|recibir|recibi|escanea|escanear|entregado|entrega completa|reclamo de|novedad)\b"),
    ("kpi", r"\b(indicador|indicadores|kpi|kpis|como vamos|resumen|cumplimiento|rendimiento|rotacion|margen|"
            r"a tiempo|tiempo de ciclo|costo por|cuanto vendimos|ventas del|balance)\b"),
    ("leer_codigo", r"\b(lee|leer|lectura del codigo|escaneo del|que es el codigo|codigo qr|itf|itf-14|qr)\b"),
    ("buscar_lote", r"\blotes?\b"),
    ("filtrar", r"\b(muestra|mostrar|muestrame|lista|listar|filtra|filtrar|cuales|ver|dame|pendientes|"
                r"abiertas|abiertos|todas|todos|solo)\b"),
]


def normalizar(texto):
    t = unicodedata.normalize("NFD", (texto or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", t).strip()


def _voz_a_numeros(t):
    """'tres punto nueve' → '3.9'; '3 coma 9' → '3.9'."""
    for palabra, n in NUMEROS_PALABRA.items():
        t = re.sub(rf"\b{palabra}\b", str(n), t)
    return re.sub(r"(\d+)\s*(?:punto|coma|,)\s*(\d+)", r"\1.\2", t)


@dataclass
class Analisis:
    original: str
    texto: str
    intencion: str = "buscar"
    codigos: list = field(default_factory=list)
    desde: datetime = None
    hasta: datetime = None
    rango_texto: str = ""
    variables: dict = field(default_factory=dict)
    cantidades: list = field(default_factory=list)
    numeros: list = field(default_factory=list)
    palabras: list = field(default_factory=list)

    def tiene(self, *palabras):
        return any(re.search(rf"\b{re.escape(p)}", self.texto) for p in palabras)


RE_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
RE_CODIGO = re.compile(r"\b[A-Za-z]{2,4}(?:-[A-Za-z0-9]{1,6}){1,5}\b")
RE_DIGITOS = re.compile(r"(?<![\d.])(\d[\d ]{11,20}\d)(?![\d.])")
RE_UBICACION = re.compile(r"\bZONA-[A-Z-]+-R\d{2}-N\d-P\d{2}\b", re.I)
RE_CANTIDAD = re.compile(r"(\d+(?:\.\d+)?)\s*(kg|kilos?|kilogramos?|l\b|litros?|botellas?|bot\b|unidades?|und\b|"
                         r"sacos?|cajas?)")


def extraer_codigos(original):
    codigos = []
    for m in RE_UUID.finditer(original):
        codigos.append(m.group(0))
    sin_uuid = RE_UUID.sub(" ", original)
    for m in RE_UBICACION.finditer(sin_uuid):
        codigos.append(m.group(0).upper())
    sin_ub = RE_UBICACION.sub(" ", sin_uuid)
    for m in RE_CODIGO.finditer(sin_ub):
        c = m.group(0)
        if any(ch.isdigit() for ch in c):
            codigos.append(c.upper())
    for m in RE_DIGITOS.finditer(sin_ub):
        d = m.group(1).replace(" ", "")
        if len(d) in (13, 14):
            codigos.append(d)
    vistos, unicos = set(), []
    for c in codigos:
        if c not in vistos:
            vistos.add(c)
            unicos.append(c)
    return unicos


def extraer_rango(t):
    ahora = timezone.localtime()
    hoy = ahora.date()
    tz = timezone.get_current_timezone()

    def dia(d, fin=False):
        return timezone.make_aware(datetime.combine(d, time.max if fin else time.min), tz)

    m = re.search(r"ultim[oa]s? (\d+) dias", t)
    if m:
        return dia(hoy - timedelta(days=int(m.group(1)))), dia(hoy, True), f"últimos {m.group(1)} días"
    if re.search(r"\bhoy\b", t):
        return dia(hoy), dia(hoy, True), "hoy"
    if re.search(r"\bayer\b", t):
        return dia(hoy - timedelta(days=1)), dia(hoy - timedelta(days=1), True), "ayer"
    if "semana pasada" in t:
        ini = hoy - timedelta(days=hoy.weekday() + 7)
        return dia(ini), dia(ini + timedelta(days=6), True), "la semana pasada"
    if re.search(r"\besta semana\b", t):
        return dia(hoy - timedelta(days=hoy.weekday())), dia(hoy, True), "esta semana"
    if "mes pasado" in t:
        fin = hoy.replace(day=1) - timedelta(days=1)
        return dia(fin.replace(day=1)), dia(fin, True), "el mes pasado"
    if re.search(r"\beste mes\b", t):
        return dia(hoy.replace(day=1)), dia(hoy, True), "este mes"
    for nombre, n in MESES.items():
        if re.search(rf"\b{nombre}\b", t):
            anio = hoy.year if n <= hoy.month else hoy.year - 1
            ultimo = calendar.monthrange(anio, n)[1]
            return dia(datetime(anio, n, 1).date()), dia(datetime(anio, n, ultimo).date(), True), f"{nombre} de {anio}"
    return None, None, ""


def extraer_variables(t):
    variables = {}
    for sinonimo in sorted(VARIABLES, key=len, reverse=True):
        m = re.search(rf"\b{sinonimo}\b(?:\s+(?:de|en|a|es|igual a|=|:))?\s*(-?\d+(?:\.\d+)?)", t)
        if m and VARIABLES[sinonimo] not in variables:
            variables[VARIABLES[sinonimo]] = Decimal(m.group(1))
            t = t[:m.start()] + " " + t[m.end():]
    return variables


def _unidad(u):
    u = u.lower()
    if u.startswith("k"):
        return "kg"
    if u.startswith("l"):
        return "L"
    if u.startswith("bot"):
        return "bot"
    if u.startswith("caj"):
        return "caja"
    if u.startswith("sac"):
        return "saco"
    return "und"


def analizar(texto):
    original = (texto or "").strip()
    t = _voz_a_numeros(normalizar(original))
    a = Analisis(original=original, texto=t)
    a.codigos = extraer_codigos(original)
    a.desde, a.hasta, a.rango_texto = extraer_rango(t)
    sin_codigos = t
    for c in a.codigos:
        sin_codigos = sin_codigos.replace(normalizar(c), " ")
    a.variables = extraer_variables(sin_codigos)
    a.cantidades = [(Decimal(m.group(1)), _unidad(m.group(2))) for m in RE_CANTIDAD.finditer(sin_codigos)]
    try:
        a.numeros = [Decimal(n) for n in re.findall(r"(?<![\w.-])(\d+(?:\.\d+)?)(?![\w-])", sin_codigos)]
    except InvalidOperation:
        a.numeros = []
    a.palabras = [w for w in re.findall(r"[a-zñ]{4,}", sin_codigos)]
    for nombre, patron in INTENCIONES:
        if re.search(patron, t):
            a.intencion = nombre
            break
    if a.intencion in ("buscar", "filtrar") and a.codigos and not a.tiene("lista", "muestra", "pendiente"):
        a.intencion = "leer_codigo"
    return a


def coincide_nombre(texto_normalizado, nombre, minimo=4):
    """True si alguna palabra significativa del nombre aparece en el texto."""
    ignorar = {"de", "del", "la", "las", "los", "para", "con", "upec", "planta", "unidad", "comercial"}
    palabras = [w for w in re.findall(r"[a-z0-9]+", normalizar(nombre)) if len(w) >= minimo and w not in ignorar]
    return any(re.search(rf"\b{re.escape(w)}", texto_normalizado) for w in palabras)
