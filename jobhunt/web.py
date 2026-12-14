"""Dashboard local: ofertas, detalle con CV/carta adaptados y tablero de candidaturas."""
from __future__ import annotations

import html as html_lib
import ipaddress
import logging
import re
import socket
import threading
from urllib.parse import urlparse
from datetime import date
from pathlib import Path

import markdown as md
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import envio, pipeline
from .config import PERFIL_FILE, load_config
from .db import DB, ESTADOS

log = logging.getLogger(__name__)
HERE = Path(__file__).parent

cfg = load_config()
db = DB(cfg.db_path)
app = FastAPI(title="Búsqueda de trabajo")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")

LOCALES = ("127.0.0.1", "localhost", "testserver")


@app.middleware("http")
async def solo_local(request: Request, call_next):
    """El dashboard puede enviar candidaturas: solo acepta peticiones hechas desde él mismo, en esta máquina.
    Así otra web abierta en el navegador no puede aprobar ni enviar nada por ti."""
    host = request.headers.get("host") or ""
    if host.split(":")[0].lower() not in LOCALES:
        return PlainTextResponse("Host no permitido", status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origen = request.headers.get("origin")
        if (origen and urlparse(origen).netloc != host) \
                or request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            return PlainTextResponse("Petición de otro sitio rechazada", status_code=403)
    return await call_next(request)


def _volver(destino: str, defecto: str = "/envios") -> str:
    """Solo rutas internas: nada de redirigir a otra web."""
    d = destino or ""
    return d if d.startswith("/") and not d.startswith("//") and "\\" not in d else defecto


def _url_publica(url: str) -> str:
    """Exige http(s) y un servidor de Internet: no se piden direcciones de esta máquina ni de la red local."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise HTTPException(400, "Pega el enlace completo de la oferta (http o https)")
    try:
        ips = {i[4][0] for i in socket.getaddrinfo(u.hostname, None)}
    except OSError:
        raise HTTPException(400, "No encuentro ese servidor")
    if any(not ipaddress.ip_address(ip).is_global for ip in ips):
        raise HTTPException(400, "Ese enlace apunta a una red privada")
    return url


GENERATING: dict[int, str] = {}  # job_id -> "generando" | mensaje de error

ETIQUETAS = {
    "nueva": "Nueva", "interesante": "Interesante", "aplicada": "Aplicada", "entrevista": "Entrevista",
    "oferta": "Oferta", "rechazada": "Rechazada", "descartada": "Descartada",
}
DOC_TITULOS = {"cv": "CV adaptado", "carta": "Carta de presentación", "respuestas": "Respuestas al formulario",
               "consejos": "Consejos", "avisos": "Datos a revisar antes de enviar"}


def _render(request: Request, name: str, **ctx):
    ctx.update(
        request=request, cfg=cfg, etiquetas=ETIQUETAS, estados=ESTADOS, counts=db.counts_by_status(),
        progress=pipeline.PROGRESS, last_run=db.last_run(), today=date.today().isoformat(),
        perfil_ok=PERFIL_FILE.exists(),
    )
    return templates.TemplateResponse(request, name, ctx)


@app.get("/", response_class=HTMLResponse)
def index(request: Request, vista: str = "recomendadas", q: str = "", orden: str = "score"):
    if vista == "recomendadas":
        jobs = [j for j in db.list_jobs(min_score=cfg.destacar_desde, q=q or None, order=orden)
                if j["status"] in ("nueva", "interesante") and not j["closed_at"]]
    elif vista == "sin-puntuar":
        jobs = [j for j in db.list_jobs(q=q or None, order=orden) if j["score"] is None and j["status"] == "nueva"]
    elif vista in ESTADOS or vista == "activas":
        jobs = db.list_jobs(status=vista, q=q or None, order=orden)
    else:
        jobs = db.list_jobs(q=q or None, order=orden)
    return _render(request, "index.html", jobs=jobs, vista=vista, q=q, orden=orden,
                   follow_ups=db.follow_ups_due())


@app.get("/tablero", response_class=HTMLResponse)
def tablero(request: Request):
    cols = ["interesante", "aplicada", "entrevista", "oferta", "rechazada"]
    board = {c: db.list_jobs(status=c, order="actualizada") for c in cols}
    return _render(request, "tablero.html", board=board, cols=cols, follow_ups=db.follow_ups_due(),
                   entrevistas=db.proximas_entrevistas(), pendientes=db.con_pendiente())


@app.get("/oferta/{job_id}", response_class=HTMLResponse)
def oferta(request: Request, job_id: int):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404)
    docs = db.latest_documents(job_id)
    plan = envio.leer_plan(db, job_id)
    capturas = [n for n in ("antes", "despues", "error") if (cfg.envio.carpeta / str(job_id) / f"{n}.png").exists()]
    return _render(request, "oferta.html", job=job, docs=docs, doc_titulos=DOC_TITULOS,
                   events=db.events(job_id), generating=GENERATING.get(job_id), plan=plan, capturas=capturas,
                   envio_ok=job.get("ats") in cfg.envio.ats and bool(job.get("apply_url")), eprog=envio.PROGRESS)


# ------------------------------------------------------------------ acciones
@app.post("/oferta/{job_id}/estado")
def cambiar_estado(job_id: int, estado: str = Form(...), volver: str = Form("")):
    db.set_status(job_id, estado, cfg.dias_hasta_recordatorio)
    return RedirectResponse(_volver(volver, f"/oferta/{job_id}"), status_code=303)


@app.post("/oferta/{job_id}/notas")
def guardar_notas(job_id: int, notas: str = Form(""), proxima: str = Form(""), entrevista: str = Form(""),
                  contacto: str = Form(""), pendiente: str = Form("")):
    job = db.get_job(job_id)
    fields = {"notes": notas, "contacto": contacto or None}
    if proxima != (job.get("next_action_at") or ""):
        fields["next_action_at"] = proxima or None
    db.update_job(job_id, **fields)
    if entrevista != (job.get("entrevista_at") or "") or pendiente != (job.get("pendiente") or ""):
        db.registrar(job_id, entrevista=entrevista if entrevista != (job.get("entrevista_at") or "") else None,
                     pendiente=pendiente if pendiente != (job.get("pendiente") or "") else None)
    return RedirectResponse(f"/oferta/{job_id}", status_code=303)


@app.post("/oferta/{job_id}/hecho")
def pendiente_hecho(job_id: int, volver: str = Form("/tablero")):
    db.registrar(job_id, pendiente="")
    return RedirectResponse(_volver(volver), status_code=303)


@app.post("/oferta/{job_id}/posponer")
def posponer(job_id: int, dias: int = Form(7), volver: str = Form("")):
    db.snooze(job_id, dias)
    return RedirectResponse(_volver(volver, f"/oferta/{job_id}"), status_code=303)


@app.post("/oferta/{job_id}/documentos")
def documentos(job_id: int):
    if not cfg.ia_disponible:
        GENERATING[job_id] = "Sin clave de API: escribe /preparar %d en Claude Code" % job_id
        return RedirectResponse(f"/oferta/{job_id}", status_code=303)
    if GENERATING.get(job_id) != "generando":
        GENERATING[job_id] = "generando"

        def work():
            try:
                pipeline.generate_documents(cfg, db, job_id)
                GENERATING.pop(job_id, None)
            except Exception as e:
                log.exception("Error generando documentos")
                GENERATING[job_id] = f"Error: {e}"

        threading.Thread(target=work, daemon=True).start()
    return RedirectResponse(f"/oferta/{job_id}", status_code=303)


@app.post("/oferta/{job_id}/web-empresa")
def web_empresa(job_id: int, enlace: str = Form("")):
    enlace = enlace.strip()
    if enlace:
        _url_publica(enlace)
    try:
        pipeline.refresh_job(cfg, db, job_id, enlace or None)
    except Exception as e:
        log.exception("Error actualizando oferta")
        db.add_event(job_id, "error", str(e))
    return RedirectResponse(f"/oferta/{job_id}", status_code=303)


@app.get("/oferta/{job_id}/doc/{kind}.md", response_class=PlainTextResponse)
def descargar_doc(job_id: int, kind: str):
    docs = db.latest_documents(job_id)
    if kind not in docs:
        raise HTTPException(404)
    return PlainTextResponse(docs[kind], headers={"Content-Disposition": f'attachment; filename="{kind}-{job_id}.md"'})


@app.get("/oferta/{job_id}/doc/{kind}/imprimir", response_class=HTMLResponse)
def imprimir_doc(request: Request, job_id: int, kind: str):
    docs = db.latest_documents(job_id)
    if kind not in ("cv", "carta", "respuestas", "consejos") or kind not in docs:
        raise HTTPException(404)
    # El texto puede traer trozos de la oferta (contenido ajeno): se escapa el HTML antes de convertir.
    html = md.markdown(html_lib.escape(docs[kind], quote=False), extensions=["extra", "sane_lists"])
    return templates.TemplateResponse(request, "imprimir.html", {"request": request, "html": html,
                                                                 "titulo": DOC_TITULOS.get(kind, kind)})


# ------------------------------------------------------------------ envío automático
def _en_segundo_plano(fn, *args, **kwargs) -> None:
    def work():
        try:
            fn(*args, **kwargs)
        except Exception:
            log.exception("Fallo en el envío automático")

    threading.Thread(target=work, daemon=True).start()


@app.get("/envios", response_class=HTMLResponse)
def envios(request: Request):
    necesitan = db.jobs_por_envio("necesita_datos")
    listas = db.jobs_por_envio("lista")
    planes = {j["id"]: (envio.leer_plan(db, j["id"]) or {}).get("plan", []) for j in necesitan + listas}
    resumen = {}
    for j in listas:
        plan = planes[j["id"]]
        n = sum(1 for p in plan if p["accion"] == "rellenar")
        red = sum(1 for p in plan if p["accion"] == "rellenar" and p.get("origen") == "redactada")
        resumen[j["id"]] = f"{n} campos" + (f", {red} redactados por Claude" if red else "")
    return _render(
        request, "envios.html", eprog=envio.PROGRESS,
        candidatas=envio.ordenar(cfg, db.candidatas_a_preparar(cfg.envio.nota_minima, cfg.envio.ats)),
        necesitan=necesitan, faltas={j["id"]: envio.faltan(planes[j["id"]]) for j in necesitan},
        listas=listas, resumen=resumen, cola=db.jobs_por_envio("aprobada", "enviando"),
        fallidas=db.jobs_por_envio("error", "captcha") + ([] if envio.PROGRESS.running else db.jobs_por_envio("preparando")),
        dudosas=db.jobs_por_envio("sin_confirmar") + ([] if envio.PROGRESS.running else db.jobs_por_envio("enviando")),
        enviadas=db.jobs_por_envio("enviada"),
        guardadas=db.respuestas_guardadas(), hoy_enviadas=db.enviadas_desde(date.today().isoformat()),
    )


@app.post("/envios/preparar")
def envios_preparar(maximo: int = Form(20)):
    if not envio.PROGRESS.running and cfg.ia_disponible:
        envio.PROGRESS.running, envio.PROGRESS.message = True, "Arrancando…"
        _en_segundo_plano(envio.preparar_lote, cfg, db, maximo=maximo)
    return RedirectResponse("/envios", status_code=303)


@app.post("/envios/{job_id}/preparar")
def envios_preparar_una(job_id: int, volver: str = Form("/envios")):
    if not envio.PROGRESS.running and cfg.ia_disponible:
        envio.PROGRESS.running, envio.PROGRESS.message = True, "Arrancando…"
        _en_segundo_plano(envio.preparar_lote, cfg, db, ids=[job_id])
    return RedirectResponse(_volver(volver), status_code=303)


@app.post("/envios/{job_id}/responder")
async def envios_responder(job_id: int, request: Request):
    form = await request.form()
    respuestas = {k[3:]: str(v) for k, v in form.items() if k.startswith("r::") and str(v).strip()}
    if respuestas:
        envio.responder(cfg, db, job_id, respuestas)
    return RedirectResponse(_volver(str(form.get("volver") or "")), status_code=303)


@app.post("/envios/aprobar")
async def envios_aprobar(request: Request):
    form = await request.form()
    ids = [j["id"] for j in db.jobs_por_envio("lista")] if form.get("todas") == "1" \
        else [int(i) for i in form.getlist("ids")]
    envio.aprobar(db, ids)
    return RedirectResponse(_volver(str(form.get("volver") or "")), status_code=303)


@app.post("/envios/{job_id}/quitar")
def envios_quitar(job_id: int, volver: str = Form("/envios")):
    job = db.get_job(job_id)
    if envio.PROGRESS.running and job and job.get("envio_estado") in ("enviando", "preparando"):
        return RedirectResponse(_volver(volver), status_code=303)  # se está trabajando en ella ahora mismo
    if job and job.get("envio_estado") in ("aprobada", "lista", "necesita_datos", "error", "captcha", "no_soportado",
                                           "preparando"):
        db.set_envio(job_id, "lista" if job["envio_estado"] == "aprobada" else None,
                     "quitada de la cola" if job["envio_estado"] == "aprobada" else "")
    return RedirectResponse(_volver(volver), status_code=303)


@app.post("/envios/{job_id}/confirmar")
def envios_confirmar(job_id: int, llego: str = Form(...), volver: str = Form("/envios")):
    """Tras un envío sin confirmación: tú dices si llegó (miras el correo o la web de la empresa)."""
    job = db.get_job(job_id)
    if job and job.get("envio_estado") in ("sin_confirmar", "enviando") and not envio.PROGRESS.running:
        if llego == "si":
            db.set_envio(job_id, "enviada", "confirmada por ti")
            db.set_status(job_id, "aplicada", cfg.dias_hasta_recordatorio)
        else:
            db.set_envio(job_id, "lista", "no llegó: revísala y vuelve a aprobarla")
    return RedirectResponse(_volver(volver), status_code=303)


@app.post("/envios/enviar")
def envios_enviar(prueba: str = Form(""), job_id: int = Form(0)):
    if not envio.PROGRESS.running:
        envio.PROGRESS.running, envio.PROGRESS.message = True, "Abriendo el navegador…"
        _en_segundo_plano(envio.enviar_cola, cfg, db, prueba=prueba == "1", ids=[job_id] if job_id else None)
    return RedirectResponse("/envios", status_code=303)


@app.post("/envios/olvidar")
def envios_olvidar(pregunta: str = Form(...)):
    db.borrar_respuesta(pregunta)
    return RedirectResponse("/envios", status_code=303)


@app.get("/oferta/{job_id}/captura/{nombre}.png")
def captura(job_id: int, nombre: str):
    if nombre not in ("antes", "despues", "error"):
        raise HTTPException(404)
    ruta = cfg.envio.carpeta / str(job_id) / f"{nombre}.png"
    if not ruta.exists():
        raise HTTPException(404)
    return FileResponse(ruta)


@app.get("/api/envio")
def api_envio():
    p = envio.PROGRESS
    return JSONResponse({"running": p.running, "message": p.message, "summary": p.summary()})


@app.post("/buscar")
def buscar():
    if not pipeline.PROGRESS.running:
        def work():
            try:
                pipeline.run(cfg, db)
            except Exception:
                log.exception("La búsqueda falló")

        threading.Thread(target=work, daemon=True).start()
    return RedirectResponse("/", status_code=303)


@app.post("/anadir")
def anadir(enlace: str = Form(...)):
    """Añadir a mano una oferta por su enlace: LinkedIn, un ATS conocido o cualquier web con datos de oferta."""
    m = re.search(r"currentJobId=(\d+)", enlace) or re.search(r"/jobs/view/(?:[^/?]*-)?(\d+)", enlace)
    if not m:
        return _anadir_web(enlace.strip())
    job_id_li = m.group(1)
    detail = pipeline.LinkedInClient(0.2, 0.5).detail(job_id_li)
    if not detail.get("title"):
        raise HTTPException(404, "LinkedIn no devolvió esa oferta (¿caducada?)")
    card = {
        "source": "linkedin", "source_id": job_id_li, "url": f"https://www.linkedin.com/jobs/view/{job_id_li}",
        "title": detail["title"], "company": detail.get("company", ""), "location": detail.get("location", ""),
        "posted_at": None,
    }
    new_id, _ = db.upsert_listing(card, "añadida a mano")
    try:
        pipeline.refresh_job(cfg, db, new_id)
    except Exception as e:
        db.add_event(new_id, "error", str(e))
    return RedirectResponse(f"/oferta/{new_id}", status_code=303)


def _anadir_web(enlace: str):
    import hashlib

    import httpx2 as httpx
    from .linkedin import parse_jobposting
    _url_publica(enlace)
    try:  # ¿es de un ATS conocido (Ashby, Greenhouse, Lever…)? Entonces se lee por su API, con formulario y todo.
        hit = pipeline.AtsResolver(db).from_url(enlace)
    except Exception:
        hit = None
    if hit and hit.title:
        card = {"source": "ats", "source_id": f"{hit.ats}:{hit.slug}:{hit.job_id}", "url": hit.url, "title": hit.title,
                "company": hit.slug, "location": hit.location, "posted_at": None}
        new_id, _ = db.upsert_listing(card, "añadida a mano")
        db.update_job(new_id, description=hit.description, enriched_at=date.today().isoformat(), **pipeline._ats_fields(hit))
        try:
            pipeline.refresh_job(cfg, db, new_id)
        except Exception as e:
            db.add_event(new_id, "error", str(e))
        return RedirectResponse(f"/oferta/{new_id}", status_code=303)
    r = httpx.get(enlace, follow_redirects=True, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    datos = parse_jobposting(r.text) if r.status_code == 200 else None
    if not datos or not datos["title"]:
        raise HTTPException(404, "Esa página no publica los datos de la oferta; añádela desde LinkedIn o pega el enlace del formulario en la ficha")
    card = {"source": "web", "source_id": hashlib.sha1(enlace.encode()).hexdigest()[:16], "url": enlace,
            "title": datos["title"], "company": datos["company"], "location": datos["location"],
            "posted_at": datos["posted_at"]}
    new_id, _ = db.upsert_listing(card, "añadida a mano")
    db.update_job(new_id, description=datos["description"], ats="manual", ats_url=enlace, apply_url=enlace,
                  ats_match=1.0, enriched_at=date.today().isoformat())
    try:
        pipeline.refresh_job(cfg, db, new_id)
    except Exception as e:
        db.add_event(new_id, "error", str(e))
    return RedirectResponse(f"/oferta/{new_id}", status_code=303)


@app.get("/api/progreso")
def progreso():
    p = pipeline.PROGRESS
    return JSONResponse({"running": p.running, "phase": p.phase, "message": p.message,
                         "summary": p.summary(), "errors": p.errors[-5:]})
