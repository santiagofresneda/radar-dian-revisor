#!/usr/bin/env python3
"""Radar DIAN: una revisión del agendador, para GitHub Actions.

Abre el agendador de la DIAN con un navegador sin pantalla y recorre la misma
ruta que una persona (Agendar cita > Persona Natural > Videoatención >
Devoluciones). Lee si la página dice que no hay especialidades o si aparece la
de vehículos eléctricos, y le cuenta el resultado al Worker del radar, que es
el que avisa en el teléfono.

Nunca llena el formulario, nunca toca el código de seguridad y nunca reserva.
GitHub Actions lo corre cada 5 minutos de 6 a. m. a 8 p. m. (Bogotá).

Uso:  python radar.py            revisa y reporta al Worker
      python radar.py --probar   revisa y solo muestra el resultado aquí
"""
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request

from playwright.sync_api import sync_playwright

AGENDADOR = "https://agendamiento.dian.gov.co/?recurso=CitasDIAN"
PASOS = ["Agendar cita", "Persona Natural", "Videoatención", "Devoluciones"]
SIN_CUPO = re.compile(r"no se encontraron especialidades", re.I)
ELECTRICO = re.compile(r"el[eé]ctric|h[ií]brid", re.I)
MEDELLIN = re.compile(r"medell[ií]n", re.I)

# Busca el elemento clicable más pequeño cuyo texto empieza por la etiqueta
# (sin espacios, tildes, puntos ni mayúsculas) y le hace clic.
CLIC_JS = """(obj) => {
  const compactar = (s) =>
    (s || "").normalize("NFD").replace(/[\\u0300-\\u036f]/g, "").replace(/[\\s.]+/g, "").toLowerCase();
  let mejor = null;
  for (const el of document.querySelectorAll("body *")) {
    const t = compactar(el.innerText || el.textContent);
    if (!t || !t.startsWith(obj)) continue;
    if (getComputedStyle(el).cursor !== "pointer") continue;
    if (!el.getClientRects().length) continue;
    if (!mejor || t.length < mejor.t.length) mejor = { el, t };
  }
  if (!mejor) return false;
  mejor.el.scrollIntoView({ block: "center" });
  mejor.el.click();
  return true;
}"""


def compactar(s):
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[\s.]+", "", s).lower()


def normal(s):
    return re.sub(r"\s+", " ", s or "").strip()


def texto_pagina(page):
    return normal(page.evaluate("() => document.body ? document.body.innerText : ''"))


def clic(page, etiqueta, fallas, espera=20):
    objetivo = compactar(etiqueta)
    hasta = time.time() + espera
    while not page.evaluate(CLIC_JS, objetivo):
        if time.time() > hasta:
            visto = texto_pagina(page)[:160]
            msg = f'No apareció "{etiqueta}" en el agendador.'
            if fallas:
                msg += f" La DIAN respondió {', '.join(map(str, fallas[-3:]))} a la página."
            msg += f" Se veía: {visto}" if visto else " La página estaba en blanco."
            raise RuntimeError(msg)
        time.sleep(0.5)
    time.sleep(0.8)


def recorrer():
    fallas = []
    with sync_playwright() as p:
        navegador = p.chromium.launch(headless=True)
        try:
            contexto = navegador.new_context(
                viewport={"width": 1280, "height": 900},
                locale="es-CO",
                timezone_id="America/Bogota",
            )
            page = contexto.new_page()
            # Sin imágenes, fuentes ni video: más rápido. Los estilos sí, porque
            # de ellos depende saber qué es un botón.
            page.route(
                "**/*",
                lambda r: r.abort()
                if r.request.resource_type in ("image", "font", "media")
                else r.continue_(),
            )
            page.on("response", lambda res: fallas.append(res.status) if res.status >= 400 else None)
            # La DIAN a veces tarda en cargar: espera hasta 60 s y, si la
            # página llega en blanco o no carga, lo intenta una vez más.
            for intento in (1, 2):
                try:
                    page.goto(AGENDADOR, wait_until="domcontentloaded", timeout=60000)
                    clic(page, PASOS[0], fallas, espera=40)
                    break
                except Exception:
                    if intento == 2:
                        raise
                    time.sleep(5)
            # Las opciones de cada paso las trae la DIAN aparte y a veces tardan.
            for paso in PASOS[1:]:
                clic(page, paso, fallas, espera=45)
            texto = ""
            for _ in range(20):  # hasta 10 s a que diga si hay o no
                texto = texto_pagina(page)
                if SIN_CUPO.search(texto) or ELECTRICO.search(texto):
                    break
                time.sleep(0.5)
        finally:
            navegador.close()

    if SIN_CUPO.search(texto):
        estado = "sin_cupo"
    elif ELECTRICO.search(texto) and MEDELLIN.search(texto):
        estado = "cupo"
    elif ELECTRICO.search(texto):
        estado = "cupo_revisar_ciudad"
    else:
        estado = "otras_especialidades"
    return estado, texto[:1500]


def reportar(datos):
    origen = os.environ["RADAR_DIRECCION"].rstrip("/")
    req = urllib.request.Request(
        origen + "/api/reporte",
        data=json.dumps(datos).encode(),
        method="POST",
        headers={
            "content-type": "application/json",
            "authorization": "Bearer " + os.environ["RADAR_CODIGO"],
            "user-agent": "radar-dian-revisor",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, r.read().decode()[:200]


def main():
    probar = "--probar" in sys.argv
    inicio = time.time()
    try:
        estado, extracto = recorrer()
        error = None
    except Exception as e:  # el error viaja al Worker para verlo en la app
        estado, extracto, error = "error", "", str(e)[:300]
    segundos = round(time.time() - inicio)
    print(json.dumps({"estado": estado, "segundos": segundos, "error": error}, ensure_ascii=False))
    if probar:
        return 0 if estado != "error" else 1
    try:
        status, cuerpo = reportar(
            {"estado": estado, "extracto": extracto, "error": error, "segundos": segundos}
        )
        print("Worker:", status, cuerpo)
    except urllib.error.HTTPError as e:
        print("El Worker rechazó el reporte:", e.code, e.read().decode()[:200])
        return 1
    except Exception as e:
        print("No pude contactar el Worker:", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
