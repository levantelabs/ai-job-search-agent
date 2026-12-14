"""Envío automático de candidaturas: preparar → (tu visto bueno) → enviar, con límites y registro de todo.

preparar  Genera CV y carta si faltan, los pasa a PDF, lee el formulario de la empresa (sin rellenar nada) y
          Claude propone una respuesta por campo. Lo que Claude no puede saber por tu perfil queda como
          «necesita datos»: lo contestas una vez y se reutiliza en todas las candidaturas.
enviar    Abre el formulario en un navegador real, lo rellena con el plan aprobado, guarda una captura y lo
          envía. Respeta un tope diario y por empresa. Si aparece un CAPTCHA, espera a que lo resuelvas tú.
"""
from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import markdown as md
from jinja2 import Environment, FileSystemLoader

from . import formularios as fm
from .ai import AI
from .config import PERFIL_DIR, Config, load_perfil
from .db import DB, normalize
from .pipeline import generate_documents

log = logging.getLogger(__name__)

@dataclass
class Progress:
    running: bool = False
    phase: str = ""
    message: str = ""
    stats: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        s = ", ".join(f"{n} {k}" for k, n in self.stats.items()) or "nada que hacer"
        return s + (f" · {len(self.errors)} avisos" if self.errors else "")


PROGRESS = Progress()
LOCK = threading.Lock()  # un solo navegador trabajando a la vez
_TEMPLATES = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=True)


# ------------------------------------------------------------------ documentos en PDF
def nombre_candidato(perfil: str) -> str:
    m = re.search(r"^-\s*Nombre:\s*(.+)$", perfil, re.M)
    return m.group(1).strip() if m else "Candidato"


def _slug_archivo(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_") or "doc"


def html_documento(markdown_text: str, titulo: str) -> str:
    import html as html_lib
    html = md.markdown(html_lib.escape(markdown_text, quote=False), extensions=["extra", "sane_lists"])
    return _TEMPLATES.get_template("imprimir.html").render(html=html, titulo=titulo)


def preparar_archivos(cfg: Config, nav: fm.Navegador, job: dict, docs: dict[str, str], perfil: str) -> dict[str, Path]:
    carpeta = cfg.envio.carpeta / str(job["id"])
    nombre = _slug_archivo(nombre_candidato(perfil))
    archivos: dict[str, Path] = {}
    if cfg.envio.cv_adaptado and docs.get("cv"):
        archivos["cv"] = fm.pdf_desde_html(nav, html_documento(docs["cv"], "CV"), carpeta / f"{nombre}_CV.pdf")
    else:
        base = PERFIL_DIR / "cv.pdf"
        if not base.exists():
            raise fm.ErrorFormulario("Falta perfil/cv.pdf (o activa envio.cv_adaptado)")
        archivos["cv"] = base
    if docs.get("carta"):
        archivos["carta"] = fm.pdf_desde_html(nav, html_documento(docs["carta"], "Cover letter"),
                                              carpeta / f"{nombre}_Cover_Letter.pdf")
    return archivos


def archivos_existentes(cfg: Config, job_id: int, perfil: str) -> dict[str, Path]:
    carpeta = cfg.envio.carpeta / str(job_id)
    nombre = _slug_archivo(nombre_candidato(perfil))
    out = {"cv": carpeta / f"{nombre}_CV.pdf", "carta": carpeta / f"{nombre}_Cover_Letter.pdf"}
    if not cfg.envio.cv_adaptado:
        out["cv"] = PERFIL_DIR / "cv.pdf"
    return {k: v for k, v in out.items() if v.exists()}


# ------------------------------------------------------------------ plan: respuestas por campo
def validar_plan(campos: list[dict], propuestas: list[dict], guardadas: dict[str, str],
                 archivos: set[str]) -> list[dict]:
    """Une campos y respuestas de Claude, aplica tus respuestas guardadas (mandan sobre las de Claude) y
    comprueba en código lo comprobable: opciones que existen, archivos que hay, obligatorias contestadas."""
    por_clave = {p["clave"]: p for p in propuestas}
    guardadas_norm = {normalize(k): v for k, v in guardadas.items()}
    plan = []
    for c in campos:
        p = dict(por_clave.get(c["clave"]) or {"accion": "omitir", "valor": "", "origen": "ninguno",
                                                 "comentario": "Claude no contestó este campo"})
        g = guardadas_norm.get(normalize(c["etiqueta"])) if normalize(c["etiqueta"]) else None
        # Una respuesta guardada no pisa un desplegable donde no existe como opción (p. ej. la URL de LinkedIn
        # guardada frente a «¿cómo nos conociste?» con la opción «LinkedIn»).
        if g is not None and c["tipo"] != "archivo" and not (c.get("opciones") and g not in c["opciones"]):
            p.update(accion="rellenar", valor=g, origen="respuesta_guardada", comentario="")
        # El CV se adjunta siempre que el formulario lo admita, lo marque o no como obligatorio.
        if c["tipo"] == "archivo" and p["accion"] != "rellenar" and "cv" in archivos \
                and re.search(r"resume|\bcv\b|curr[ií]cul|lebenslauf", c["etiqueta"], re.I) \
                and not re.search(r"cover|carta|motivation", c["etiqueta"], re.I):
            p.update(accion="rellenar", valor="cv", origen="documento", comentario="")
        p.update(clave=c["clave"], etiqueta=c["etiqueta"], tipo=c["tipo"], obligatorio=c["obligatorio"],
                 opciones=c.get("opciones") or [])
        if p["accion"] == "rellenar":
            error = _comprobar_valor(p, archivos)
            if error:
                p.update(accion="falta_dato", comentario=error)
        if p["accion"] == "falta_dato" and not c["obligatorio"]:
            p.update(accion="omitir", comentario=(p.get("comentario") or "") + " (opcional: se deja en blanco)")
        if p["accion"] == "omitir" and c["obligatorio"]:
            p.update(accion="falta_dato", comentario=p.get("comentario") or "Es obligatoria y no hay respuesta")
        plan.append(p)
    return plan


def _comprobar_valor(p: dict, archivos: set[str]) -> str:
    valor = str(p.get("valor") or "").strip()
    if p["tipo"] == "archivo":
        return "" if valor in archivos else f"No hay archivo «{valor}» para adjuntar"
    if not valor:
        return "Respuesta vacía"
    if p["tipo"] == "casilla":
        p["valor"] = "sí" if fm.es_si(valor) else "no"
        return ""
    if p["tipo"] in ("opcion", "combo") and p["opciones"]:
        valor, _, libre = valor.partition(fm.SEP_LIBRE)   # «opción :: texto libre» (cuadro «Please specify»)
        op = fm.mejor_opcion(valor.strip(), p["opciones"])
        if not op:
            return f"«{valor}» no es una de las opciones"
        p["valor"] = op + (fm.SEP_LIBRE + libre.strip() if libre.strip() else "")
    if p["tipo"] == "multiple":
        partes = [fm.mejor_opcion(v, p["opciones"]) for v in re.split(r"\s*\|\s*", valor) if v]
        if not partes or None in partes:
            return f"«{valor}» no encaja con las opciones"
        p["valor"] = " | ".join(partes)
    return ""


def faltan(plan: list[dict]) -> list[dict]:
    return [p for p in plan if p["accion"] == "falta_dato"]


def guardar_plan(db: DB, job_id: int, url: str, plan: list[dict]) -> None:
    db.save_document(job_id, "formulario", json.dumps(
        {"url": url, "preparado": datetime.now().isoformat(timespec="seconds"), "plan": plan},
        ensure_ascii=False))


def leer_plan(db: DB, job_id: int) -> dict[str, Any] | None:
    raw = db.latest_documents(job_id).get("formulario")
    return json.loads(raw) if raw else None


def hoja_respuestas(cfg: Config, db: DB, job_id: int) -> Path:
    """Para formularios que el navegador automático no puede enviar (hCaptcha de Lever): deja en un .md todas
    las respuestas y la carta, listas para copiar a mano desde el navegador del usuario."""
    job, datos = db.get_job(job_id), leer_plan(db, job_id)
    if not job or not datos:
        raise ValueError("Esta oferta no tiene plan de formulario")
    archivos = archivos_existentes(cfg, job_id, load_perfil())
    carta = db.latest_documents(job_id).get("carta")
    lineas = [f"# {job.get('company')} · {job.get('title')}", "", f"Formulario: {datos['url']}", "",
              "Ábrelo en tu navegador normal (no en la ventana automática) y copia estas respuestas.", ""]
    if archivos:
        lineas += ["Archivos para adjuntar: " + " y ".join(f"`{v}`" for v in archivos.values()), ""]
    for campo in datos["plan"]:
        if campo["tipo"] == "archivo":
            continue
        marca = " *" if campo.get("obligatorio") else ""
        if campo["accion"] == "rellenar":
            valor = "(pega la carta, abajo)" if campo["valor"] == "carta" and carta else campo["valor"]
            lineas += [f"**{campo['etiqueta']}**{marca}", "", str(valor), ""]
        else:
            lineas += [f"**{campo['etiqueta']}**{marca}: en blanco ({(campo.get('comentario') or 'opcional')[:120]})", ""]
    if carta:
        lineas += ["---", "", "## Carta", "", carta, ""]
    carpeta = cfg.envio.carpeta / str(job_id)
    carpeta.mkdir(parents=True, exist_ok=True)
    ruta = carpeta / "respuestas.md"
    ruta.write_text("\n".join(lineas), encoding="utf-8")
    db.set_envio(job_id, "captcha", f"a mano desde tu navegador: hoja de respuestas en {ruta}")
    return ruta


def _estado_tras_plan(cfg: Config, db: DB, job: dict, plan: list[dict]) -> None:
    pendientes = faltan(plan)
    if pendientes:
        db.set_envio(job["id"], "necesita_datos", f"{len(pendientes)} pregunta(s) sin respuesta")
    elif cfg.envio.auto_aprobar_desde is not None and (job.get("score") or 0) >= int(cfg.envio.auto_aprobar_desde):
        db.set_envio(job["id"], "aprobada", f"aprobada sola (nota {job.get('score')})")
    else:
        db.set_envio(job["id"], "lista", "esperando tu visto bueno")


# ------------------------------------------------------------------ preparar
def preparar(cfg: Config, db: DB, job_id: int, nav: fm.Navegador, ai: AI | None = None) -> str:
    job = db.get_job(job_id)
    if not job:
        raise ValueError(f"No existe la oferta {job_id}")
    if job.get("ats") not in cfg.envio.ats or not job.get("apply_url"):
        db.set_envio(job_id, "no_soportado", f"formulario de {job.get('ats') or 'web desconocida'}: aplica a mano")
        return "no_soportado"
    try:
        comprobar_preparable(job)
    except ValueError:
        return job.get("envio_estado") or "saltada"
    db.set_envio(job_id, "preparando")
    try:
        ai = ai or AI(cfg.modelo, cfg.esfuerzo_puntuacion, cfg.esfuerzo_documentos)
        perfil = load_perfil()
        docs = db.latest_documents(job_id)
        if cfg.envio.cv_adaptado and "cv" not in docs:
            generate_documents(cfg, db, job_id)
            docs = db.latest_documents(job_id)
        archivos = preparar_archivos(cfg, nav, job, docs, perfil)
        page = nav.pagina()
        try:
            fm.abrir(page, fm.url_formulario(job))
            campos = [c.publico() for c in fm.extraer(page)]
        finally:
            page.close()
        guardadas = db.respuestas_guardadas()
        propuesta = ai.form_plan(perfil, job, campos, docs.get("carta", ""), guardadas)
        plan = validar_plan(campos, [r.model_dump() for r in propuesta.respuestas], guardadas, set(archivos))
        guardar_plan(db, job_id, fm.url_formulario(job), plan)
        _estado_tras_plan(cfg, db, db.get_job(job_id), plan)
    except Exception as e:
        log.exception("Error preparando %s", job_id)
        db.set_envio(job_id, "error", f"al preparar: {e}")
    return db.get_job(job_id)["envio_estado"]


def preparar_lote(cfg: Config, db: DB, maximo: int = 20, ids: list[int] | None = None,
                  say: Callable[[str], None] | None = None) -> Progress:
    p = PROGRESS
    with LOCK:
        p.__init__()
        p.running, p.phase = True, "preparar"
        try:
            jobs = [db.get_job(i) for i in ids] if ids else db.candidatas_a_preparar(cfg.envio.nota_minima, cfg.envio.ats)
            jobs = ordenar(cfg, [j for j in jobs if j])[:maximo]
            with fm.Navegador(visible=False) as nav:
                ai = AI(cfg.modelo, cfg.esfuerzo_puntuacion, cfg.esfuerzo_documentos)
                for i, job in enumerate(jobs, 1):
                    p.message = f"Preparando {i}/{len(jobs)}: {job['title']} · {job.get('company')}"
                    (say or log.info)(p.message)
                    estado = preparar(cfg, db, job["id"], nav, ai)
                    p.stats[estado] = p.stats.get(estado, 0) + 1
        except Exception as e:
            log.exception("Fallo preparando el lote")
            p.errors.append(str(e))
        finally:
            p.running, p.phase = False, ""
    return p


def responder(cfg: Config, db: DB, job_id: int, respuestas: dict[str, str], guardar: bool = True) -> list[dict]:
    """Tus respuestas a lo que faltaba. Se guardan para el futuro y se aplican a otras candidaturas pendientes."""
    datos = leer_plan(db, job_id)
    if not datos:
        raise ValueError("Esta oferta no tiene plan de formulario")
    por_clave = {p["clave"]: p for p in datos["plan"]}
    for clave, valor in respuestas.items():
        valor = (valor or "").strip()
        if clave in por_clave and valor and guardar:
            db.guardar_respuesta(por_clave[clave]["etiqueta"], valor)
    aplicar_guardadas(cfg, db, [job_id] + [j["id"] for j in db.jobs_por_envio("necesita_datos")])
    return faltan(leer_plan(db, job_id)["plan"])


def aplicar_guardadas(cfg: Config, db: DB, ids: list[int]) -> int:
    """Revalida planes con las respuestas guardadas. Devuelve cuántas candidaturas quedaron completas."""
    guardadas, perfil, completas = db.respuestas_guardadas(), load_perfil(), 0
    for job_id in dict.fromkeys(ids):
        datos, job = leer_plan(db, job_id), db.get_job(job_id)
        if not datos or job["envio_estado"] not in ("necesita_datos", "lista"):
            continue
        campos = [{k: p[k] for k in ("clave", "etiqueta", "tipo", "obligatorio", "opciones")} for p in datos["plan"]]
        plan = validar_plan(campos, datos["plan"], guardadas, set(archivos_existentes(cfg, job_id, perfil)))
        if plan != datos["plan"]:
            guardar_plan(db, job_id, datos["url"], plan)
        if job["envio_estado"] == "necesita_datos" and not faltan(plan):
            _estado_tras_plan(cfg, db, job, plan)
            completas += 1
    return completas


ESTADOS_ABIERTOS = ("nueva", "interesante")  # aún no has aplicado ni la has descartado


def prioridad(cfg: Config, job: dict) -> int:
    """1 = va primero: empresa prioritaria o ubicación prioritaria (Suiza). 0 = el resto."""
    if (job.get("company") or "").strip().lower() in cfg.prioritarias:
        return 1
    return 1 if re.search(cfg.envio.prioridad_ubicaciones, job.get("location") or "", re.I) else 0


TRAMOS_DIAS = (2, 7, 14, 30)  # antigüedad de la oferta: cuanto más reciente, antes va


def tramo(job: dict, hoy: date | None = None) -> int:
    """0 = publicada hace 2 días o menos … 4 = más de 30 días. Sin fecha de publicación, al final."""
    try:
        dias = ((hoy or date.today()) - date.fromisoformat((job.get("posted_at") or "")[:10])).days
    except ValueError:
        return len(TRAMOS_DIAS) + 1
    return next((i for i, tope in enumerate(TRAMOS_DIAS) if dias <= tope), len(TRAMOS_DIAS))


def ordenar(cfg: Config, jobs: list[dict]) -> list[dict]:
    """Prioritarias primero; dentro, las más recientes (por tramos de antigüedad) y, a igual tramo, mejor nota."""
    return sorted(jobs, key=lambda j: (-prioridad(cfg, j), tramo(j), -(j.get("score") or 0), j["id"]))


def comprobar_preparable(job: dict) -> None:
    """Impide volver a preparar (y por tanto reenviar) algo ya enviado o que ya no está abierto."""
    if job.get("envio_estado") in ("enviada", "enviando", "sin_confirmar"):
        raise ValueError(f"La oferta {job['id']} ya se envió (o está sin confirmar): no se vuelve a preparar")
    if job.get("status") not in ESTADOS_ABIERTOS or job.get("closed_at"):
        raise ValueError(f"La oferta {job['id']} está en «{job.get('status')}» o cerrada: no se prepara")


def aprobar(db: DB, ids: list[int]) -> int:
    n = 0
    for job_id in ids:
        job = db.get_job(job_id)
        if job and job["envio_estado"] in ("lista", "error", "captcha") and job["status"] in ESTADOS_ABIERTOS:
            db.set_envio(job_id, "aprobada", "aprobada por ti")
            n += 1
    return n


# ------------------------------------------------------------------ enviar
_ESPANA = re.compile(r"\b(spain|espa[nñ]a|madrid|barcelona|catalu[nñ]a|catalonia|valencia(?!, ?(ca|california)\b)|m[aá]laga|sevill[ae]|bilbao|zaragoza|donostia|san sebasti[aá]n|vitoria|gasteiz|pamplona|navarra|pa[ií]s vasco|euskadi|bizkaia|gipuzkoa|alicante|alacant|murcia|granada|c[oó]rdoba|c[aá]diz|almer[ií]a|andaluc[ií]a|palma|mallorca|baleares|canarias|las palmas|tenerife|a coru[nñ]a|vigo|galicia|santiago de compostela|asturias|gij[oó]n|oviedo|santander|cantabria|valladolid|burgos|salamanca|castilla|toledo|girona|tarragona|lleida|castell[oó]n|logro[nñ]o|la rioja|extremadura|badajoz|arag[oó]n|iberia)\b", re.I)


def falta_permiso(cfg: Config, job: dict) -> str:
    """Con «confirmar_espana», en España no se envía nada sin que el usuario lo apruebe antes."""
    # LinkedIn no dice «España» en muchos pueblos, pero sus ofertas de España cuelgan siempre de es.linkedin.com
    en_espana = _ESPANA.search(job.get("location") or "") or "//es.linkedin.com" in f"{job.get('url')} {job.get('apply_url')}"
    if not cfg.envio.confirmar_espana or not en_espana or job.get("id") in cfg.envio.espana_aprobadas:
        return ""
    return "es en España: enséñasela al usuario y, con su sí, añade el id a «espana_aprobadas» en config.yaml"


def motivo_limite(cfg: Config, db: DB, job: dict, hoy: date | None = None) -> str:
    hoy = hoy or date.today()
    if permiso := falta_permiso(cfg, job):
        return permiso
    if db.enviadas_desde(hoy.isoformat()) >= cfg.envio.max_diarias:
        return f"tope diario alcanzado ({cfg.envio.max_diarias})"
    emp = cfg.empresa(job.get("company") or "")
    tope = (emp.max_envios if emp and emp.max_envios else cfg.envio.max_por_empresa)
    dias = (emp.dias_envios if emp and emp.dias_envios else cfg.envio.dias_por_empresa)
    desde = (hoy - timedelta(days=dias)).isoformat()
    if db.enviadas_desde(desde, job.get("company") or "") >= tope:
        return f"ya hay {tope} candidaturas a {job.get('company')} en {dias} días"
    return ""


def enviar_una(cfg: Config, db: DB, nav: fm.Navegador, job: dict, prueba: bool = False, manual: bool = False) -> str:
    datos = leer_plan(db, job["id"])
    if not datos:
        db.set_envio(job["id"], "error", "no hay plan: vuelve a prepararla")
        return "error"
    carpeta = cfg.envio.carpeta / str(job["id"])
    carpeta.mkdir(parents=True, exist_ok=True)
    archivos = archivos_existentes(cfg, job["id"], load_perfil())
    respuestas = {p["clave"]: p for p in datos["plan"]}
    page = nav.pagina()
    db.set_envio(job["id"], "enviando", "prueba (no se envía)" if prueba else "")
    try:
        fm.abrir(page, datos["url"])
        campos = fm.extraer(page)
        nuevos = [c.etiqueta for c in campos if c.obligatorio and c.clave not in respuestas]
        if nuevos:
            raise fm.ErrorFormulario("El formulario ha cambiado; vuelve a prepararla. Nuevas: " + "; ".join(nuevos))
        problemas = fm.rellenar(page, campos, respuestas, archivos)
        page.screenshot(path=str(carpeta / "antes.png"), full_page=True)
        if problemas:
            raise fm.ErrorFormulario(" · ".join(problemas))
        if prueba:
            db.set_envio(job["id"], "aprobada", "prueba correcta: rellenada sin enviar (captura en antes.png)")
            return "prueba"
        espera = cfg.envio.espera_captcha_seg if cfg.envio.navegador_visible else 0
        if manual:  # el usuario revisa lo rellenado y pulsa «Enviar» él mismo
            fm.enviar(page, timeout_seg=cfg.envio.espera_manual_seg, pulsar=False)
        else:
            fm.enviar(page, espera_captcha_seg=espera)
        # Lo primero, dejar constancia: si algo falla después, la candidatura ya salió y no debe reenviarse.
        db.set_envio(job["id"], "enviada", f"enviada a {job.get('company')}")
        db.set_status(job["id"], "aplicada", cfg.dias_hasta_recordatorio)
        try:
            page.screenshot(path=str(carpeta / "despues.png"), full_page=True)
        except Exception:
            log.warning("No se pudo guardar la captura de confirmación de %s", job["id"])
        return "enviada"
    except fm.EnvioSinConfirmar as e:
        try:
            page.screenshot(path=str(carpeta / "error.png"), full_page=True)
        except Exception:
            pass
        db.set_envio(job["id"], "sin_confirmar", str(e))
        return "sin_confirmar"
    except fm.CaptchaPendiente as e:
        db.set_envio(job["id"], "captcha", str(e))
        return "captcha"
    except Exception as e:
        log.exception("Error enviando %s", job["id"])
        try:
            page.screenshot(path=str(carpeta / "error.png"), full_page=True)
        except Exception:
            pass
        db.set_envio(job["id"], "error", str(e)[:800])
        return "error"
    finally:
        page.close()


def enviar_cola(cfg: Config, db: DB, maximo: int | None = None, prueba: bool = False,
                ids: list[int] | None = None, say: Callable[[str], None] | None = None, manual: bool = False,
                dormir: Callable[[float], None] = time.sleep, nav: fm.Navegador | None = None) -> Progress:
    p = PROGRESS
    with LOCK:
        p.__init__()
        p.running, p.phase = True, "prueba" if prueba else "enviar"
        try:
            # Algo que quedó «enviando» de una ejecución que murió a medias: no se sabe si llegó. Lo decides tú.
            for colgada in db.jobs_por_envio("enviando"):
                db.set_envio(colgada["id"], "sin_confirmar", "el envío se interrumpió: comprueba si llegó")
            jobs = [db.get_job(i) for i in ids] if ids is not None else db.jobs_por_envio("aprobada")
            jobs = ordenar(cfg, [j for j in jobs if j and j["envio_estado"] == "aprobada"])
            if maximo:
                jobs = jobs[:maximo]
            if not jobs:
                p.message = "No hay candidaturas aprobadas en la cola"
                return p
            propio = nav is None
            nav = nav or fm.Navegador(visible=cfg.envio.navegador_visible or manual,
                                      perfil_dir=cfg.envio.carpeta / "_navegador")
            try:
                for i, job in enumerate(jobs, 1):
                    job = db.get_job(job["id"])  # puede haber cambiado mientras se enviaban las anteriores
                    if not job or job["envio_estado"] != "aprobada" or job["status"] not in ESTADOS_ABIERTOS:
                        p.stats["saltada"] = p.stats.get("saltada", 0) + 1
                        continue
                    if job.get("closed_at"):
                        db.set_envio(job["id"], "error", "la oferta ya está cerrada")
                        continue
                    if not prueba:
                        motivo = motivo_limite(cfg, db, job)
                        if motivo:
                            db.add_event(job["id"], "envío", f"en espera: {motivo}")
                            p.stats["en espera"] = p.stats.get("en espera", 0) + 1
                            if "diario" in motivo:
                                p.errors.append(motivo)
                                break
                            continue
                    p.message = f"{'Probando' if prueba else 'Enviando'} {i}/{len(jobs)}: {job['title']} · {job.get('company')}"
                    (say or log.info)(p.message)
                    r = enviar_una(cfg, db, nav, job, prueba=prueba, manual=manual)
                    p.stats[r] = p.stats.get(r, 0) + 1
                    if r == "enviada" and i < len(jobs):
                        dormir(random.uniform(cfg.envio.pausa_min_seg, cfg.envio.pausa_max_seg))
            finally:
                if propio:
                    nav.cerrar()
        except Exception as e:
            log.exception("Fallo en la cola de envío")
            p.errors.append(str(e))
        finally:
            p.running, p.phase = False, ""
    return p
