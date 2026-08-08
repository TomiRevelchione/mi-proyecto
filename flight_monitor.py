#!/usr/bin/env python3
"""Monitor diario de precios de vuelos (Buenos Aires -> Roma -> Tokio, abril 2027).

Consulta SerpApi (motor google_flights) para las rutas configuradas, guarda un
historico en prices.json y manda un resumen por mail. Solo usa la libreria
estandar de Python (sin requests, sin pandas).

Uso:
    python flight_monitor.py                    # corrida real, manda el mail
    python flight_monitor.py --dry-run           # usa fixtures/, no gasta cuota de SerpApi
    python flight_monitor.py --no-mail           # no envia mail, escribe el HTML a un archivo
    python flight_monitor.py --dry-run --no-mail # combinacion tipica para iterar el diseño del mail
"""

from __future__ import annotations

import argparse
import json
import os
import smtplib
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

# ============================================================================
# CONFIGURACION — todo lo que se puede querer tocar vive en este bloque.
# ============================================================================

DIRECTORIO_BASE = Path(__file__).resolve().parent

# --- Secrets, SOLO por variable de entorno (nunca hardcodeados) ---
SERPAPI_KEY = os.environ.get("SERPAPI_KEY", "")
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
MAIL_TO = os.environ.get("MAIL_TO", "")

# --- Parametros de busqueda ---
SERPAPI_URL = "https://serpapi.com/search.json"
ADULTOS = 2
MONEDA = "USD"
# hl=en es a proposito: el heuristico de equipaje (mas abajo) busca texto en
# ingles dentro de "extensions". Si se cambia el idioma hay que actualizar
# PALABRAS_CLAVE_SIN_VALIJA a juego.
IDIOMA_RESULTADOS = "en"

# --- Ambiguedad de la API: el "price" que devuelve SerpApi para adults=2 ---
# La documentacion de SerpApi NO aclara si "price" ya es el total para todos
# los pasajeros o el precio por pasajero. Por eso este flag es explicito y
# hay que verificarlo una vez a mano contra google.com/flights antes de
# confiar en los numeros (ver seccion "Verificacion del precio" en el README).
# True  -> se asume que "price" ya es el total para ADULTOS pasajeros.
# False -> se asume que "price" es por pasajero y se multiplica por ADULTOS.
PRECIO_YA_ES_TOTAL_PARA_TODOS_LOS_PASAJEROS = True

# --- Umbral para el asunto del mail ---
UMBRAL_BAJA_PORCENTAJE = 3.0  # % de baja vs. el dia anterior para el prefijo "bajo"

# --- Filtros de calidad de vuelo (no negociables, se aplican ANTES del precio) ---
# El objetivo es el vuelo mas barato pero no cualquier cosa. Se aplican por
# separado a cada tramo (ida y vuelta se evaluan cada uno como "un vuelo"):
# una vuelta con 2 escalas no se compensa con una ida directa.
MAX_ESCALAS_POR_TRAMO = 1
MAX_DURACION_HORAS_POR_TRAMO = 25  # vuelo + escala incluida, NO tiempo en destino
MAX_ESPERA_ESCALA_HORAS = 3  # tiempo maximo de espera EN cada escala individual

# --- Equipaje despachado ---
# SerpApi/google_flights NO tiene un filtro de valija despachada (el parametro
# "bags" es de equipaje de mano). Existe un campo baggage_prices con precios
# reales, pero requiere una TERCERA consulta pasando booking_token — eso ya
# no se hace (ver README, seccion de presupuesto): con el flujo de ida+vuelta
# de mas abajo ya estamos en 2 consultas por ruta, una tercera lo llevaria a
# 3x el consumo de cuota.
#
# En su lugar: se descartan las opciones cuyo campo "extensions" avisa
# explicitamente que la valija tiene costo aparte (tarifas Basic/Light), y
# sobre la opcion mas barata que queda se suma un recargo estimado y
# configurable por ruta. El mail siempre aclara que el numero es estimado.
# El heuristico se aplica por separado a ida y a vuelta, porque Google puede
# marcar cada tramo distinto (ej. "Bag and fare conditions depend on the
# return flight").
PALABRAS_CLAVE_SIN_VALIJA = [
    "checked baggage for a fee",
    "checked bag for a fee",
    "basic economy",
    "light fare",
    "no checked bag",
]

ARCHIVO_HISTORICO = DIRECTORIO_BASE / "prices.json"

# --- Rutas a monitorear ---
# Para agregar un hub nuevo (MAD, IST, DOH, etc.) alcanza con sumar otro dict
# a esta lista con su propio "codigo" (debe ser unico) y, si se quiere probar
# sin gastar cuota, un fixture en fixtures/. Cada ruta nueva son ~30 consultas
# mensuales extra (ver README, seccion de presupuesto de consultas).
RUTAS = [
    {
        "codigo": "A",
        "nombre": "Buenos Aires (EZE) - Roma (FCO)",
        "origen": "EZE",
        "destino": "FCO",
        "ida": "2027-04-10",
        "vuelta": "2027-04-25",
        "suplemento_valija": 120,  # USD, total para 2 pax. Ajustar segun aerolinea tipica de la ruta.
        "fixture": DIRECTORIO_BASE / "fixtures" / "route_a.json",
        "fixture_vuelta": DIRECTORIO_BASE / "fixtures" / "route_a_vuelta.json",
    },
    {
        "codigo": "B",
        "nombre": "Roma (FCO) - Tokio (NRT/HND)",
        "origen": "FCO",
        # "TYO" (codigo metropolitano) no devolvia resultados via SerpApi aunque
        # el mismo buscador SI trae resultados en el sitio de Google Flights:
        # la doc de SerpApi solo confirma explicitamente codigos de aeropuerto
        # individuales separados por coma para arrival_id/departure_id, no
        # codigos de ciudad/metro. Por eso se listan los dos aeropuertos de
        # Tokio a mano en vez de depender de "TYO".
        "destino": "NRT,HND",
        "ida": "2027-04-12",
        "vuelta": "2027-04-24",
        "suplemento_valija": 140,  # USD, total para 2 pax.
        "fixture": DIRECTORIO_BASE / "fixtures" / "route_b.json",
        "fixture_vuelta": DIRECTORIO_BASE / "fixtures" / "route_b_vuelta.json",
    },
    # --- Hubs alternativos para comparar (descomentar para activar) ---
    # {
    #     "codigo": "B_MAD",
    #     "nombre": "Madrid (MAD) - Tokio (NRT/HND)",
    #     "origen": "MAD",
    #     "destino": "NRT,HND",
    #     "ida": "2027-04-12",
    #     "vuelta": "2027-04-24",
    #     "suplemento_valija": 140,
    #     "fixture": DIRECTORIO_BASE / "fixtures" / "route_b.json",
    #     "fixture_vuelta": DIRECTORIO_BASE / "fixtures" / "route_b_vuelta.json",
    # },
    # {
    #     "codigo": "B_IST",
    #     "nombre": "Estambul (IST) - Tokio (NRT/HND)",
    #     "origen": "IST",
    #     "destino": "NRT,HND",
    #     "ida": "2027-04-12",
    #     "vuelta": "2027-04-24",
    #     "suplemento_valija": 140,
    #     "fixture": DIRECTORIO_BASE / "fixtures" / "route_b.json",
    #     "fixture_vuelta": DIRECTORIO_BASE / "fixtures" / "route_b_vuelta.json",
    # },
    # {
    #     "codigo": "B_DOH",
    #     "nombre": "Doha (DOH) - Tokio (NRT/HND)",
    #     "origen": "DOH",
    #     "destino": "NRT,HND",
    #     "ida": "2027-04-12",
    #     "vuelta": "2027-04-24",
    #     "suplemento_valija": 140,
    #     "fixture": DIRECTORIO_BASE / "fixtures" / "route_b.json",
    #     "fixture_vuelta": DIRECTORIO_BASE / "fixtures" / "route_b_vuelta.json",
    # },
]

PRICE_LEVEL_ES = {
    "low": "barato",
    "typical": "normal",
    "high": "caro",
}


# ============================================================================
# LLAMADAS A LA API / FIXTURES
# ============================================================================

def construir_parametros(ruta: dict, departure_token: str | None = None) -> dict:
    params = {
        "engine": "google_flights",
        "api_key": SERPAPI_KEY,
        "departure_id": ruta["origen"],
        "arrival_id": ruta["destino"],
        "outbound_date": ruta["ida"],
        "return_date": ruta["vuelta"],
        "type": "1",  # round trip
        "adults": str(ADULTOS),
        "currency": MONEDA,
        "hl": IDIOMA_RESULTADOS,
        "deep_search": "true",
    }
    if departure_token:
        # Round trip en google_flights se pide en 2 pasos: esta primera
        # llamada (sin token) solo trae el tramo de ida. Para el tramo de
        # vuelta hay que repetir la misma busqueda agregando el
        # departure_token de la opcion de ida elegida (ver procesar_ruta).
        # Eso duplica el consumo de cuota por ruta (ver README).
        params["departure_token"] = departure_token
    return params


def llamar_serpapi(params: dict) -> dict:
    url = f"{SERPAPI_URL}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as respuesta:
            return json.loads(respuesta.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        cuerpo = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"SerpApi devolvio HTTP {exc.code}: {cuerpo[:300]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"No se pudo conectar a SerpApi: {exc.reason}") from exc


def cargar_fixture(path: Path) -> dict:
    path = Path(path)
    if not path.exists():
        raise RuntimeError(f"No existe el fixture {path} para dry-run")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def obtener_respuesta_ida(ruta: dict, dry_run: bool) -> dict:
    if dry_run:
        return cargar_fixture(ruta["fixture"])
    if not SERPAPI_KEY:
        raise RuntimeError("Falta la variable de entorno SERPAPI_KEY")
    return llamar_serpapi(construir_parametros(ruta))


def obtener_respuesta_vuelta(ruta: dict, departure_token: str, dry_run: bool) -> dict:
    if dry_run:
        return cargar_fixture(ruta["fixture_vuelta"])
    if not SERPAPI_KEY:
        raise RuntimeError("Falta la variable de entorno SERPAPI_KEY")
    return llamar_serpapi(construir_parametros(ruta, departure_token=departure_token))


# ============================================================================
# LOGICA DE NEGOCIO: elegir vuelo, precio, equipaje
# ============================================================================

def es_tarifa_sin_valija(extensions: list) -> bool:
    texto = " ".join(str(e) for e in extensions).lower()
    return any(palabra in texto for palabra in PALABRAS_CLAVE_SIN_VALIJA)


def cantidad_escalas(opcion: dict) -> int:
    return max(len(opcion.get("flights", [])) - 1, 0)


def cumple_filtros_de_calidad(opcion: dict) -> bool:
    limite_min = MAX_DURACION_HORAS_POR_TRAMO * 60
    limite_espera_min = MAX_ESPERA_ESCALA_HORAS * 60
    if cantidad_escalas(opcion) > MAX_ESCALAS_POR_TRAMO:
        return False
    if opcion.get("total_duration", 0) > limite_min:
        return False
    if any(l.get("duration", 0) > limite_espera_min for l in opcion.get("layovers", [])):
        return False
    return True


def elegir_mejor_opcion(respuesta: dict) -> tuple[dict, str]:
    """Devuelve (opcion_elegida, metodo_valija). Lanza RuntimeError si no hay datos."""
    if "error" in respuesta:
        raise RuntimeError(respuesta["error"])

    opciones = list(respuesta.get("best_flights", [])) + list(respuesta.get("other_flights", []))
    if not opciones:
        raise RuntimeError("Google no devolvio vuelos para esta ruta/fecha (probablemente la malla todavia no esta cargada)")

    aceptables = [o for o in opciones if cumple_filtros_de_calidad(o)]
    if not aceptables:
        raise RuntimeError(
            f"Google devolvio {len(opciones)} opcion(es) pero ninguna cumple el limite de "
            f"{MAX_ESCALAS_POR_TRAMO} escala(s), {MAX_DURACION_HORAS_POR_TRAMO}h por tramo y "
            f"{MAX_ESPERA_ESCALA_HORAS}h de espera maxima en cada escala"
        )

    con_valija_probable = [o for o in aceptables if not es_tarifa_sin_valija(o.get("extensions", []))]

    if con_valija_probable:
        elegido = min(con_valija_probable, key=lambda o: o["price"])
        metodo = (
            "Estimado: se descartaron tarifas marcadas como Basic/Light por Google Flights; "
            "sobre la mas barata restante se sumo un suplemento configurable porque Google no "
            "confirma de forma positiva que la valija este incluida."
        )
    else:
        elegido = min(aceptables, key=lambda o: o["price"])
        metodo = (
            "Sin confirmar: TODAS las opciones que cumplen el limite de escalas/duracion aparecen "
            "marcadas como tarifa basica/sin valija. Se muestra la mas barata igual, con el "
            "suplemento sumado, pero conviene revisar manualmente antes de comprar."
        )
    return elegido, metodo


def calcular_precios(ruta: dict, elegido: dict) -> tuple[float, float, float]:
    precio_crudo = float(elegido["price"])
    if PRECIO_YA_ES_TOTAL_PARA_TODOS_LOS_PASAJEROS:
        precio_base_total = precio_crudo
    else:
        precio_base_total = precio_crudo * ADULTOS
    recargo = float(ruta["suplemento_valija"])
    precio_final_total = precio_base_total + recargo
    return precio_base_total, precio_final_total, recargo


def resumir_vuelo(elegido: dict) -> dict:
    tramos = elegido.get("flights", [])
    aerolinea = tramos[0]["airline"] if tramos else "?"
    escalas = max(len(tramos) - 1, 0)
    duracion_min = elegido.get("total_duration", 0)
    segmentos = [
        {
            "aerolinea": t.get("airline", "?"),
            "numero_vuelo": t.get("flight_number", ""),
            "origen_id": t["departure_airport"]["id"],
            "origen_nombre": t["departure_airport"]["name"],
            "salida": t["departure_airport"]["time"],
            "destino_id": t["arrival_airport"]["id"],
            "destino_nombre": t["arrival_airport"]["name"],
            "llegada": t["arrival_airport"]["time"],
        }
        for t in tramos
    ]
    escalas_detalle = [
        {
            "nombre": l.get("name", "?"),
            "id": l.get("id", ""),
            "duracion_min": l.get("duration", 0),
        }
        for l in elegido.get("layovers", [])
    ]
    return {
        "aerolinea": aerolinea,
        "escalas": escalas,
        "duracion_min": duracion_min,
        "segmentos": segmentos,
        "escalas_detalle": escalas_detalle,
    }


def combinar_metodos_valija(metodo_ida: str, metodo_vuelta: str) -> str:
    if metodo_ida == metodo_vuelta:
        return metodo_ida
    return f"Ida — {metodo_ida} | Vuelta — {metodo_vuelta}"


def procesar_ruta(ruta: dict, dry_run: bool) -> dict:
    """Arma el itinerario completo en 2 pasos (ver construir_parametros):
    1) busca opciones de ida y elige la mejor,
    2) con su departure_token, pide las opciones de vuelta que matchean y
       elige la mejor. El precio final sale de este segundo paso, que ya
       es el total combinado ida+vuelta para ADULTOS pasajeros."""
    hoy = date.today().isoformat()
    try:
        respuesta_ida = obtener_respuesta_ida(ruta, dry_run)
        elegido_ida, metodo_ida = elegir_mejor_opcion(respuesta_ida)

        token = elegido_ida.get("departure_token")
        if not token:
            raise RuntimeError("Google no devolvio departure_token: no se puede pedir el tramo de vuelta")

        respuesta_vuelta = obtener_respuesta_vuelta(ruta, token, dry_run)
        elegido_vuelta, metodo_vuelta = elegir_mejor_opcion(respuesta_vuelta)

        precio_base, precio_final, recargo = calcular_precios(ruta, elegido_vuelta)
        detalle_ida = resumir_vuelo(elegido_ida)
        detalle_vuelta = resumir_vuelo(elegido_vuelta)
        metodo_valija = combinar_metodos_valija(metodo_ida, metodo_vuelta)

        price_level = (
            respuesta_vuelta.get("price_insights") or respuesta_ida.get("price_insights") or {}
        ).get("price_level")

        aerolineas = {detalle_ida["aerolinea"], detalle_vuelta["aerolinea"]}
        aerolinea = detalle_ida["aerolinea"] if len(aerolineas) == 1 else " / ".join(sorted(aerolineas))

        return {
            "codigo": ruta["codigo"],
            "nombre": ruta["nombre"],
            "fecha": hoy,
            "ok": True,
            "precio_base": round(precio_base, 2),
            "precio_final": round(precio_final, 2),
            "recargo": round(recargo, 2),
            "metodo_valija": metodo_valija,
            "price_level": price_level,
            "aerolinea": aerolinea,
            "escalas": detalle_ida["escalas"] + detalle_vuelta["escalas"],
            "duracion_min": detalle_ida["duracion_min"] + detalle_vuelta["duracion_min"],
            "fecha_ida": ruta["ida"],
            "fecha_vuelta": ruta["vuelta"],
            "ida": detalle_ida,
            "vuelta": detalle_vuelta,
        }
    except Exception as exc:  # una ruta caida no puede tirar abajo todo el script
        return {
            "codigo": ruta["codigo"],
            "nombre": ruta["nombre"],
            "fecha": hoy,
            "ok": False,
            "error": str(exc),
        }


# ============================================================================
# HISTORICO (prices.json)
# ============================================================================

def cargar_historico() -> dict:
    if not ARCHIVO_HISTORICO.exists():
        return {"rutas": {}, "totales": []}
    with open(ARCHIVO_HISTORICO, "r", encoding="utf-8") as f:
        datos = json.load(f)
    datos.setdefault("rutas", {})
    datos.setdefault("totales", [])
    return datos


def guardar_historico(historico: dict) -> None:
    with open(ARCHIVO_HISTORICO, "w", encoding="utf-8") as f:
        json.dump(historico, f, ensure_ascii=False, indent=2, sort_keys=True)


def actualizar_historico_ruta(historico: dict, resultado: dict) -> dict:
    """Inserta el resultado de hoy (reemplazando si ya habia una corrida hoy) y
    devuelve info de variacion: {"anterior": float|None, "minimo_previo": float|None}."""
    codigo = resultado["codigo"]
    hoy = resultado["fecha"]
    existentes = historico["rutas"].get(codigo, [])

    sin_hoy = [e for e in existentes if e["fecha"] != hoy]
    anterior = None
    if sin_hoy:
        anterior = sin_hoy[-1]["precio_final"]
    minimo_previo = min((e["precio_final"] for e in sin_hoy), default=None)

    nueva_entrada = {
        "fecha": hoy,
        "precio_base": resultado["precio_base"],
        "precio_final": resultado["precio_final"],
        "recargo": resultado["recargo"],
        "aerolinea": resultado["aerolinea"],
        "escalas": resultado["escalas"],
        "duracion_min": resultado["duracion_min"],
        "price_level": resultado["price_level"],
    }
    historico["rutas"][codigo] = sorted(sin_hoy + [nueva_entrada], key=lambda e: e["fecha"])

    return {"anterior": anterior, "minimo_previo": minimo_previo}


def actualizar_historico_total(historico: dict, hoy: str, total: float) -> dict:
    sin_hoy = [t for t in historico["totales"] if t["fecha"] != hoy]
    anterior = sin_hoy[-1]["total"] if sin_hoy else None
    minimo_previo = min((t["total"] for t in sin_hoy), default=None)
    historico["totales"] = sorted(sin_hoy + [{"fecha": hoy, "total": total}], key=lambda t: t["fecha"])
    return {"anterior": anterior, "minimo_previo": minimo_previo}


# ============================================================================
# FORMATEO / HTML DEL MAIL
# ============================================================================

def formatear_moneda(valor: float) -> str:
    return f"{MONEDA} {valor:,.0f}".replace(",", ".")


def formatear_duracion(minutos: int) -> str:
    horas, mins = divmod(int(minutos), 60)
    return f"{horas}h {mins:02d}m"


def formatear_fecha_hora(valor: str) -> str:
    return datetime.strptime(valor, "%Y-%m-%d %H:%M").strftime("%d/%m %H:%M")


def formatear_fecha_simple(valor: str) -> str:
    return datetime.strptime(valor, "%Y-%m-%d").strftime("%d/%m/%Y")


def itinerario_html(titulo: str, detalle: dict) -> str:
    filas = []
    segmentos = detalle.get("segmentos", [])
    escalas_detalle = detalle.get("escalas_detalle", [])
    for i, seg in enumerate(segmentos):
        filas.append(f"""
          <div style="font-size:13px;color:#333;padding:3px 0;">
            <strong>{seg['origen_id']}</strong> {formatear_fecha_hora(seg['salida'])}
            &rarr; <strong>{seg['destino_id']}</strong> {formatear_fecha_hora(seg['llegada'])}
            <span style="color:#777;">&middot; {seg['aerolinea']} {seg['numero_vuelo']}</span>
          </div>""")
        if i < len(escalas_detalle):
            e = escalas_detalle[i]
            filas.append(f"""
          <div style="font-size:12px;color:#8a6d00;padding:1px 0 6px 14px;">
            Escala en {e['nombre']} ({e['id']}): {formatear_duracion(e['duracion_min'])}
          </div>""")
    return f"""
    <div style="margin-top:10px;border-top:1px solid #e1e4e8;padding-top:8px;">
      <div style="font-size:12px;font-weight:700;color:#444;text-transform:uppercase;letter-spacing:0.4px;margin-bottom:2px;">
        {titulo}
      </div>
      {"".join(filas)}
    </div>"""


def variacion_html(actual: float, anterior: float | None) -> str:
    if anterior is None:
        return '<span style="color:#666;">sin dato previo</span>'
    delta = actual - anterior
    delta_pct = (delta / anterior * 100) if anterior else 0
    if abs(delta) < 0.005:
        return '<span style="color:#666;">sin cambios</span>'
    color = "#1a7f37" if delta < 0 else "#c62828"
    flecha = "&#9660;" if delta < 0 else "&#9650;"
    return (
        f'<span style="color:{color};font-weight:600;">{flecha} '
        f"{formatear_moneda(abs(delta))} ({abs(delta_pct):.1f}%)</span>"
    )


def badge(texto: str, color_fondo: str, color_texto: str = "#ffffff") -> str:
    return (
        f'<span style="display:inline-block;padding:2px 10px;border-radius:12px;'
        f'font-size:12px;font-weight:600;background:{color_fondo};color:{color_texto};">'
        f"{texto}</span>"
    )


def tarjeta_ruta_html(resultado: dict, variacion: dict) -> str:
    if not resultado["ok"]:
        return f"""
        <table role="presentation" width="100%" style="margin:0 0 16px 0;border-collapse:collapse;">
          <tr>
            <td style="background:#fdecea;border:1px solid #f5c6cb;border-radius:8px;padding:16px;">
              <div style="font-size:15px;font-weight:700;color:#611a15;margin-bottom:4px;">
                Ruta {resultado['codigo']} — {resultado['nombre']}
              </div>
              <div style="color:#611a15;font-size:14px;">
                No se pudo obtener el precio hoy.<br>
                <span style="font-family:monospace;font-size:12px;">{resultado['error']}</span>
              </div>
            </td>
          </tr>
        </table>
        """

    nivel = PRICE_LEVEL_ES.get(resultado["price_level"], "sin datos")
    color_nivel = {"barato": "#1a7f37", "normal": "#8a6d00", "caro": "#c62828"}.get(nivel, "#666666")

    minimo_roto = (
        variacion["minimo_previo"] is not None
        and resultado["precio_final"] < variacion["minimo_previo"]
    )
    minimo_mostrado = min(
        resultado["precio_final"],
        variacion["minimo_previo"] if variacion["minimo_previo"] is not None else resultado["precio_final"],
    )

    bloque_valija = ""
    if resultado["recargo"] > 0:
        bloque_valija = f"""
        <div style="margin-top:8px;padding:8px 10px;background:#fff8e1;border-radius:6px;font-size:13px;color:#5c4a00;">
          Base sin confirmar: {formatear_moneda(resultado['precio_base'])} &nbsp;+&nbsp;
          suplemento valija: {formatear_moneda(resultado['recargo'])} &nbsp;=&nbsp;
          <strong>{formatear_moneda(resultado['precio_final'])}</strong><br>
          <span style="font-size:12px;">{resultado['metodo_valija']}</span>
        </div>
        """

    return f"""
    <table role="presentation" width="100%" style="margin:0 0 16px 0;border-collapse:collapse;">
      <tr>
        <td style="background:#f6f8fa;border:1px solid #e1e4e8;border-radius:8px;padding:16px;">
          <div style="font-size:15px;font-weight:700;color:#1a1a1a;margin-bottom:6px;">
            Ruta {resultado['codigo']} — {resultado['nombre']}
          </div>
          <div style="font-size:24px;font-weight:800;color:#1a1a1a;">
            {formatear_moneda(resultado['precio_final'])}
            <span style="font-size:13px;font-weight:400;color:#666;">(2 pasajeros)</span>
          </div>
          <div style="font-size:13px;color:#444;margin:4px 0 2px 0;">
            {resultado['aerolinea']} &middot; {resultado['escalas']} escala(s) en total &middot; {formatear_duracion(resultado['duracion_min'])} de vuelo
          </div>
          {itinerario_html(f"Ida &middot; {formatear_fecha_simple(resultado['fecha_ida'])}", resultado['ida'])}
          {itinerario_html(f"Vuelta &middot; {formatear_fecha_simple(resultado['fecha_vuelta'])}", resultado['vuelta'])}
          <div style="margin:10px 0 6px 0;">
            vs. ayer: {variacion_html(resultado['precio_final'], variacion['anterior'])}
          </div>
          <div style="font-size:13px;color:#444;margin-bottom:6px;">
            Minimo historico: <strong>{formatear_moneda(minimo_mostrado)}</strong>
            {" " + badge("NUEVO MINIMO", "#1a7f37") if minimo_roto else ""}
          </div>
          <div>{badge(nivel.upper(), color_nivel)}</div>
          {bloque_valija}
        </td>
      </tr>
    </table>
    """


def bloque_total_html(total_actual: float | None, variacion_total: dict, rutas_ok: bool) -> str:
    if total_actual is None:
        return """
        <table role="presentation" width="100%" style="margin:20px 0;border-collapse:collapse;">
          <tr>
            <td style="background:#fdecea;border:2px solid #f5c6cb;border-radius:10px;padding:20px;text-align:center;">
              <div style="font-size:14px;color:#611a15;">
                No se puede calcular el total del viaje: al menos una ruta fallo hoy.
              </div>
            </td>
          </tr>
        </table>
        """

    minimo_roto = (
        variacion_total["minimo_previo"] is not None
        and total_actual < variacion_total["minimo_previo"]
    )
    minimo_mostrado = min(
        total_actual,
        variacion_total["minimo_previo"] if variacion_total["minimo_previo"] is not None else total_actual,
    )
    return f"""
    <table role="presentation" width="100%" style="margin:20px 0;border-collapse:collapse;">
      <tr>
        <td style="background:#0d3b66;border-radius:10px;padding:22px;text-align:center;">
          <div style="font-size:13px;color:#cfe3f7;letter-spacing:0.5px;text-transform:uppercase;">
            Costo total del viaje aereo — 2 pasajeros
          </div>
          <div style="font-size:36px;font-weight:800;color:#ffffff;margin:6px 0;">
            {formatear_moneda(total_actual)}
          </div>
          <div style="font-size:13px;color:#e8f0fa;margin-bottom:4px;">
            vs. ayer: {variacion_html(total_actual, variacion_total['anterior'])}
          </div>
          <div style="font-size:13px;color:#e8f0fa;">
            Minimo historico del total: <strong>{formatear_moneda(minimo_mostrado)}</strong>
            {" " + badge("NUEVO MINIMO", "#ffb703", "#1a1a1a") if minimo_roto else ""}
          </div>
        </td>
      </tr>
    </table>
    """


def generar_html(resultados: list, variaciones: dict, total_actual: float | None, variacion_total: dict) -> str:
    hoy_legible = date.today().strftime("%d/%m/%Y")
    tarjetas = "".join(
        tarjeta_ruta_html(r, variaciones[r["codigo"]]) for r in resultados
    )
    total_html = bloque_total_html(total_actual, variacion_total, all(r["ok"] for r in resultados))

    return f"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Monitor de vuelos Japon 2027</title>
</head>
<body style="margin:0;padding:0;background:#ffffff;font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;">
  <table role="presentation" width="100%" style="max-width:600px;margin:0 auto;padding:16px;border-collapse:collapse;">
    <tr>
      <td>
        <div style="font-size:18px;font-weight:800;color:#1a1a1a;margin-bottom:2px;">
          Monitor de vuelos — Japon 2027
        </div>
        <div style="font-size:13px;color:#666;margin-bottom:16px;">
          Corrida del {hoy_legible} &middot; EZE&#8596;FCO y FCO&#8596;TYO
        </div>
        {tarjetas}
        {total_html}
        <div style="font-size:11px;color:#999;margin-top:24px;line-height:1.5;">
          Precios de referencia via Google Flights (SerpApi). No hay filtro de equipaje
          despachado disponible en la API: los montos con recargo son estimados, ver el
          detalle de metodo en cada ruta. Verificar siempre el precio final en el sitio
          de la aerolinea antes de comprar.
        </div>
      </td>
    </tr>
  </table>
</body>
</html>
"""


def generar_asunto(resultados: list, total_actual: float | None, variacion_total: dict) -> str:
    if total_actual is None:
        return "Monitor de vuelos Japon 2027 - faltan datos de alguna ruta"

    anterior = variacion_total["anterior"]
    minimo_previo = variacion_total["minimo_previo"]
    total_fmt = formatear_moneda(total_actual)

    if minimo_previo is not None and total_actual < minimo_previo:
        return f"[MINIMO HISTORICO] Monitor de vuelos Japon 2027: {total_fmt}"

    if anterior:
        delta_pct = (total_actual - anterior) / anterior * 100
        if delta_pct <= -UMBRAL_BAJA_PORCENTAJE:
            return f"[BAJO {abs(delta_pct):.1f}%] Monitor de vuelos Japon 2027: {total_fmt}"

    return f"[sin novedades] Monitor de vuelos Japon 2027: {total_fmt}"


# ============================================================================
# ENVIO DE MAIL
# ============================================================================

def enviar_mail(asunto: str, html: str) -> None:
    if not (SMTP_USER and SMTP_PASS and MAIL_TO):
        raise RuntimeError("Faltan variables de entorno SMTP_USER / SMTP_PASS / MAIL_TO")

    mensaje = MIMEMultipart("alternative")
    mensaje["Subject"] = asunto
    mensaje["From"] = SMTP_USER
    mensaje["To"] = MAIL_TO
    mensaje.attach(MIMEText(html, "html", "utf-8"))

    contexto = ssl.create_default_context()
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=contexto) as servidor:
        servidor.login(SMTP_USER, SMTP_PASS)
        servidor.sendmail(SMTP_USER, [MAIL_TO], mensaje.as_string())


# ============================================================================
# MAIN
# ============================================================================

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="usa fixtures/ en vez de llamar a SerpApi")
    parser.add_argument("--no-mail", action="store_true", help="no envia el mail, escribe el HTML a un archivo")
    parser.add_argument("--output", default="preview.html", help="archivo de salida cuando se usa --no-mail")
    args = parser.parse_args()

    historico = cargar_historico()

    resultados = [procesar_ruta(ruta, args.dry_run) for ruta in RUTAS]

    variaciones = {}
    for resultado in resultados:
        if resultado["ok"]:
            variaciones[resultado["codigo"]] = actualizar_historico_ruta(historico, resultado)
        else:
            variaciones[resultado["codigo"]] = {"anterior": None, "minimo_previo": None}
            print(f"[aviso] Ruta {resultado['codigo']} fallo: {resultado['error']}", file=sys.stderr)

    todas_ok = all(r["ok"] for r in resultados)
    total_actual = round(sum(r["precio_final"] for r in resultados), 2) if todas_ok else None

    hoy = date.today().isoformat()
    if total_actual is not None:
        variacion_total = actualizar_historico_total(historico, hoy, total_actual)
    else:
        variacion_total = {"anterior": None, "minimo_previo": None}

    html = generar_html(resultados, variaciones, total_actual, variacion_total)
    asunto = generar_asunto(resultados, total_actual, variacion_total)

    # El historico solo se persiste en corridas reales: no queremos que los
    # datos de fixtures de --dry-run contaminen prices.json.
    if not args.dry_run:
        guardar_historico(historico)

    if args.no_mail:
        Path(args.output).write_text(html, encoding="utf-8")
        print(f"HTML escrito en {args.output} (no se envio mail)")
        return 0

    try:
        enviar_mail(asunto, html)
    except Exception as exc:
        print(f"[error] No se pudo enviar el mail: {exc}", file=sys.stderr)
        return 1

    print(f"Mail enviado: {asunto}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
