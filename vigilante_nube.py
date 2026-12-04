#!/usr/bin/env python3
"""
Vigilante DIAN en la nube (GitHub Actions) – Devoluciones vehículos – MEDELLÍN

Fase 1 (esta versión):
  * Revisa cada ~2,5 min durante DURACION_MIN minutos (cada ejecución dura ~55 min).
  * Si aparece el trámite de MEDELLÍN: push urgente al celular (ntfy).
  * Reconocimiento: si aparecen trámites de OTRA ciudad, avanza (sin escribir nada)
    hasta la pantalla de datos personales y guarda cómo es (campos, botones, captcha)
    para construir la fase 2 (agendar sola). Nunca escribe datos ni envía formularios.

Variables de entorno:
  TELEGRAM_TOKEN, TELEGRAM_CHAT_ID (secretos)  avisos por Telegram
  NTFY_TOPIC    (secreto)  tema de ntfy (respaldo)
  DURACION_MIN  minutos que dura esta ejecución (por defecto 55)
  RECON         "1" para hacer reconocimiento con otras ciudades (por defecto 1)
"""

import asyncio
import datetime as dt
import os
import platform
import random
import re
import sys
import time
import urllib.request


NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
CIUDAD = "Medell[ií]n"
INTERVALO_MIN = float(os.environ.get("INTERVALO_MIN", "2.5"))
DURACION_MIN = float(os.environ.get("DURACION_MIN", "55"))
RECON = os.environ.get("RECON", "1") == "1"
URL = "https://agendamiento.dian.gov.co/"

SIN_CUPO = "No se encontraron especialidades"
RE_TRAMITE = re.compile(r"Solicitud de devoluci", re.I)
RE_VEHICULO = re.compile(r"veh[ií]culo|h[ií]brido|el[eé]ctrico", re.I)
RE_HORA = re.compile(r"^\s*\d{1,2}:\d{2}(\s*(a|p)\.?\s*m\.?)?(\s*-\s*\d{1,2}:\d{2}(\s*(a|p)\.?\s*m\.?)?)?\s*$", re.I)
RE_HORA_INI = re.compile(r"\s*\d{1,2}:\d{2}")
CARPETA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "salida")
os.makedirs(CARPETA, exist_ok=True)
LOG = os.path.join(CARPETA, "dian_monitor.log")


# ---------------- utilidades ----------------
def log(msg):
    linea = f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(linea, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    except OSError:
        pass


def _config(clave):
    """Lee una clave de las variables de entorno o de dian_config.txt (CLAVE=valor) junto al script."""
    v = os.environ.get(clave, "").strip()
    if v:
        return v
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dian_config.txt")
    try:
        with open(ruta, encoding="utf-8") as f:
            for linea in f:
                if "=" in linea:
                    k, val = linea.split("=", 1)
                    if k.strip() == clave:
                        return val.strip()
    except OSError:
        pass
    return ""


def telegram(texto, foto=None):
    token, chat = _config("TELEGRAM_TOKEN"), _config("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return False
    import json
    try:
        if foto and os.path.exists(foto):
            limite = "----dianvigilante"
            with open(foto, "rb") as f:
                img = f.read()
            partes = []
            for k, v in (("chat_id", chat), ("caption", texto[:1000])):
                partes.append(f'--{limite}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
            partes.append(f'--{limite}\r\nContent-Disposition: form-data; name="photo"; filename="captura.png"\r\n'
                          f'Content-Type: image/png\r\n\r\n'.encode() + img + b"\r\n")
            partes.append(f"--{limite}--\r\n".encode())
            req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendPhoto", data=b"".join(partes),
                                         headers={"Content-Type": f"multipart/form-data; boundary={limite}"})
        else:
            req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                         data=json.dumps({"chat_id": chat, "text": texto}).encode(),
                                         headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=20).read()
        log("Aviso enviado por Telegram.")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"No se pudo enviar por Telegram: {type(e).__name__}")
        return False


def push(titulo, mensaje, urgente=True, foto=None):
    """Avisa por Telegram (principal) y por ntfy (respaldo)."""
    telegram(("🚨 " if urgente else "ℹ️ ") + titulo + "\n" + mensaje, foto)
    _ntfy(titulo, mensaje, urgente)


def _ntfy(titulo, mensaje, urgente=True):
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=mensaje.encode("utf-8"),
            headers={
                "Title": titulo.encode("utf-8").decode("latin-1", "ignore"),
                "Priority": "urgent" if urgente else "default",
                "Tags": "rotating_light" if urgente else "information_source",
            },
            method="POST",
        )
        urllib.request.urlopen(req, timeout=15).read()
        log("Push enviado al celular.")
    except Exception as e:  # noqa: BLE001
        log(f"No se pudo enviar el push: {e}")


async def captura(pg, nombre):
    ruta = os.path.join(CARPETA, f"{nombre}_{dt.datetime.now():%Y%m%d_%H%M%S}.png")
    try:
        await pg.screenshot(path=ruta)
    except Exception:  # noqa: BLE001
        pass
    return ruta


async def esperar_carga(pg, extra=1500):
    """Espera a que desaparezca el 'Cargando' del sitio."""
    await pg.wait_for_timeout(1500)
    for _ in range(45):
        if not await pg.get_by_text("Cargando", exact=True).locator("visible=true").count():
            break
        await pg.wait_for_timeout(2000)
    await pg.wait_for_timeout(extra)


async def clic_texto(pg, texto, exacto=True, espera=150_000):
    loc = pg.get_by_text(texto) if isinstance(texto, re.Pattern) else pg.get_by_text(texto, exact=exacto)
    loc = loc.locator("visible=true").first
    await loc.wait_for(timeout=espera)
    await pg.wait_for_timeout(1200)
    await loc.click()


async def textos_visibles(pg, patron_js):
    """Lista de textos visibles (nodos hoja) que cumplen la expresión regular JS dada."""
    return await pg.evaluate(
        """(p) => { const re = new RegExp(p, 'i'); const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        const out = []; let n; while ((n = w.nextNode())) { const t = n.textContent.trim(); const el = n.parentElement;
        if (t && re.test(t) && el && el.offsetParent !== null && getComputedStyle(el).visibility !== 'hidden') out.push(t); }
        return [...new Set(out)]; }""", patron_js)


# ---------------- pasos del flujo ----------------
async def hasta_tramites(pg):
    """Hace el paso 1 hasta Devoluciones. Devuelve lista de trámites visibles o [] si no hay."""
    await pg.goto(URL, timeout=180_000, wait_until="domcontentloaded")
    await clic_texto(pg, "Agendar cita", espera=180_000)
    await clic_texto(pg, re.compile(r"Persona\s*Natural"))
    await esperar_carga(pg)
    await clic_texto(pg, "Videoatención")
    await esperar_carga(pg)
    await clic_texto(pg, "Devoluciones.")
    for _ in range(60):  # hasta 2 min
        if await pg.get_by_text(SIN_CUPO).locator("visible=true").count():
            return []
        tr = await opciones_tramite(pg)
        if tr:
            await esperar_carga(pg, 800)
            return await opciones_tramite(pg)
        await pg.wait_for_timeout(2000)
    raise TimeoutError("No apareció ni el aviso ni la lista de trámites")


async def opciones_tramite(pg):
    """Trámites ofrecidos: están como opciones de un <select> nativo (y, por si acaso, como texto visible)."""
    ops = await pg.evaluate(
        "[...document.querySelectorAll('select')].flatMap(s => [...s.options].map(o => o.text.trim()))"
        ".filter(t => /Solicitud de devoluci/i.test(t))")
    ops += await textos_visibles(pg, "Solicitud de devoluci")
    return list(dict.fromkeys(ops))


def elegir_tramite(tramites, ciudad):
    re_ciudad = re.compile(ciudad, re.I)
    con_vehiculo = [t for t in tramites if re_ciudad.search(t) and RE_VEHICULO.search(t)]
    if con_vehiculo:
        return con_vehiculo[0], True
    otros = [t for t in tramites if re_ciudad.search(t)]
    return (otros[0], False) if otros else (None, False)   # False = de la ciudad pero NO de vehículos


async def seleccionar_tramite(pg, texto):
    idx = await pg.evaluate(
        "(t) => [...document.querySelectorAll('select')].findIndex(s => [...s.options].some(o => o.text.trim() === t))", texto)
    if idx >= 0:
        await pg.locator("select").nth(idx).select_option(label=texto, force=True)
    else:
        await clic_texto(pg, texto, espera=20_000)
    await esperar_carga(pg)


JS_CLIC_DIA = r"""() => {
    const malo = /disabled|other-month|k-other|empty|inactive|outside|unavailable|prev|next/i;
    const cand = [...document.querySelectorAll('td, td a, td span, td button, [role=gridcell], [class*=day]')].filter(e => {
        const t = (e.innerText || '').trim();
        if (!/^\d{1,2}$/.test(t)) return false;
        const r = e.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return false;
        const st = getComputedStyle(e);
        if (st.visibility === 'hidden' || st.display === 'none' || st.pointerEvents === 'none') return false;
        const cls = String(e.className) + ' ' + String(e.parentElement ? e.parentElement.className : '');
        if (malo.test(cls)) return false;
        if (e.getAttribute('aria-disabled') === 'true' || e.hasAttribute('disabled')) return false;
        return true;
    });
    if (!cand.length) return null;
    const el = cand.find(e => e.tagName !== 'TD') || cand[0];
    el.scrollIntoView({block: 'center'});
    for (const tipo of ['mousedown', 'mouseup', 'click']) el.dispatchEvent(new MouseEvent(tipo, {bubbles: true, cancelable: true, view: window}));
    return el.innerText.trim();
}"""


async def valor_fecha(pg):
    try:
        campo = pg.locator("xpath=//*[normalize-space(text())='Fecha']/following::input[1]").first
        return (await campo.input_value(timeout=3000)).strip()
    except Exception:  # noqa: BLE001
        return ""


async def elegir_primera_fecha(pg):
    """Abre el calendario si hace falta, pulsa el primer día habilitado y comprueba que la fecha quedó puesta."""
    await pg.get_by_text("Fecha", exact=True).locator("visible=true").first.wait_for(timeout=120_000)
    await esperar_carga(pg)
    campo = pg.locator("xpath=//*[normalize-space(text())='Fecha']/following::input[1]").first
    for intento in range(4):
        if await valor_fecha(pg):
            return await valor_fecha(pg)
        dia = await pg.evaluate(JS_CLIC_DIA)
        if dia:
            await esperar_carga(pg, 1000)
            if await valor_fecha(pg):
                return dia
        # Calendario cerrado o el clic no tomó: abrirlo con el campo Fecha (o su ícono) y reintentar.
        try:
            await campo.click(timeout=5000)
        except Exception:  # noqa: BLE001
            try:
                await campo.evaluate("e => { e.focus(); e.click(); }")
            except Exception:  # noqa: BLE001
                pass
        await pg.wait_for_timeout(1500 + 500 * intento)
    return None


async def completar_desplegables(pg, ciudad):
    """Si aparecen campos como Ciudad, Sede u Hora, elige la opción de la ciudad o la primera."""
    elegido = {}
    re_ciudad = re.compile(ciudad, re.I)
    # 1) <select> nativos visibles
    selects = pg.locator("select").locator("visible=true")
    for i in range(await selects.count()):
        s = selects.nth(i)
        opciones = [o.strip() for o in await s.evaluate("e => [...e.options].map(o => o.text)")]
        if any(RE_TRAMITE.search(o) for o in opciones):
            continue
        validas = [o for o in opciones if o and not re.match(r"^(seleccione|--)", o, re.I)]
        if not validas:
            continue
        preferida = next((o for o in validas if re_ciudad.search(o)), validas[0])
        await s.select_option(label=preferida, force=True)
        elegido[f"select{i}"] = preferida
        await esperar_carga(pg)
    # 2) horas mostradas como botones/etiquetas
    horas = await textos_visibles(pg, r"^\s*\d{1,2}:\d{2}")
    horas = [h for h in horas if RE_HORA.match(h)]
    if horas:
        await pg.get_by_text(horas[0], exact=True).locator("visible=true").first.click()
        elegido["hora"] = horas[0]
        await esperar_carga(pg)
    else:
        # 3) desplegable personalizado con etiqueta "Hora"
        etiqueta = pg.locator("xpath=//*[starts-with(normalize-space(text()),'Hora')]").locator("visible=true")
        if await etiqueta.count():
            campo = pg.locator("xpath=//*[starts-with(normalize-space(text()),'Hora')]/following::*[self::div or self::span or self::input][1]")
            try:
                await campo.first.click()
                await pg.wait_for_timeout(1500)
                horas = [h for h in await textos_visibles(pg, r"\d{1,2}:\d{2}") if RE_HORA.match(h)]
                if horas:
                    await pg.get_by_text(horas[0], exact=True).locator("visible=true").first.click()
                    elegido["hora"] = horas[0]
                    await esperar_carga(pg)
            except Exception:  # noqa: BLE001
                pass
    return elegido


async def dejar_listo(pg, tramite, ciudad):
    """Selecciona el trámite, pasa al paso de fecha/hora y elige la primera disponible."""
    await seleccionar_tramite(pg, tramite)
    await clic_texto(pg, "Siguiente", espera=30_000)
    await esperar_carga(pg, 2500)
    dia = await elegir_primera_fecha(pg)
    extra = await completar_desplegables(pg, ciudad) if dia else {}
    if dia and any(RE_HORA_INI.match(str(v)) for v in extra.values()):
        # Pasa al paso de captcha + datos. NO escribe nada ni marca casillas.
        await clic_texto(pg, "Siguiente", espera=20_000)
        await esperar_carga(pg, 2000)
        await pg.get_by_text("Tipo de documento").locator("visible=true").first.wait_for(timeout=60_000)
        extra["paso"] = "captcha y datos"
    return dia, extra


async def en_paso_fecha(pg):
    return (await pg.get_by_text("Ciudad o municipio, sede, fecha y hora").locator("visible=true").count() > 0
            or await pg.get_by_text("Tipo de documento").locator("visible=true").count() > 0)


async def en_inicio(pg):
    return (await pg.get_by_text("Gestionar cita", exact=True).locator("visible=true").count() > 0
            or await pg.get_by_text("Seleccione el tipo de persona").locator("visible=true").count() > 0)


# ---------------- ensayo con otra ciudad (no escribe ni envía nada) ----------------
async def documentar_paso_final(pg, tramite, dia, extra):
    carpeta = os.path.join(CARPETA, "estructura")
    os.makedirs(carpeta, exist_ok=True)
    foto = os.path.join(carpeta, "paso_final.png")
    await pg.screenshot(path=foto, full_page=True)
    texto = (await pg.evaluate("document.body.innerText")).split("Dirección de Impuestos")[0]
    controles = await pg.evaluate(r"""() => [...document.querySelectorAll('input,select,textarea,button')]
        .filter(e => e.offsetParent !== null).map(e => ({tag: e.tagName, type: e.type || '', name: e.name || '',
        id: e.id || '', placeholder: e.placeholder || '', texto: (e.innerText || '').trim().slice(0, 60),
        opciones: e.options ? [...e.options].map(o => o.text).slice(0, 15) : []}))""")
    import json
    with open(os.path.join(carpeta, "paso_final.json"), "w", encoding="utf-8") as f:
        json.dump({"tramite": tramite, "dia": dia, "extra": extra, "texto": texto, "controles": controles},
                  f, ensure_ascii=False, indent=1)
    return foto


# ---------------- ciclo principal ----------------
async def main():
    from playwright.async_api import async_playwright
    fin = time.time() + DURACION_MIN * 60
    recon_hecho = False
    ultimo_push = 0.0
    log(f"Vigilante en la nube: {DURACION_MIN:.0f} min, ciudad {CIUDAD}, ensayo con otras ciudades={'sí' if RECON else 'no'}")
    async with async_playwright() as p:
        nav = await p.chromium.launch(headless=True)
        n = 0
        while time.time() < fin - 60:
            n += 1
            pg = await nav.new_page(viewport={"width": 1300, "height": 950}, locale="es-CO")
            try:
                tramites = await hasta_tramites(pg)
                if not tramites:
                    log(f"Revisión {n}: sin especialidades.")
                else:
                    tramite, es_vehiculo = elegir_tramite(tramites, CIUDAD)
                    lista = " ; ".join(t[:70] for t in tramites)
                    if tramite and not es_vehiculo:
                        log(f"Revisión {n}: Medellín pero NO de vehículos -> {tramite[:90]}. No aviso.")
                    elif tramite:
                        log(f"Revisión {n}: ¡APARECE MEDELLÍN! {tramite}")
                        if time.time() - ultimo_push > 600:
                            foto = await captura(pg, "medellin")
                            push("¡Hay cupo DIAN Medellín (vehículos)!",
                                 "Detectado desde la nube. Entra ya a agendamiento.dian.gov.co (o mira la ventana del vigilante en tu Mac).",
                                 foto=foto)
                            ultimo_push = time.time()
                    else:
                        log(f"Revisión {n}: trámites de otras ciudades -> {lista}")
                        if RECON and not recon_hecho:
                            otro = next((t for t in tramites if RE_VEHICULO.search(t)), tramites[0])
                            log(f"Ensayo con otra ciudad: {otro[:90]}")
                            recon_hecho = True  # un ensayo por ejecución
                            try:
                                dia, extra = await asyncio.wait_for(dejar_listo(pg, otro, "Cali|Bogot|Manizales|Bucaramanga"), 240)
                                foto = await documentar_paso_final(pg, otro, dia, extra)
                                ok = extra.get("paso") == "captcha y datos"
                                log(f"Ensayo {'OK' if ok else 'INCOMPLETO'}: día {dia}, {extra}. No escribí ni envié nada.")
                                push("Ensayo DIAN " + ("OK ✅" if ok else "incompleto ⚠️"),
                                     f"Con {otro[:70]}: día {dia}, {extra}. " +
                                     ("Llegó hasta el captcha sin escribir nada." if ok else "No llegó al captcha."),
                                     urgente=False, foto=foto)
                            except Exception as e:  # noqa: BLE001
                                foto = await captura(pg, "error_ensayo")
                                log(f"Ensayo FALLÓ ({type(e).__name__}: {str(e)[:150]}).")
                                push("Ensayo DIAN falló ⚠️", f"Con {otro[:70]}: {type(e).__name__}. Revisaré la captura.",
                                     urgente=False, foto=foto)
            except Exception as e:  # noqa: BLE001
                log(f"Revisión {n}: el sitio falló o se reinició ({type(e).__name__}).")
            finally:
                await pg.close()
            restante = fin - time.time()
            if restante < 120:
                break
            await asyncio.sleep(min(restante - 60, INTERVALO_MIN * 60 * random.uniform(0.8, 1.2)))
        await nav.close()
    log("Fin de esta ejecución.")


if __name__ == "__main__":
    asyncio.run(main())
