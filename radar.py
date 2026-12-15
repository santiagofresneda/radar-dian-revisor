#!/usr/bin/env python3
"""Radar DIAN: una revisión del agendador, para GitHub Actions.

Abre el agendador de la DIAN con un navegador sin pantalla y recorre la misma
ruta que una persona (Agendar cita > Persona Natural > Videoatención >
Devoluciones). Lee si la página dice que no hay especialidades o si aparece la
de vehículos eléctricos, y le cuenta el resultado al Worker del radar, que es
el que avisa en el teléfono.

Nunca llena el formulario, nunca toca el código de seguridad y nunca reserva.
El radar le pide a GitHub una revisión cada minuto de 6 a. m. a 8 p. m. (Bogotá).

Uso:  python radar.py            revisa y reporta al Worker
      python radar.py --probar   revisa y solo muestra el resultado aquí
      python radar.py --explorar "Agendar cita>Persona Natural>Videoatención"
                                 recorre esa ruta y solo imprime cómo está armada
                                 la página (opciones y campos del formulario).
                                 No escribe nada, no envía nada y no reporta.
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


def tramite_medellin(texto):
    """True si algún trámite de vehículos eléctricos es de Medellín.

    La DIAN lista cada trámite como "<Ciudad> - Solicitud de devolución ...
    Vehículos eléctricos o Híbridos ...", así que la ciudad se busca en el mismo
    trámite (justo antes de la palabra "eléctricos"), no en toda la página.
    """
    for m in ELECTRICO.finditer(texto):
        i = m.start()
        guion = texto.rfind(" - ", 0, i)
        if guion >= 0 and i - guion < 200:
            # La ciudad va pegada antes del guion; el resto es el nombre del trámite.
            ventana = texto[max(0, guion - 12):i]
        else:
            ventana = texto[max(0, i - 150):i + 40]  # formato desconocido
        if MEDELLIN.search(ventana):
            return True
    return False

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


# Una revisión tiene hasta 3 minutos. En cada paso espera lo que haga falta a
# que la DIAN muestre la opción; abandona antes solo si la página muestra un
# error. La siguiente revisión, un minuto después, lo vuelve a intentar.
LIMITE_SEG = 180
ERROR_PAGINA = re.compile(
    r"ocurri[oó] un error|error inesperado|se produjo un error|servicio no (est[aá] )?disponible"
    r"|intente (nuevamente|de nuevo|m[aá]s tarde)|no (fue|es) posible (procesar|atender|conectar)",
    re.I,
)


PENDIENTES = {}
FALLIDAS = []


def diagnostico():
    # Solo va al registro de GitHub Actions: direcciones de la DIAN, sin datos de nadie.
    ahora = time.time()
    lentas = sorted(((ahora - t, u) for u, t in PENDIENTES.items()), reverse=True)[:5]
    for seg, u in lentas:
        print(f"Sin respuesta hace {seg:.0f} s: {u}", file=sys.stderr)
    for f in FALLIDAS[-5:]:
        print(f"Falló: {f}", file=sys.stderr)


def abandonar(page, etiqueta, fallas, motivo):
    diagnostico()
    visto = texto_pagina(page)[:160]
    msg = f'No apareció "{etiqueta}" en el agendador ({motivo}).'
    if fallas:
        msg += f" La DIAN respondió {', '.join(map(str, fallas[-3:]))} a la página."
    msg += f" Se veía: {visto}" if visto else " La página estaba en blanco."
    raise RuntimeError(msg)


def clic(page, etiqueta, fallas, hasta, siguiente_auto=True):
    objetivo = compactar(etiqueta)
    siguiente = time.time() + 10
    while not page.evaluate(CLIC_JS, objetivo):
        # Si tras elegir la opción anterior la página no avanza sola, toca
        # "Siguiente", como haría una persona.
        if siguiente_auto and time.time() > siguiente:
            if page.evaluate(CLIC_JS, "siguiente"):
                print(f'Toqué "Siguiente" esperando "{etiqueta}"', file=sys.stderr)
            siguiente = time.time() + 10
        if ERROR_PAGINA.search(texto_pagina(page)):
            abandonar(page, etiqueta, fallas, "la página mostró un error")
        if time.time() > hasta:
            abandonar(page, etiqueta, fallas, "pasaron 3 minutos")
        time.sleep(1)
    time.sleep(0.8)


def recorrer():
    fallas = []
    hasta = time.time() + LIMITE_SEG
    with sync_playwright() as p:
        # En GitHub se usa el Chrome que ya trae la máquina si existe (RADAR_CANAL=chrome),
        # para no depender de descargas que a veces se quedan colgadas.
        canal = os.environ.get("RADAR_CANAL") or None
        navegador = p.chromium.launch(headless=True, channel=canal)
        try:
            contexto = navegador.new_context(
                viewport={"width": 1280, "height": 900},
                locale="es-CO",
                timezone_id="America/Bogota",
            )
            page = contexto.new_page()
            # Sin fuentes ni video: más rápido. Las imágenes sí, porque las
            # opciones de cada paso son tarjetas con imagen.
            page.route(
                "**/*",
                lambda r: r.abort()
                if r.request.resource_type in ("font", "media")
                else r.continue_(),
            )
            page.on("response", lambda res: fallas.append(res.status) if res.status >= 400 else None)
            corta = lambda u: u.split("?")[0][:120]
            page.on("request", lambda q: PENDIENTES.__setitem__(corta(q.url), time.time()))
            page.on("requestfinished", lambda q: PENDIENTES.pop(corta(q.url), None))
            page.on("requestfailed", lambda q: (PENDIENTES.pop(corta(q.url), None), FALLIDAS.append(f"{corta(q.url)} {q.failure}")))
            restante = lambda: max(1000, int((hasta - time.time()) * 1000))
            try:
                page.goto(AGENDADOR, wait_until="domcontentloaded", timeout=restante())
            except Exception:
                abandonar(page, PASOS[0], fallas, "la página no terminó de cargar en 3 minutos")
            for paso in PASOS:
                clic(page, paso, fallas, hasta)
            texto = ""
            fin = min(hasta, time.time() + 20)
            while True:  # hasta 20 s a que diga si hay o no especialidades
                texto = texto_pagina(page)
                if SIN_CUPO.search(texto) or ELECTRICO.search(texto):
                    break
                if ERROR_PAGINA.search(texto):
                    abandonar(page, "la lista de especialidades", fallas, "la página mostró un error")
                if time.time() > fin:
                    break
                time.sleep(1)
        finally:
            navegador.close()

    if SIN_CUPO.search(texto):
        estado = "sin_cupo"
    elif ELECTRICO.search(texto) and tramite_medellin(texto):
        estado = "cupo"
    elif ELECTRICO.search(texto):
        estado = "cupo_revisar_ciudad"  # hay cupo, pero de otra ciudad: no se avisa
    else:
        estado = "otras_especialidades"
    return estado, texto[:1500]


# ---------- Modo explorar ----------
# Solo lee. Sirve para saber cómo está armado el formulario de la DIAN y
# preparar un atajo del iPhone que la persona usa en su propio Safari.
# Nunca escribe en un campo, nunca envía y nunca toca horarios, botones de
# confirmar ni el código de seguridad.
PROHIBIDO = re.compile(
    r"\d{1,2}:\d{2}|confirm|reserv|enviar|finaliz|guardar|aceptar|captcha|seguridad|agendar(?!cita)",
    re.I,
)

LEER_JS = """() => {
  const visible = (el) => !!el.getClientRects().length && getComputedStyle(el).visibility !== "hidden";
  const etiqueta = (el) => {
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l) return l.innerText.trim();
    }
    const l = el.closest("label");
    if (l) return l.innerText.trim();
    const prev = el.closest("div") && el.closest("div").previousElementSibling;
    return prev ? (prev.innerText || "").trim().slice(0, 80) : "";
  };
  const campos = [];
  for (const el of document.querySelectorAll("input, select, textarea")) {
    if (!visible(el) || el.type === "hidden") continue;
    campos.push({
      tag: el.tagName.toLowerCase(), type: el.type || "", name: el.name || "", id: el.id || "",
      placeholder: el.placeholder || "", aria: el.getAttribute("aria-label") || "",
      autocomplete: el.getAttribute("autocomplete") || "", requerido: el.required,
      etiqueta: etiqueta(el),
      opciones: el.tagName === "SELECT" ? [...el.options].slice(0, 15).map((o) => o.text.trim()) : undefined,
    });
  }
  const opciones = [];
  for (const el of document.querySelectorAll("body *")) {
    if (getComputedStyle(el).cursor !== "pointer" || !visible(el)) continue;
    const t = (el.innerText || "").trim().replace(/\\s+/g, " ");
    if (t && t.length < 120 && !opciones.includes(t)) opciones.push(t);
  }
  const marcos = [...document.querySelectorAll("iframe")].map((f) => (f.src || "").split("?")[0]);
  return { url: location.href.split("?")[0], campos, opciones: opciones.slice(0, 60), marcos };
}"""


def explorar(ruta):
    pasos = [p.strip() for p in ruta.split(">") if p.strip()]
    for i, paso in enumerate(pasos):
        if PROHIBIDO.search(paso) and not (i == 0 and compactar(paso) == "agendarcita"):
            raise SystemExit(f'No exploro "{paso}": parece un horario o un botón que reserva o envía.')
    fallas = []
    hasta = time.time() + LIMITE_SEG
    with sync_playwright() as p:
        canal = os.environ.get("RADAR_CANAL") or None
        navegador = p.chromium.launch(headless=True, channel=canal)
        try:
            page = navegador.new_context(
                viewport={"width": 1280, "height": 900}, locale="es-CO", timezone_id="America/Bogota"
            ).new_page()
            page.on("response", lambda res: fallas.append(res.status) if res.status >= 400 else None)
            page.goto(AGENDADOR, wait_until="domcontentloaded", timeout=120000)
            for paso in pasos:
                clic(page, paso, fallas, hasta, siguiente_auto=False)
                print(f"== Toqué: {paso}")
            time.sleep(5)
            info = page.evaluate(LEER_JS)
            print("== Texto de la página:")
            print(texto_pagina(page)[:2500])
            print("== Estructura:")
            print(json.dumps(info, ensure_ascii=False, indent=1))
        finally:
            navegador.close()
    return 0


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
    if "--explorar" in sys.argv:
        i = sys.argv.index("--explorar")
        ruta = sys.argv[i + 1] if i + 1 < len(sys.argv) else "Agendar cita>Persona Natural>Videoatención"
        try:
            return explorar(ruta)
        except Exception as e:  # explorar nunca marca la corrida como fallida
            print("No se pudo explorar:", str(e)[:300])
            return 0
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
