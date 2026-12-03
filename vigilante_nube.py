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
RECON = os.environ.get("RECON", "0") == "1"
URL = "https://agendamiento.dian.gov.co/"

SIN_CUPO = "No se encontraron especialidades"
RE_TRAMITE = re.compile(r"Solicitud de devoluci", re.I)
RE_VEHICULO = re.compile(r"veh[ií]culo|h[ií]brido|el[eé]ctrico", re.I)
RE_HORA = re.compile(r"^\s*\d{1,2}:\d{2}(\s*(a|p)\.?\s*m\.?)?(\s*-\s*\d{1,2}:\d{2}(\s*(a|p)\.?\s*m\.?)?)?\s*$", re.I)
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
    if not NTFY_TOPIC:
        log("(sin NTFY_TOPIC: no envío push)")
        return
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
    return (otros[0], False) if otros else (None, False)


async def seleccionar_tramite(pg, texto):
    opcion = pg.get_by_text(texto, exact=True).locator("visible=true").first
    if not await opcion.count():
        # La lista está cerrada: abre el desplegable que sigue a la etiqueta "Trámite".
        campo = pg.locator("xpath=//*[normalize-space(text())='Trámite']/following::*[self::div or self::span or self::input][1]")
        await campo.first.click()
        await pg.wait_for_timeout(1500)
    await opcion.wait_for(timeout=20_000)
    await opcion.click()
    await esperar_carga(pg)


async def elegir_primera_fecha(pg):
    """Abre el calendario (si hace falta) y pulsa el primer día habilitado. Devuelve el día o None."""
    await pg.get_by_text("Fecha", exact=True).locator("visible=true").first.wait_for(timeout=120_000)
    await esperar_carga(pg)
    for intento in range(2):
        dias = pg.locator("table td").filter(has_text=re.compile(r"^\s*\d{1,2}\s*$")).locator("visible=true")
        n = await dias.count()
        for i in range(n):
            d = dias.nth(i)
            cls = (await d.get_attribute("class") or "") + " " + (await d.evaluate("e => (e.querySelector('a,span,button')||e).className") or "")
            if re.search(r"disabled|other-month|k-other|empty|inactive", cls, re.I):
                continue
            dia = (await d.inner_text()).strip()
            await d.click()
            await esperar_carga(pg)
            return dia
        if intento == 0:  # el calendario no estaba abierto: clic en el campo Fecha
            campo = pg.locator("xpath=//*[normalize-space(text())='Fecha']/following::input[1]").first
            await campo.click()
            await pg.wait_for_timeout(1500)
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
        validas = [o for o in opciones if o and not re.match(r"^(seleccione|--)", o, re.I)]
        if not validas:
            continue
        preferida = next((o for o in validas if re_ciudad.search(o)), validas[0])
        await s.select_option(label=preferida)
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
    return dia, extra


async def en_paso_fecha(pg):
    return await pg.get_by_text("Ciudad o municipio, sede, fecha y hora").locator("visible=true").count() > 0


async def en_inicio(pg):
    return (await pg.get_by_text("Gestionar cita", exact=True).locator("visible=true").count() > 0
            or await pg.get_by_text("Seleccione el tipo de persona").locator("visible=true").count() > 0)



# ---------------- reconocimiento de la pantalla de datos ----------------
async def reconocer_pantalla_datos(pg, tramite):
    """Desde el paso de fecha/hora ya completado: pulsa Siguiente UNA vez y documenta
    la pantalla siguiente SIN escribir nada. Guarda todo en salida/estructura/."""
    carpeta = os.path.join(CARPETA, "estructura")
    os.makedirs(carpeta, exist_ok=True)
    await pg.screenshot(path=os.path.join(carpeta, "1_fecha_hora.png"), full_page=True)
    texto_fecha = (await pg.evaluate("document.body.innerText")).split("Dirección de Impuestos")[0]
    with open(os.path.join(carpeta, "1_fecha_hora.txt"), "w", encoding="utf-8") as f:
        f.write(f"Trámite usado: {tramite}\n\n{texto_fecha}")
    await clic_texto(pg, "Siguiente", espera=30_000)
    await esperar_carga(pg, 3000)
    await pg.screenshot(path=os.path.join(carpeta, "2_datos.png"), full_page=True)
    texto = (await pg.evaluate("document.body.innerText")).split("Dirección de Impuestos")[0]
    controles = await pg.evaluate(r"""() => {
        const vis = e => e.offsetParent !== null;
        const etiqueta = e => { if (e.id) { const l = document.querySelector(`label[for="${e.id}"]`); if (l) return l.innerText.trim(); }
            const l2 = e.closest('label'); if (l2) return l2.innerText.trim();
            let p = e.parentElement; for (let i = 0; i < 3 && p; i++, p = p.parentElement) { const t = (p.innerText || '').trim().split('\n')[0]; if (t) return t; } return ''; };
        return [...document.querySelectorAll('input,select,textarea,button,[role=checkbox],[role=combobox]')].filter(vis).map(e => ({
            tag: e.tagName, type: e.type || '', name: e.name || '', id: e.id || '', cls: String(e.className).slice(0, 80),
            placeholder: e.placeholder || '', etiqueta: etiqueta(e).slice(0, 80), texto: (e.innerText || '').trim().slice(0, 60),
            opciones: e.options ? [...e.options].map(o => o.text).slice(0, 40) : [] })); }""")
    captcha = await pg.evaluate(r"""() => !![...document.querySelectorAll('iframe')].find(f => /captcha|recaptcha|hcaptcha|turnstile/i.test(f.src))
        || /captcha|no soy un robot/i.test(document.body.innerText)""")
    import json
    with open(os.path.join(carpeta, "2_datos.json"), "w", encoding="utf-8") as f:
        json.dump({"tramite": tramite, "captcha": captcha, "texto": texto, "controles": controles}, f, ensure_ascii=False, indent=1)
    log(f"Reconocimiento guardado: {len(controles)} controles, captcha={captcha}. NO escribí ni envié nada.")
    return True


# ---------------- ciclo principal ----------------
async def main():
    from playwright.async_api import async_playwright
    fin = time.time() + DURACION_MIN * 60
    recon_hecho = False
    ultimo_push = 0.0
    log(f"Vigilante en la nube: {DURACION_MIN:.0f} min, ciudad {CIUDAD}, reconocimiento={'sí' if RECON else 'no'}")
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
                    if tramite:
                        log(f"Revisión {n}: ¡APARECE MEDELLÍN! {tramite}")
                        if time.time() - ultimo_push > 600:
                            foto = await captura(pg, "medellin")
                            push("¡Hay cupo DIAN Medellín!" if es_vehiculo else "DIAN Medellín: apareció un trámite",
                                 "Detectado desde la nube. Entra ya a agendamiento.dian.gov.co (o mira la ventana del vigilante en tu Mac).",
                                 foto=foto)
                            ultimo_push = time.time()
                    else:
                        log(f"Revisión {n}: trámites de otras ciudades -> {lista}")
                        if RECON and not recon_hecho:
                            otro = next((t for t in tramites if RE_VEHICULO.search(t)), tramites[0])
                            log(f"Reconocimiento con: {otro[:80]}")
                            try:
                                dia, extra = await dejar_listo(pg, otro, "Cali|Manizales|Bucaramanga|Bogot")
                                log(f"Fecha/hora elegidas en el ensayo: día {dia}, {extra}")
                                recon_hecho = await reconocer_pantalla_datos(pg, otro)
                            except Exception as e:  # noqa: BLE001
                                await captura(pg, "error_reconocimiento")
                                log(f"Reconocimiento incompleto ({type(e).__name__}: {str(e)[:150]}). Captura guardada.")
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
