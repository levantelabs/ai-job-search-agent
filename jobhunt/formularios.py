"""Leer, rellenar y enviar formularios de candidatura (Ashby, Greenhouse, Lever) con un navegador real.

Cada formulario se convierte en una lista de «campos» (pregunta, tipo, opciones, obligatorio) que Claude
contesta; luego se rellena con esas respuestas. No hay ningún truco contra CAPTCHAs: si aparece uno, el
envío se para y espera a que lo resuelvas tú en la ventana del navegador.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .db import normalize

log = logging.getLogger(__name__)

ATS_SOPORTADOS = ("ashby", "greenhouse", "lever", "teamtailor", "personio")

# Tipos de campo: texto, parrafo, archivo, opcion (una), multiple (varias), casilla (sí/no), combo (desplegable
# con opciones), combo_busqueda (hay que escribir y elegir, p. ej. ciudad).
TIPOS_CON_OPCIONES = {"opcion", "multiple", "combo"}
SEP_LIBRE = " :: "   # en un desplegable: «opción :: texto del cuadro Please specify»

_EXTRAER_JS = r"""
() => {
  const QL = '.application-label, .ashby-application-form-question-title, label[id$="-label"], legend, label.label, .label';
  const clean = s => (s || '').replace(/[*✱]/g, ' ').replace(/\s+/g, ' ').trim();
  const visible = e => !!(e.offsetParent || e.getClientRects().length);
  const contenedor = e => {
    let n = e.parentElement;
    for (let i = 0; i < 9 && n && n !== document.body; i++, n = n.parentElement) {
      if (n.matches('.ashby-application-form-field-entry, .application-question')) return n;
      if (n.tagName === 'FIELDSET' && n.querySelector(QL)) return n;   // un fieldset sin título solo agrupa opciones
      if (n.tagName === 'FORM') break;
      const qs = n.querySelectorAll(QL);
      if (qs.length > 1) break;                      // ya abarca varias preguntas: no es el contenedor de esta
      if (qs.length === 1 && !qs[0].contains(e)) return n;
    }
    return e.parentElement;
  };
  const etiqueta = (e, cont) => {
    const ids = (e.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    let t = ids.map(i => document.getElementById(i)).filter(Boolean).map(x => x.innerText).join(' ');
    if (!t && e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l) t = l.innerText; }
    if (!t && cont) { const q = cont.querySelector(QL); if (q) t = q.innerText; }
    if (!t && cont && e.type !== 'radio' && e.type !== 'checkbox') { const l = cont.querySelector('label'); if (l) t = l.innerText; }
    return clean(t || e.getAttribute('aria-label') || e.placeholder || '');
  };
  const requerido = (e, cont) => {
    if (e.required || e.getAttribute('aria-required') === 'true') return true;
    if (!cont) return false;
    const q = cont.querySelector(QL);
    return !!(cont.querySelector('.required, [class*="_required_"]') || (q && /[*✱]/.test(q.innerText)));
  };
  const descripcion = cont => {
    const d = cont && cont.querySelector('.ashby-application-form-question-description, [id$="-description"]');
    return d ? clean(d.innerText).slice(0, 400) : '';
  };
  const textoOpcion = o => {
    const l = o.closest('label') || (o.id && document.querySelector(`label[for="${CSS.escape(o.id)}"]`));
    return clean(l ? l.innerText : (o.value || ''));
  };

  const campos = [];
  const vistos = new Set();
  let n = 0;
  const add = (c, els) => { c.jh = 'f' + (n++); els.forEach(x => x.setAttribute('data-jh', c.jh)); campos.push(c); };

  const ctrls = document.querySelectorAll('input, textarea, select');
  for (const e of ctrls) {
    if (vistos.has(e)) continue;
    const t = (e.type || '').toLowerCase();
    if (t === 'hidden' || t === 'submit' || t === 'button' || e.disabled) continue;
    if (/recaptcha|h-captcha|hcaptcha/.test(e.name + e.id + e.className)) continue;
    const ck = e.closest('[id*="cookie" i], [class*="cookie" i], [data-controller*="cookie" i]');
    if (ck && ck !== document.body && !ck.querySelector('input[type=file]')) continue;  // el aviso de cookies no se toca
    if (e.matches('[data-common--dropdown-target="hiddenInput"]')) continue;  // Teamtailor: control de validación del desplegable
    if (/requiredInput|iti__(?!tel-input)/.test(String(e.className)) || e.closest('.iti__dropdown-content, .iti__country-container')) continue;
    if (e.closest('[data-jh]') && !e.matches('input[type=file]')) continue;
    const cont = contenedor(e);
    const base = { etiqueta: etiqueta(e, cont), obligatorio: requerido(e, cont), descripcion: descripcion(cont), opciones: [] };

    if (t === 'file') {
      if (e.closest('[class*="autofill"]')) continue;  // Ashby: «autorrellenar desde el CV», no es el CV
      if (!base.etiqueta || /^(attach|upload|browse|choose|drop|adjuntar|subir)/i.test(base.etiqueta)) {
        const h = (e.id || e.name || '').replace(/[_-]+/g, ' ');
        base.etiqueta = /resume|cv/i.test(h) ? 'Resume/CV' : /cover/i.test(h) ? 'Cover Letter' : (h || base.etiqueta);
      }
      add({ ...base, tipo: 'archivo' }, [e]);
      continue;
    }

    if (t === 'radio' || t === 'checkbox') {
      let grupo = e.name ? [...document.querySelectorAll(`input[type="${t}"][name="${CSS.escape(e.name)}"]`)] : [e];
      // Varias casillas sueltas (cada una con su nombre) bajo una misma pregunta: es una pregunta de varias opciones.
      const titulo = cont && cont.querySelector(QL);
      if (t === 'checkbox' && grupo.length === 1 && titulo && !titulo.contains(e) && !(e.closest('label') || e).contains(titulo)) {
        const hermanas = [...cont.querySelectorAll('input[type="checkbox"]')].filter(x => !x.disabled && !vistos.has(x));
        if (hermanas.length > 1) { grupo = hermanas; base.etiqueta = clean(titulo.innerText); }
      }
      grupo.forEach(x => vistos.add(x));
      // La etiqueta propia de un botón es la opción («Yes»), no la pregunta: esa está en el título del grupo.
      if (grupo.length > 1 && grupo.some(x => textoOpcion(x) === base.etiqueta)) {
        let g = e.closest('fieldset') || cont;
        for (let i = 0; i < 6 && g && !grupo.every(x => g.contains(x)); i++) g = g.parentElement;
        const t2 = g && [...g.querySelectorAll(QL + ', label')].find(q => !grupo.some(x => q.contains(x) || q.htmlFor === x.id) && clean(q.innerText));
        if (t2) { base.etiqueta = clean(t2.innerText); base.obligatorio = base.obligatorio || /[*✱]/.test(t2.innerText); }
      }
      // Ashby: las preguntas de sí/no son una casilla oculta con dos botones «Yes» / «No».
      const botones = cont ? [...cont.querySelectorAll('button')].filter(b => /^(yes|no|sí|si)$/i.test(clean(b.innerText))) : [];
      if (botones.length >= 2) {
        const c = { ...base, tipo: 'opcion', control: 'botones' };
        if (!c.etiqueta || c.etiqueta === textoOpcion(e)) c.etiqueta = etiqueta(e, cont);
        add(c, [e]);
        botones.forEach((b, i) => { b.setAttribute('data-jh', c.jh + '-o' + i); c.opciones.push(clean(b.innerText)); });
        continue;
      }
      if (grupo.length === 1 && t === 'checkbox') {
        const txt = textoOpcion(e);
        const c = { ...base, tipo: 'casilla', control: 'casilla' };
        if (!c.etiqueta) c.etiqueta = txt;
        else if (txt && txt !== c.etiqueta) c.descripcion = (c.descripcion + ' ' + txt).trim();
        add(c, [e]);
        continue;
      }
      const c = { ...base, tipo: t === 'radio' ? 'opcion' : 'multiple', control: t };
      add(c, []);
      grupo.forEach((x, i) => { x.setAttribute('data-jh', c.jh + '-o' + i); c.opciones.push(textoOpcion(x)); });
      continue;
    }

    if (e.tagName === 'SELECT') {
      const c = { ...base, tipo: 'opcion', control: 'select' };
      c.opciones = [...e.options].filter(o => o.value !== '' && !/^(select|choose|click here|selecciona)/i.test(o.text.trim())).map(o => clean(o.text));
      add(c, [e]);
      continue;
    }

    if (e.getAttribute('role') === 'combobox') {
      add({ ...base, tipo: 'combo', control: 'combo' }, [e]);
      continue;
    }

    if (!visible(e)) continue;
    const tipo = e.tagName === 'TEXTAREA' ? 'parrafo' : 'texto';
    const extra = cont && cont.querySelector('.dropdown-results, [class*="autocomplete"], [class*="location"]') && /location|ubicaci|city|ciudad/i.test(base.etiqueta) ? 'combo_busqueda' : tipo;
    add({ ...base, tipo: extra, control: extra === 'combo_busqueda' ? 'busqueda' : 'texto', formato: t }, [e]);
  }
  for (const c of campos) {  // Teamtailor y Personio dicen «Required» con letra dentro de la etiqueta
    if (/^required\b|\brequired\)?$/i.test(c.etiqueta)) {
      c.obligatorio = true;
      c.etiqueta = c.etiqueta.replace(/^required\b\.?\s*|\s*\(?required\)?$/ig, '') || c.etiqueta;
    }
  }
  return campos;
}
"""

_OPCIONES_VISIBLES_JS = r"""
() => [...document.querySelectorAll('[role="option"], .dropdown-results > *')]
  .filter(o => (o.offsetParent || o.getClientRects().length) && !o.closest('.iti__dropdown-content, .iti__country-list'))
  .map(o => (o.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean)
"""

_EXITO = re.compile(
    r"thank(s| you)[^.\n]{0,40}(appl|interest|submitt)|application (has been |was |is )?(submitted|received|complete)"
    r"|we('ve| have) received your application|successfully (submitted|applied)|gracias por (tu|su) (candidatura|solicitud)"
    r"|candidatura (enviada|recibida)|vielen dank f(ü|ue)r ihre bewerbung|merci pour votre candidature",
    re.I,
)
_URL_EXITO = re.compile(r"/(confirmation|thanks|thank[-_]?you|success|submitted)(?:[/?#]|$)", re.I)


@dataclass
class Campo:
    clave: str
    etiqueta: str
    tipo: str
    obligatorio: bool = False
    opciones: list[str] = field(default_factory=list)
    descripcion: str = ""
    control: str = ""
    formato: str = ""
    jh: str = ""

    def publico(self) -> dict[str, Any]:
        """Lo que se guarda y se manda a Claude (sin detalles internos del navegador)."""
        d = asdict(self)
        for k in ("jh", "control", "formato"):
            d.pop(k)
        return d


class ErrorFormulario(Exception):
    pass


class CaptchaPendiente(ErrorFormulario):
    pass


# ------------------------------------------------------------------ utilidades puras (con tests)
def clave_de(etiqueta: str) -> str:
    return normalize(etiqueta)[:120] or "sin etiqueta"


def asignar_claves(raw: list[dict[str, Any]]) -> list[Campo]:
    campos, usadas = [], {}
    for r in raw:
        base = clave_de(r.get("etiqueta", "")) + ("" if r.get("tipo") != "archivo" else " (archivo)")
        usadas[base] = usadas.get(base, 0) + 1
        clave = base if usadas[base] == 1 else f"{base} #{usadas[base]}"
        campos.append(Campo(clave=clave, **{k: v for k, v in r.items() if k in Campo.__dataclass_fields__}))
    return campos


def mejor_opcion(deseada: str, opciones: list[str], minimo: float = 0.62) -> str | None:
    """La opción que mejor encaja con la respuesta. Exacta > contenida > parecida."""
    if not opciones:
        return None
    d = normalize(deseada)
    for o in opciones:
        if normalize(o) == d:
            return o
    for o in opciones:
        no = normalize(o)
        if d and no and (no.startswith(d + " ") or d.startswith(no + " ")):
            return o
    puntuadas = sorted(((SequenceMatcher(None, d, normalize(o)).ratio(), o) for o in opciones), reverse=True)
    return puntuadas[0][1] if puntuadas[0][0] >= minimo else None


def es_si(valor: str) -> bool:
    return normalize(valor) in {"si", "yes", "true", "1", "acepto", "x", "checked", "marcar"}


def es_exito(url: str, texto: str) -> bool:
    return bool(_URL_EXITO.search(url or "")) or bool(_EXITO.search(texto or ""))


class EnvioSinConfirmar(ErrorFormulario):
    """Se pulsó «Enviar» pero no hay prueba de que llegara. No se reintenta sola: podría duplicar la candidatura."""


# ------------------------------------------------------------------ navegador
class Navegador:
    """Un Chromium para toda una tanda. visible=True para poder resolver CAPTCHAs a mano."""

    def __init__(self, visible: bool = False, perfil_dir: Path | None = None):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        args = {"headless": not visible, "locale": "en-US", "viewport": {"width": 1280, "height": 900}}
        arranque = []
        if visible:
            # Con ventana, la página ocupa lo que mida la ventana: un tamaño fijo más alto que la pantalla
            # deja el botón de enviar fuera de alcance.
            args.pop("viewport")
            args["no_viewport"] = True
            arranque = ["--start-maximized"]
        if perfil_dir:
            perfil_dir.mkdir(parents=True, exist_ok=True)
            self.ctx = self._pw.chromium.launch_persistent_context(str(perfil_dir), args=arranque, **args)
            self._browser = None
        else:
            self._browser = self._pw.chromium.launch(headless=args.pop("headless"), args=arranque)
            self.ctx = self._browser.new_context(**args)

    def pagina(self):
        return self.ctx.new_page()

    def cerrar(self) -> None:
        try:
            self.ctx.close()
            if self._browser:
                self._browser.close()
        finally:
            self._pw.stop()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cerrar()


def url_formulario(job: dict) -> str:
    """Dirección donde está de verdad el formulario. Las webs de empresa (databricks.com, mongodb.com…) incrustan
    el de Greenhouse en un iframe que el lector no ve: se abre el formulario incrustado directamente."""
    url = job.get("apply_url") or ""
    if job.get("ats") == "greenhouse" and "greenhouse.io" not in url \
            and job.get("ats_slug") and job.get("ats_job_id"):
        return f"https://job-boards.greenhouse.io/embed/job_app?for={job['ats_slug']}&token={job['ats_job_id']}"
    if job.get("ats") == "teamtailor" and "/applications/new" not in url:
        return url.split("?")[0].rstrip("/") + "/applications/new"   # en la oferta sale en un panel lateral
    if job.get("ats") == "personio" and not re.search(r"/apply\b|#apply", url):
        return url + "#apply"
    return url


def abrir(page, url: str) -> None:
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    try:
        page.wait_for_load_state("networkidle", timeout=15_000)
    except Exception:
        pass
    # Aviso de cookies: se rechazan las no necesarias (además, tapa el formulario).
    rechazar = page.get_by_role("button", name=re.compile(r"^(decline|reject|refuse)\b|only necessary|necessary only", re.I)).filter(visible=True)
    if rechazar.count():
        try:
            rechazar.first.click(timeout=4_000)
        except Exception:
            pass
    # Greenhouse (portal nuevo) y algunos Lever enseñan la oferta y un botón «Apply» antes del formulario.
    if not page.locator("input[type=file]").count():
        for txt in ("Apply for this job", "Apply now", "Apply"):
            b = page.get_by_role("button", name=txt, exact=True)
            if not b.count():
                b = page.get_by_role("link", name=txt, exact=True)
            if b.count():
                try:
                    b.first.click(timeout=5_000)
                    page.wait_for_timeout(1_500)
                except Exception:
                    pass
                break
    try:  # Ashby y otras SPA pintan el formulario después de cargar: sin esta espera sale «no hay formulario»
        page.wait_for_selector("input[type=file], form input, form textarea", timeout=20_000)
    except Exception:
        pass


_LISTA_PAGINADA = re.compile(r"school|universit|college|discipline", re.I)


def extraer(page) -> list[Campo]:
    campos = asignar_claves(page.evaluate(_EXTRAER_JS))
    if not campos:
        raise ErrorFormulario("No se encontró ningún formulario en la página")
    for c in campos:  # los desplegables solo enseñan sus opciones al abrirlos
        if c.tipo == "combo":
            c.opciones = _leer_opciones_combo(page, c)
            if c.opciones and len(c.opciones) % 100 == 0 and _LISTA_PAGINADA.search(c.etiqueta):
                c.opciones = []  # Greenhouse da las universidades de 100 en 100: hay que escribir y buscar
            if not c.opciones:
                c.tipo = "combo_busqueda"
    return campos


def _leer_opciones_combo(page, c: Campo) -> list[str]:
    el = page.locator(f'[data-jh="{c.jh}"]').first
    try:
        el.click(timeout=3_000)
        page.wait_for_timeout(400)
        opciones = page.evaluate(_OPCIONES_VISIBLES_JS)
        el.press("Escape")
        return list(dict.fromkeys(opciones))[:400]
    except Exception:
        return []


def rellenar(page, campos: list[Campo], respuestas: dict[str, dict], archivos: dict[str, Path]) -> list[str]:
    """Rellena el formulario. Devuelve los problemas encontrados (vacío = todo bien).
    respuestas: clave -> {"accion": "rellenar"|"omitir", "valor": ...}"""
    problemas = []
    for c in campos:
        r = respuestas.get(c.clave)
        if not r or r.get("accion") != "rellenar":
            if c.obligatorio:
                problemas.append(f"Obligatoria sin respuesta: «{c.etiqueta}»")
            continue
        valor = str(r.get("valor", "")).strip()
        try:
            _rellenar_campo(page, c, valor, archivos)
        except Exception as e:  # sigue con el resto para ver todos los fallos de una vez
            problemas.append(f"«{c.etiqueta}»: {e}")
    return problemas


def _marcar(o) -> None:
    """Marca una casilla u opción. Si algo tapa el control (Teamtailor lo pinta en su etiqueta), pulsa la etiqueta."""
    try:
        o.check(force=True, timeout=4_000)
    except Exception:
        o.evaluate("e => (e.closest('label') || document.querySelector(`label[for=\"${CSS.escape(e.id)}\"]`) || e).click()")
        if not o.is_checked():
            raise ErrorFormulario("no se pudo marcar la opción")


def _rellenar_campo(page, c: Campo, valor: str, archivos: dict[str, Path]) -> None:
    el = page.locator(f'[data-jh="{c.jh}"]').first
    if c.tipo == "archivo":
        ruta = archivos.get(valor)
        if not ruta or not ruta.exists():
            raise ErrorFormulario(f"no hay archivo «{valor}»")
        el.set_input_files(str(ruta))
        page.wait_for_timeout(1_500)  # Ashby y Greenhouse procesan el CV al subirlo
        return
    if c.tipo in ("texto", "parrafo"):
        pista = ((el.get_attribute("placeholder") or "") + " " + (el.get_attribute("type") or "")).lower()
        if "date" in pista and el.get_attribute("type") != "date":
            # Selector de fecha (Ashby): solo acepta una fecha tecleada, no una frase.
            m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", valor)
            if not m:
                raise ErrorFormulario(f"pide una fecha y la respuesta es «{valor}»: ponla como AAAA-MM-DD")
            el.click()
            el.press_sequentially(f"{m.group(2)}/{m.group(3)}/{m.group(1)}", delay=40)
            el.press("Enter")
            page.wait_for_timeout(300)
            if not el.input_value().strip():
                raise ErrorFormulario("no se pudo escribir la fecha")
            return
        el.fill(valor)
        return
    if c.tipo == "casilla":
        if es_si(valor):
            _marcar(el)
        return
    if c.tipo == "opcion" and c.control == "select":
        op = mejor_opcion(valor, c.opciones)
        if not op:
            raise ErrorFormulario(f"«{valor}» no es ninguna de las opciones")
        el.select_option(label=op)
        return
    if c.tipo in ("opcion", "multiple"):
        elegidas = [v for v in re.split(r"\s*\|\s*", valor) if v] if c.tipo == "multiple" else [valor]
        for v in elegidas:
            op = mejor_opcion(v, c.opciones)
            if not op:
                raise ErrorFormulario(f"«{v}» no es ninguna de las opciones")
            o = page.locator(f'[data-jh="{c.jh}-o{c.opciones.index(op)}"]').first
            lista = page.locator('[data-controller~="common--dropdown"]').filter(has=o)
            if not lista.count():  # las casillas reales pueden estar al lado del desplegable, en el mismo grupo
                lista = page.locator('fieldset').filter(has=o).locator('[data-controller~="common--dropdown"]')
            if lista.count():  # Teamtailor: lista desplegable de varias opciones; hay que abrirla y pulsar
                if not lista.first.locator('[role="menuitemcheckbox"]').first.is_visible():
                    lista.first.locator('[aria-haspopup="menu"]').first.click()
                    page.wait_for_timeout(400)
                b = lista.first.locator('[role="menuitemcheckbox"]').filter(has_text=re.compile(r"^\s*" + re.escape(op) + r"\s*$")).first
                if b.get_attribute("aria-checked") != "true":
                    b.click()
                page.wait_for_timeout(300)
                page.keyboard.press("Escape")
                continue
            if c.control == "botones":
                o.click()
            else:
                _marcar(o)
        return
    if c.tipo in ("combo", "combo_busqueda"):
        # «opción :: texto libre»: Greenhouse abre un cuadro «Please specify» al elegir ciertas opciones.
        valor, _, libre = valor.partition(SEP_LIBRE)
        valor, libre = valor.strip(), libre.strip()
        el.click()
        el.fill("")
        texto = mejor_opcion(valor, c.opciones) or valor
        el.press_sequentially(texto[:60], delay=25)
        page.wait_for_timeout(1_200 if c.tipo == "combo_busqueda" else 500)
        visibles = page.evaluate(_OPCIONES_VISIBLES_JS)
        for _ in range(20):  # algunas listas se piden al servidor al escribir
            if visibles:
                break
            page.wait_for_timeout(500)
            visibles = page.evaluate(_OPCIONES_VISIBLES_JS)
        if c.tipo == "combo":
            op = mejor_opcion(texto, visibles, minimo=0.4)
        elif _LISTA_PAGINADA.search(c.etiqueta):
            op = mejor_opcion(texto, visibles, minimo=0.95)  # una universidad parecida no vale
        else:
            op = visibles[0] if visibles else None  # ciudades: la primera sugerencia
        if not op:
            raise ErrorFormulario(f"no aparece ninguna opción para «{texto}»")
        # Solo opciones a la vista y nunca las del selector de prefijo telefónico («No» casaba con «Norway»).
        opciones = page.locator('[role="option"]:not([class*="iti__"]), .dropdown-results > *').filter(visible=True)
        exacta = opciones.filter(has_text=re.compile(r"^\s*" + re.escape(op) + r"\s*$"))
        (exacta if exacta.count() else opciones.filter(has_text=op)).first.click()
        if libre:
            cuadro = page.locator(f'[id="{el.get_attribute("id")}-freeform"]')
            cuadro.wait_for(state="visible", timeout=5_000)
            cuadro.fill(libre)
        return
    raise ErrorFormulario(f"tipo de campo no soportado: {c.tipo}")


def boton_enviar(page):
    for sel in ("#btn-submit", "button[type=submit]", "input[type=submit]"):
        loc = page.locator(sel).filter(visible=True)
        if loc.count():
            return loc.last
    loc = page.get_by_role("button", name=re.compile(r"submit( application)?|send application|enviar", re.I))
    if loc.count():
        return loc.last
    raise ErrorFormulario("No encuentro el botón de enviar")


_AVISO_ASHBY = re.compile(r"^\s*Success\s*$", re.M)  # título del aviso de Ashby tras enviar


def hay_captcha(page) -> bool:
    for f in page.frames:
        u = f.url or ""
        if ("recaptcha/api2/bframe" in u or "hcaptcha.com" in u and "frame=challenge" in u):
            try:
                if f.frame_element().is_visible():
                    return True
            except Exception:
                pass
    return False


def pide_codigo(page) -> bool:
    return bool(re.search(r"verification code was sent|enter the \d+-character code|security code", _texto(page), re.I))


def errores_visibles(page) -> list[str]:
    return page.evaluate(r"""
      () => [...document.querySelectorAll('[aria-invalid="true"], .error, .error-message, [class*="errorMessage"], [class*="_error_"], .field-error')]
        .filter(e => (e.offsetParent || e.getClientRects().length) && (e.innerText || '').trim())
        .map(e => e.innerText.replace(/\s+/g, ' ').trim()).filter((v, i, a) => a.indexOf(v) === i).slice(0, 10)
    """)


def _esperar_turnstile(page, espera_seg: int) -> None:
    """Personio no deja pulsar «Enviar» hasta pasar la comprobación de Cloudflare. Esa la hace el usuario en la ventana."""
    if boton_enviar(page).is_enabled() or not any("challenges.cloudflare.com" in (f.url or "") for f in page.frames):
        return
    if espera_seg:
        log.warning("Comprobación de Cloudflare: complétala en la ventana (%s s)", espera_seg)
    for _ in range(espera_seg):
        page.wait_for_timeout(1_000)
        if boton_enviar(page).is_enabled():
            return
    raise CaptchaPendiente("El portal pide una comprobación de Cloudflare antes de enviar: hay que completarla a mano")


def enviar(page, espera_captcha_seg: int = 0, timeout_seg: int = 25, pulsar: bool = True) -> str:
    """Pulsa «Enviar» y comprueba el resultado. Devuelve 'enviada' o lanza ErrorFormulario/CaptchaPendiente.
    Con pulsar=False no toca el botón: espera a que el usuario revise el formulario y lo envíe él en la ventana."""
    url_antes = page.url
    # Muchas páginas ya dicen «thank you for your interest…» antes de enviar: esa frase sola no prueba nada.
    frase_previa = bool(_EXITO.search(_texto(page)))
    respuestas: list = []
    if pulsar:
        _esperar_turnstile(page, espera_captcha_seg)
        page.on("response", lambda r: respuestas.append(r) if r.request.method == "POST" else None)
        boton_enviar(page).click()
    fin = time.time() + timeout_seg
    aviso_captcha = False
    while time.time() < fin:
        page.wait_for_timeout(1_000)
        cambio_url = page.url != url_antes
        if _URL_EXITO.search(page.url if cambio_url else ""):
            return "enviada"
        if _EXITO.search(_texto(page)) and not errores_visibles(page) \
                and (not frase_previa or cambio_url or not _boton_visible(page)):
            return "enviada"
        if pulsar and not _boton_visible(page) and not hay_captcha(page) and page.locator("[class*='ashby-application-form-success']").count():
            return "enviada"  # Ashby: aviso verde con el texto que cada empresa quiera (Manychat: «just landed»)
        if _AVISO_ASHBY.search(_texto(page)) and not _boton_visible(page) and not errores_visibles(page):
            return "enviada"
        if not pulsar:
            continue  # CAPTCHA o código incluidos: todo lo hace el usuario en la ventana
        if re.search(r"verify your email", _texto(page), re.I) and not _boton_visible(page):
            # Teamtailor: la solicitud queda a medias hasta que el usuario pulse el enlace que le llega al correo.
            raise EnvioSinConfirmar("Falta un paso: abre el correo «Complete the application for…» y pulsa «Complete application»")
        if pide_codigo(page):
            # Greenhouse manda un código al correo «para confirmar que eres una persona»: lo teclea el usuario.
            if not espera_captcha_seg:
                raise CaptchaPendiente("El formulario pide un código de verificación enviado a tu correo: "
                                       "envíala con el navegador visible y escríbelo tú")
            if not aviso_captcha:
                log.warning("Código de verificación: escríbelo en la ventana y pulsa «Submit» (%s s)", espera_captcha_seg)
                fin = time.time() + espera_captcha_seg
                aviso_captcha = True
            continue
        if hay_captcha(page):
            if not espera_captcha_seg:
                raise CaptchaPendiente("El formulario pide resolver un CAPTCHA")
            if not aviso_captcha:
                log.warning("CAPTCHA en pantalla: resuélvelo en la ventana del navegador (%s s)", espera_captcha_seg)
                fin = time.time() + espera_captcha_seg
                aviso_captcha = True
    if not pulsar:
        raise ErrorFormulario("No se vio la confirmación: no pulsaste «Enviar» a tiempo o el formulario dio un error")
    errores = errores_visibles(page)
    if errores:
        raise ErrorFormulario("El formulario no se envió: " + " · ".join(errores))
    if hay_captcha(page) or pide_codigo(page):
        raise CaptchaPendiente("CAPTCHA o código de verificación sin resolver")
    raise EnvioSinConfirmar("Se pulsó «Enviar» pero no apareció la confirmación. Mira tu correo o la web de la "
                            "empresa antes de reintentar: puede que sí haya llegado." + _dicho_por_el_portal(page, respuestas))


def _dicho_por_el_portal(page, respuestas: list) -> str:
    """Lo que contestó el propio portal al pulsar «Enviar», para saber por qué no salió."""
    sitio = urlparse(page.url).netloc
    dichos = []
    for r in respuestas:
        if urlparse(r.url).netloc != sitio:
            continue
        try:
            cuerpo = r.text()[:400]
        except Exception:
            cuerpo = "(sin cuerpo)"
        dichos.append(f"{r.status} {urlparse(r.url).path}?{urlparse(r.url).query[:60]} {cuerpo}")
    return " El portal contestó: " + (" | ".join(dichos[-4:]) or "nada")


def _texto(page) -> str:
    try:
        return page.inner_text("body")[:20_000]
    except Exception:  # la página está navegando
        return ""


def _boton_visible(page) -> bool:
    try:
        boton_enviar(page)
        return True
    except Exception:
        return False


def pdf_desde_html(nav: Navegador, html: str, destino: Path) -> Path:
    destino.parent.mkdir(parents=True, exist_ok=True)
    page = nav.pagina()
    try:
        page.set_content(html, wait_until="load")
        page.pdf(path=str(destino), format="A4", print_background=True,
                 margin={"top": "14mm", "bottom": "14mm", "left": "16mm", "right": "16mm"})
    finally:
        page.close()
    return destino
