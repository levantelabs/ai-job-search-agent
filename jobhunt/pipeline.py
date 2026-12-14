"""Una ejecución completa:
1. buscar en LinkedIn          2. consultar los portales de las empresas vigiladas
3. detalle + seguir la oferta hasta la web de la empresa
4. descartar las que ya no admiten candidaturas
5. puntuar con Claude (con filtros duros aplicados en código)
"""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable

from .ai import AI, aplicar_filtros, tics_de_ia, verificar_hechos
from .ats import BOARDS, AtsJob, AtsResolver
from .config import Config, load_perfil
from .db import DB, now
from .linkedin import LinkedInBlocked, LinkedInClient

log = logging.getLogger(__name__)


@dataclass
class Progress:
    running: bool = False
    phase: str = ""
    message: str = ""
    found: int = 0
    new: int = 0
    from_companies: int = 0
    enriched: int = 0
    on_company_site: int = 0
    closed: int = 0
    scored: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        s = (f"{self.found} vistas, {self.new} nuevas ({self.from_companies} de empresas vigiladas), "
             f"{self.enriched} con detalle, {self.on_company_site} enlazadas a la web de la empresa, "
             f"{self.closed} cerradas, {self.scored} puntuadas")
        return s + (f", {len(self.errors)} avisos" if self.errors else "")


PROGRESS = Progress()
_lock = threading.Lock()


def is_excluded(title: str, words: list[str]) -> bool:
    # Palabra entera: «intern» no debe descartar «International» ni «Internal».
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", title, re.I) for w in words)


def run(cfg: Config, db: DB, *, score: bool = True, say: Callable[[str], None] | None = None,
        linkedin: LinkedInClient | None = None, resolver: AtsResolver | None = None,
        ai: AI | None = None) -> Progress:
    if not _lock.acquire(blocking=False):
        raise RuntimeError("Ya hay una búsqueda en curso")
    p = PROGRESS
    p.__init__()
    p.running = True
    run_id = db.start_run()

    def note(phase: str, msg: str) -> None:
        p.phase, p.message = phase, msg
        log.info("[%s] %s", phase, msg)
        if say:
            say(f"[{phase}] {msg}")

    try:
        li = linkedin or LinkedInClient(cfg.pausa_min_seg, cfg.pausa_max_seg)
        resolver = resolver or AtsResolver(db)

        # 1. LinkedIn
        for b in cfg.busquedas:
            note("buscar", b.etiqueta)
            try:
                cards = li.search(b.keywords, b.ubicacion, cfg.dias, b.remoto, cfg.experiencia, cfg.max_por_busqueda)
            except LinkedInBlocked:
                # Si LinkedIn frena, insistir solo alarga el bloqueo (y la espera): se deja para la próxima vez.
                p.errors.append(f"LinkedIn frenó las búsquedas en «{b.etiqueta}»; el resto se hará en la próxima ejecución")
                break
            p.found += len(cards)
            for c in cards:
                if not c["title"] or is_excluded(c["title"], cfg.excluir_titulo):
                    continue
                if is_excluded(c.get("location") or "", cfg.excluir_ubicacion) \
                        and (c.get("company") or "").strip().lower() not in cfg.prioritarias:
                    continue
                _, is_new = db.upsert_listing(c, b.etiqueta)
                p.new += is_new

        # 2. Empresas vigiladas
        poll_companies(cfg, db, resolver, p, note)

        # 3. Detalle de LinkedIn + seguir a la web de la empresa
        pending = db.jobs_needing_enrichment()
        for i, job in enumerate(pending, 1):
            note("detalle", f"{i}/{len(pending)} · {job['title']} — {job['company']}")
            try:
                enrich_job(db, job, li, resolver)
                p.enriched += 1
                after = db.get_job(job["id"])
                p.on_company_site += bool(after["ats_url"])
                p.closed += bool(after["closed_at"])
            except LinkedInBlocked:
                p.errors.append("LinkedIn frenó la descarga de detalles; el resto se completará en la próxima ejecución")
                break
            except Exception as e:  # una oferta rara no debe parar el resto
                log.exception("Error enriqueciendo %s", job["id"])
                p.errors.append(f"{job['title']}: {e}")

        # 4. ¿Siguen abiertas?
        check_liveness(db, resolver, p, note)

        # 5. Puntuar
        if score and cfg.ia_disponible:
            score_pending(cfg, db, ai or AI(cfg.modelo, cfg.esfuerzo_puntuacion, cfg.esfuerzo_documentos), p, note)
        elif score:
            p.errors.append("Sin ANTHROPIC_API_KEY en .env: las ofertas se guardan sin puntuar")

        note("fin", p.summary())
        db.finish_run(run_id, "ok", p.summary())
    except Exception as e:
        log.exception("La ejecución falló")
        p.errors.append(str(e))
        db.finish_run(run_id, "error", f"{p.summary()} · error: {e}")
        raise
    finally:
        p.running = False
        _lock.release()
    return p


def _ats_fields(hit: AtsJob) -> dict:
    return {"ats": hit.ats, "ats_url": hit.url, "apply_url": hit.apply_url, "ats_match": hit.match,
            "ats_questions": hit.questions, "ats_slug": hit.slug or None, "ats_job_id": hit.job_id or None}


def location_ok(location: str, cfg: Config, remote: bool = False, extra: str = "") -> bool:
    """Vale si es una ubicación deseada (o una de las «extra» de esa empresa), o un remoto para toda
    Europa/EMEA o sin país concreto."""
    loc = location or ""
    if re.search(cfg.empresas_ubicaciones, loc, re.I) or (extra and re.search(extra, loc, re.I)):
        return True
    if not remote and not re.search(cfg.empresas_remoto, loc, re.I):
        return False
    if re.search(cfg.empresas_remoto_regiones, loc, re.I):
        return True
    resto = re.sub(cfg.empresas_remoto, "", loc, flags=re.I)
    return not re.sub(r"[\W_]+", "", resto)  # «Remote» a secas


def poll_companies(cfg: Config, db: DB, resolver: AtsResolver, p: Progress,
                   note: Callable[[str, str], None]) -> None:
    title_re = re.compile(cfg.empresas_titulos, re.I)
    for emp in cfg.empresas:
        if emp.ats not in BOARDS:
            p.errors.append(f"{emp.nombre}: ATS desconocido «{emp.ats}»")
            continue
        note("empresas", emp.nombre)
        # Workday y SmartRecruiters buscan por texto; el resto devuelve el portal entero.
        queries = cfg.empresas_terminos if emp.ats in ("workday", "smartrecruiters") else [""]
        jobs: dict[str, AtsJob] = {}
        try:
            for q in queries:
                for j in resolver._board_jobs(emp.ats, emp.slug, q):
                    jobs.setdefault(j.job_id, j)
        except Exception as e:  # un portal roto no debe tumbar la búsqueda entera
            log.exception("Fallo leyendo el portal de %s", emp.nombre)
            p.errors.append(f"{emp.nombre}: error leyendo el portal ({e})")
            continue
        if not jobs:
            p.errors.append(f"{emp.nombre}: el portal ({emp.ats}/{emp.slug}) no devolvió ofertas")
            continue
        keep = [j for j in jobs.values()
                if (title_re.search(j.title) or (emp.titulos_extra and re.search(emp.titulos_extra, j.title, re.I)))
                and location_ok(j.location, cfg, j.remote, emp.ubicaciones_extra)
                and not is_excluded(j.title, cfg.excluir_titulo)]
        p.found += len(keep)
        for j in keep:
            card = {"source": "ats", "source_id": f"{emp.ats}:{emp.slug}:{j.job_id}", "url": j.url,
                    "title": j.title, "company": emp.nombre, "location": j.location, "posted_at": j.posted or None}
            job_id, is_new = db.upsert_listing(card, f"empresa · {emp.nombre}")
            if is_new:
                p.new += 1
                p.from_companies += 1
            else:
                # Ya estaba (p. ej. llegó antes por LinkedIn). Si le falta la descripción o el formulario de
                # la empresa, se completa con lo que da el portal en vez de dejarla a medias.
                previa = db.get_job(job_id)
                if j.posted and not previa.get("posted_at"):
                    db.update_job(job_id, posted_at=j.posted)
                if previa.get("description") and previa.get("ats") == j.ats:
                    continue
            resolver._finish(j)  # descripción completa (Workday/SmartRecruiters) y preguntas (Greenhouse)
            campos = {"offsite": 1, "enriched_at": now(), **_ats_fields(j)}
            if j.posted and not (db.get_job(job_id) or {}).get("posted_at"):  # Workday solo la da en el detalle
                campos["posted_at"] = j.posted
            if j.description:  # nunca se pisa una descripción que ya había con una vacía
                campos["description"] = j.description
            db.update_job(job_id, **campos)
            db.add_event(job_id, "web empresa", f"{j.ats} · {j.url}")


def enrich_job(db: DB, job: dict, li: LinkedInClient, resolver: AtsResolver) -> None:
    detail = li.detail(job["source_id"])
    if not detail.get("title") and not detail.get("description"):
        # LinkedIn ya no la sirve (caducada): se marca cerrada sin borrar lo que ya se sabía de ella.
        db.update_job(job["id"], enriched_at=now())
        db.mark_closed(job["id"], "LinkedIn ya no la muestra")
        return
    fields: dict = {
        "description": detail.get("description") or None,
        "criteria": detail.get("criteria") or {},
        "applicants": detail.get("applicants") or None,
        "offsite": int(bool(detail.get("offsite"))),
        "enriched_at": now(),
    }
    if detail.get("offsite") and not detail.get("closed"):
        hit = (resolver.from_url(detail["apply_url"], job["title"]) if detail.get("apply_url")
               else resolver.find(job["company"] or "", job["title"], job["location"] or ""))
        if hit and hit.ats != "manual" and hit.url:
            fields.update(_ats_fields(hit))
            # La descripción de la empresa suele ser la completa; la de LinkedIn a veces viene recortada.
            if len(hit.description or "") > len(fields["description"] or ""):
                fields["description"] = hit.description
            db.add_event(job["id"], "web empresa", f"{hit.ats} · {hit.url}")
        elif hit:
            fields.update(ats="manual", apply_url=hit.apply_url)
    db.update_job(job["id"], **fields)
    if detail.get("closed"):
        db.mark_closed(job["id"], "LinkedIn")


def check_liveness(db: DB, resolver: AtsResolver, p: Progress, note: Callable[[str, str], None]) -> None:
    jobs = db.jobs_to_check_liveness()
    if not jobs:
        return
    note("vigencia", f"comprobando {len(jobs)} ofertas en la web de la empresa")
    cache: dict = {}
    for job in jobs:
        if resolver.is_live(job["ats"], job["ats_slug"], job["ats_job_id"], cache) is False:
            db.mark_closed(job["id"], f"ya no está en {job['ats']}")
            p.closed += 1


def score_pending(cfg: Config, db: DB, ai: AI, p: Progress, note: Callable[[str, str], None]) -> None:
    perfil = load_perfil()
    pending = db.jobs_needing_score()
    if not pending:
        return
    note("puntuar", f"{len(pending)} ofertas")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(ai.score, perfil, job): job for job in pending}
        for fut in as_completed(futures):
            job = futures[fut]
            try:
                ev = aplicar_filtros(fut.result())
            except Exception as e:
                log.exception("Error puntuando %s", job["id"])
                p.errors.append(f"No se pudo puntuar «{job['title']}»: {e}")
                continue
            db.update_job(job["id"], score=ev["nota"], score_json=ev, scored_at=now())
            p.scored += 1
            note("puntuar", f"{p.scored}/{len(pending)} · {ev['nota']} · {job['title']}")


def refresh_job(cfg: Config, db: DB, job_id: int, apply_url: str | None = None) -> None:
    """Vuelve a seguir una oferta a la web de la empresa (o con el enlace que pegues) y la repuntúa."""
    job = db.get_job(job_id)
    resolver = AtsResolver(db)
    if apply_url:
        hit = resolver.from_url(apply_url, job["title"])
        fields = _ats_fields(hit)
        if len(hit.description or "") > len(job.get("description") or ""):
            fields["description"] = hit.description
        db.update_job(job_id, **fields)
        db.add_event(job_id, "web empresa", f"enlace manual · {hit.ats} · {hit.url}")
    elif job["source"] == "linkedin":
        enrich_job(db, job, LinkedInClient(cfg.pausa_min_seg, cfg.pausa_max_seg), resolver)
    if cfg.ia_disponible:
        ev = aplicar_filtros(AI(cfg.modelo, cfg.esfuerzo_puntuacion).score(load_perfil(), db.get_job(job_id)))
        db.update_job(job_id, score=ev["nota"], score_json=ev, scored_at=now())


def generate_documents(cfg: Config, db: DB, job_id: int) -> None:
    job = db.get_job(job_id)
    perfil = load_perfil()
    docs = AI(cfg.modelo, cfg.esfuerzo_puntuacion, cfg.esfuerzo_documentos).documents(perfil, job)
    respuestas = "\n\n".join(f"**{r.pregunta}**\n{r.respuesta}" for r in docs.respuestas)
    guardar_documentos(db, job, perfil, docs.cv_markdown, docs.carta, respuestas,
                       "\n".join(f"- {c}" for c in docs.consejos))


def guardar_documentos(db: DB, job: dict, perfil: str, cv: str, carta: str, respuestas: str = "",
                       consejos: str = "") -> str:
    """Guarda los documentos de una oferta (vengan de la API o de un agente) y devuelve los avisos."""
    job_id = job["id"]
    db.save_document(job_id, "cv", cv)
    db.save_document(job_id, "carta", carta)
    if respuestas:
        db.save_document(job_id, "respuestas", respuestas)
    if consejos:
        db.save_document(job_id, "consejos", consejos)
    # Control en código: datos del CV/carta que no salen de tu perfil (la carta puede citar la oferta).
    contexto = f"{job['title']} {job.get('company') or ''} {job.get('description') or ''}"
    avisos = {
        "CV": verificar_hechos(cv, perfil, f"{job['title']} {job.get('company') or ''}"),
        "Carta": verificar_hechos(carta, perfil, contexto),
        "Respuestas": verificar_hechos(respuestas, perfil, contexto),
    }
    texto = "\n".join(f"- {doc}: {', '.join(a)}" for doc, a in avisos.items() if a)
    estilo = {"CV": tics_de_ia(cv), "Carta": tics_de_ia(carta), "Respuestas": tics_de_ia(respuestas)}
    texto_estilo = "\n".join(f"- Estilo de {doc} (suena a IA): {', '.join(a)}" for doc, a in estilo.items() if a)
    texto = "\n".join(x for x in (texto, texto_estilo) if x)
    texto = texto or "Sin datos sospechosos: todo lo verificable sale de tu perfil."
    db.save_document(job_id, "avisos", texto)
    if job.get("envio_estado") in ("necesita_datos", "lista", "aprobada"):
        # Los PDF que se adjuntan se generaron con el texto anterior: hay que volver a prepararla.
        db.set_envio(job_id, None, "CV o carta cambiados: vuelve a prepararla para adjuntar la versión nueva")
    return texto
