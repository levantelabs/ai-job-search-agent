"""Modo sin clave de API: el trabajo de IA lo hace un agente (Claude Code) desde fuera.

El programa le da el material (oferta, perfil, campos del formulario) y recibe el resultado en archivos.
Todo lo que entra se valida igual que si viniera de la API: mismo esquema y mismos controles en código.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import envio, formularios as fm
from .ai import (MAX_DESC_CHARS, SYSTEM_DOCS, SYSTEM_FORM, SYSTEM_SCORE, Evaluacion, PlanFormulario,
                 aplicar_filtros)
from .config import Config, load_perfil
from .db import DB, now
from .pipeline import guardar_documentos

TAREAS = {
    "puntuar": (SYSTEM_SCORE, Evaluacion),
    "documentos": (SYSTEM_DOCS, None),
    "formulario": (SYSTEM_FORM, PlanFormulario),
}


def instrucciones(tarea: str) -> dict[str, Any]:
    """Las mismas reglas y el mismo esquema que usa la API, para que el agente trabaje con ellas."""
    system, schema = TAREAS[tarea]
    return {"reglas": system, "esquema_json": schema.model_json_schema() if schema else None}


def _resumen(job: dict) -> dict[str, Any]:
    return {"id": job["id"], "empresa": job.get("company"), "titulo": job["title"], "ubicacion": job.get("location"),
            "nota": job.get("score"), "publicada": job.get("posted_at"), "ats": job.get("ats"), "caracteres": len(job.get("description") or "")}


def pendientes_puntuar(db: DB, maximo: int | None = None) -> list[dict]:
    """Las más recientes primero."""
    return [_resumen(j) for j in db.jobs_needing_score()[:maximo]]


def oferta(db: DB, job_id: int) -> dict[str, Any]:
    job = _job(db, job_id)
    docs = db.latest_documents(job_id)
    return {**_resumen(job), "url": job.get("apply_url") or job.get("url"), "datos_linkedin": job.get("criteria") or {},
            "descripcion": (job.get("description") or "")[:MAX_DESC_CHARS], "evaluacion": job.get("score_json"),
            "preguntas_formulario": job.get("ats_questions") or [], "documentos": sorted(docs)}


def guardar_nota(db: DB, job_id: int, datos: dict) -> dict:
    _job(db, job_id)
    ev = aplicar_filtros(Evaluacion.model_validate(datos))
    db.update_job(job_id, score=ev["nota"], score_json=ev, scored_at=now())
    return ev


def guardar_docs(db: DB, job_id: int, cv: str, carta: str, respuestas: str = "", consejos: str = "") -> str:
    """Guarda CV y carta y devuelve los avisos del control de hechos (lo que no sale del perfil)."""
    if len(cv.strip()) < 400 or len(carta.strip()) < 200:
        raise ValueError("CV o carta demasiado cortos: ¿archivo equivocado?")
    return guardar_documentos(db, _job(db, job_id), load_perfil(), cv, carta, respuestas, consejos)


def candidatas(cfg: Config, db: DB, maximo: int | None = None) -> list[dict]:
    """Lo que toca preparar, en orden: Suiza y empresas prioritarias primero; dentro, las más recientes y después mejor nota."""
    jobs = envio.ordenar(cfg, db.candidatas_a_preparar(cfg.envio.nota_minima, cfg.envio.ats))[:maximo]
    return [{**_resumen(j), "prioritaria": bool(envio.prioridad(cfg, j))} for j in jobs]


def leer_formulario(cfg: Config, db: DB, job_id: int, nav: fm.Navegador | None = None) -> dict[str, Any]:
    """Genera los PDF, abre el formulario (sin tocar nada) y devuelve sus campos para que el agente responda."""
    job = _job(db, job_id)
    envio.comprobar_preparable(job)
    if job.get("ats") not in cfg.envio.ats or not job.get("apply_url"):
        db.set_envio(job_id, "no_soportado", f"formulario de {job.get('ats') or 'web desconocida'}: aplica a mano")
        raise ValueError(f"Formulario no soportado ({job.get('ats') or 'web desconocida'}): hay que aplicar a mano")
    docs = db.latest_documents(job_id)
    if cfg.envio.cv_adaptado and "cv" not in docs:
        raise ValueError("Esta oferta aún no tiene CV adaptado: guarda antes los documentos")
    propio = nav is None
    nav = nav or fm.Navegador(visible=False).__enter__()
    try:
        archivos = envio.preparar_archivos(cfg, nav, job, docs, load_perfil())
        page = nav.pagina()
        try:
            fm.abrir(page, fm.url_formulario(job))
            campos = [c.publico() for c in fm.extraer(page)]
        finally:
            page.close()
    finally:
        if propio:
            nav.__exit__(None, None, None)
    if not campos:
        raise ValueError("No se encontró ningún campo en el formulario")
    db.save_document(job_id, "campos", json.dumps({"url": fm.url_formulario(job), "campos": campos,
                                                     "archivos": sorted(archivos)}, ensure_ascii=False))
    db.set_envio(job_id, "preparando", "campos leídos; falta el plan de respuestas")
    return {**_resumen(job), "campos": campos, "archivos_disponibles": sorted(archivos),
            "carta": docs.get("carta", ""), "respuestas_ya_dadas": db.respuestas_guardadas()}


def guardar_plan(cfg: Config, db: DB, job_id: int, datos: dict) -> dict[str, Any]:
    job = _job(db, job_id)
    envio.comprobar_preparable(job)
    raw = db.latest_documents(job_id).get("campos")
    if not raw:
        raise ValueError("Primero hay que leer el formulario de esta oferta")
    leido = json.loads(raw)
    propuesta = PlanFormulario.model_validate(datos)
    plan = envio.validar_plan(leido["campos"], [r.model_dump() for r in propuesta.respuestas],
                              db.respuestas_guardadas(), set(leido["archivos"]))
    envio.guardar_plan(db, job_id, leido["url"], plan)
    envio._estado_tras_plan(cfg, db, job, plan)
    return {"estado": db.get_job(job_id)["envio_estado"],
            "faltan": [{"clave": p["clave"], "pregunta": p["etiqueta"], "motivo": p.get("comentario", "")}
                       for p in envio.faltan(plan)]}


def _job(db: DB, job_id: int) -> dict:
    job = db.get_job(job_id)
    if not job:
        raise ValueError(f"No existe la oferta {job_id}")
    return job


def leer_json(ruta: str) -> Any:
    return json.loads(Path(ruta).read_text(encoding="utf-8-sig"))
