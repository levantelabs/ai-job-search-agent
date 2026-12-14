"""Uso:
    python -m jobhunt buscar        # busca, sigue a la web de la empresa y puntúa
    python -m jobhunt puntuar       # solo puntúa lo pendiente (p. ej. tras editar tu perfil)
    python -m jobhunt repuntuar     # borra las notas y vuelve a puntuar todo
    python -m jobhunt web           # abre el dashboard en http://127.0.0.1:8642
    python -m jobhunt preparar      # lee formularios y prepara respuestas de las mejores ofertas
    python -m jobhunt enviar        # envía las candidaturas que hayas aprobado (--prueba: rellena sin enviar)
    python -m jobhunt candidaturas  # lista las candidaturas en marcha (--json para un agente)
    python -m jobhunt registrar ID  # apunta una novedad: --estado, --correo, --entrevista, --pendiente, --nota
    python -m jobhunt agente ...    # sin clave de API: Claude Code puntúa y prepara (ver /puntuar y /preparar)
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import webbrowser

from .config import load_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jobhunt", description="Búsqueda de trabajo automatizada")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("buscar", help="Busca ofertas nuevas, las enriquece y las puntúa")
    sub.add_parser("puntuar", help="Puntúa las ofertas pendientes")
    sub.add_parser("repuntuar", help="Vuelve a puntuar todas las ofertas")
    prep = sub.add_parser("preparar", help="Prepara el formulario de las ofertas con mejor nota")
    prep.add_argument("--max", type=int, default=20, help="Cuántas preparar como mucho (por defecto 20)")
    prep.add_argument("--id", type=int, nargs="*", help="Solo estas ofertas")
    env = sub.add_parser("enviar", help="Envía las candidaturas aprobadas")
    env.add_argument("--max", type=int, default=None, help="Cuántas enviar como mucho")
    env.add_argument("--id", type=int, nargs="*", help="Solo estas ofertas (deben estar aprobadas)")
    env.add_argument("--prueba", action="store_true", help="Rellena los formularios sin enviarlos")
    env.add_argument("--manual", action="store_true",
                     help="Rellena cada formulario en una ventana y espera a que lo revises y pulses «Enviar» tú")
    env.add_argument("--oculto", action="store_true",
                     help="Sin ventana (para lanzarlo desde un agente o una tarea programada)")
    hoja = sub.add_parser("hoja", help="Escribe la hoja de respuestas de un formulario que hay que enviar a mano")
    hoja.add_argument("id", type=int, nargs="+")
    cand = sub.add_parser("candidaturas", help="Lista las candidaturas en marcha")
    cand.add_argument("--json", action="store_true")
    reg = sub.add_parser("registrar", help="Apunta una novedad de una candidatura")
    reg.add_argument("id", type=int)
    reg.add_argument("--estado", choices=["aplicada", "entrevista", "oferta", "rechazada", "descartada"])
    reg.add_argument("--correo", help="Resumen del correo recibido")
    reg.add_argument("--correo-url", help="Enlace al hilo en Gmail")
    reg.add_argument("--correo-fecha", help="Fecha ISO del correo")
    reg.add_argument("--contacto", help="Persona de contacto (nombre, cargo, email)")
    reg.add_argument("--entrevista", help="Fecha y hora ISO (2026-12-15T10:30); vacío para borrarla")
    reg.add_argument("--pendiente", help="Lo que le toca hacer al usuario; vacío para borrarlo")
    reg.add_argument("--nota")
    ag = sub.add_parser("agente", help="Sin clave de API: da material a un agente y guarda lo que devuelve")
    ags = ag.add_subparsers(dest="accion", required=True)
    a = ags.add_parser("instrucciones", help="Reglas y esquema de una tarea")
    a.add_argument("tarea", choices=["puntuar", "documentos", "formulario"])
    a = ags.add_parser("pendientes", help="Ofertas sin nota")
    a.add_argument("--max", type=int)
    a = ags.add_parser("candidatas", help="Ofertas con nota suficiente y formulario soportado, sin preparar")
    a.add_argument("--max", type=int)
    for nombre, ayuda in (("oferta", "Datos completos de una oferta"), ("formulario", "Lee los campos del formulario")):
        ags.add_parser(nombre, help=ayuda).add_argument("id", type=int)
    for nombre, ayuda in (("nota", "Guarda una evaluación (JSON)"), ("plan", "Guarda las respuestas del formulario (JSON)")):
        a = ags.add_parser(nombre, help=ayuda)
        a.add_argument("id", type=int)
        a.add_argument("archivo")
    a = ags.add_parser("documentos", help="Guarda CV y carta (Markdown)")
    a.add_argument("id", type=int)
    a.add_argument("--cv", required=True)
    a.add_argument("--carta", required=True)
    a.add_argument("--respuestas")
    a.add_argument("--consejos")
    web = sub.add_parser("web", help="Arranca el dashboard")
    web.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8642)))
    web.add_argument("--no-abrir", action="store_true", help="No abrir el navegador")
    args = parser.parse_args(argv)

    for flujo in (sys.stdout, sys.stderr):  # consola de Windows (cp1252): que un «→» o un título raro no tumbe el comando
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    cfg = load_config()

    if args.cmd == "web":
        import uvicorn
        url = f"http://127.0.0.1:{args.port}"
        if not args.no_abrir:
            webbrowser.open(url)
        uvicorn.run("jobhunt.web:app", host="127.0.0.1", port=args.port, log_level="warning")
        return 0

    from . import pipeline
    from .ai import AI
    from .db import DB

    db = DB(cfg.db_path)
    if args.cmd == "agente":
        return _agente(cfg, db, args)
    if args.cmd == "candidaturas":
        import json
        campos = ("id", "company", "title", "location", "status", "applied_at", "entrevista_at", "contacto", "correo_at",
                  "correo_resumen", "pendiente", "next_action_at", "ats", "ats_url", "url")
        filas = [{k: j.get(k) for k in campos} for j in db.candidaturas()]
        if args.json:
            sys.stdout.reconfigure(encoding="utf-8")
            print(json.dumps(filas, ensure_ascii=False, indent=1))
        else:
            for f in filas:
                print(f"#{f['id']} [{f['status']}] {f['company']} · {f['title']} · aplicada {f['applied_at']}"
                      + (f" · entrevista {f['entrevista_at']}" if f["entrevista_at"] else "")
                      + (f" · TE TOCA: {f['pendiente']}" if f["pendiente"] else ""))
            print(f"{len(filas)} candidaturas en marcha")
        return 0
    if args.cmd == "registrar":
        j = db.registrar(args.id, estado=args.estado, correo=args.correo, correo_url=args.correo_url,
                         correo_fecha=args.correo_fecha, contacto=args.contacto, entrevista=args.entrevista,
                         pendiente=args.pendiente, nota=args.nota, follow_up_days=cfg.dias_hasta_recordatorio)
        print(f"#{j['id']} {j['company']} · {j['title']} → {j['status']}"
              + (f" · entrevista {j['entrevista_at']}" if j["entrevista_at"] else ""))
        return 0
    if args.cmd == "hoja":
        from . import envio
        for i in args.id:
            print(envio.hoja_respuestas(cfg, db, i))
        return 0
    if args.cmd in ("preparar", "enviar"):
        from . import envio
        if getattr(args, "oculto", False):
            cfg.envio.navegador_visible = False
        if args.cmd == "preparar":
            if not cfg.ia_disponible:
                print("Sin clave de API: escribe /preparar en Claude Code", file=sys.stderr)
                return 1
            p = envio.preparar_lote(cfg, db, maximo=args.max, ids=args.id)
        else:
            p = envio.enviar_cola(cfg, db, maximo=args.max, prueba=args.prueba, ids=args.id, manual=args.manual)
        print(p.message or "", p.summary(), sep="\n")
        for e in p.errors:
            print(f"  aviso: {e}")
        return 0
    if args.cmd == "buscar":
        p = pipeline.run(cfg, db)
    else:
        if not cfg.ia_disponible:
            print("Sin clave de API: escribe /puntuar en Claude Code", file=sys.stderr)
            return 1
        if args.cmd == "repuntuar":
            db.conn.execute("""UPDATE jobs SET score = NULL, score_json = NULL, scored_at = NULL
                               WHERE description IS NOT NULL AND status != 'descartada' AND closed_at IS NULL""")
            db.conn.commit()
        p = pipeline.Progress()
        pipeline.score_pending(cfg, db, AI(cfg.modelo, cfg.esfuerzo_puntuacion), p,
                               lambda ph, msg: logging.info("[%s] %s", ph, msg))
    print(p.summary())
    for e in p.errors:
        print(f"  aviso: {e}")
    return 0


def _agente(cfg, db, args) -> int:
    import json
    from pathlib import Path

    from pydantic import ValidationError

    from . import agente
    sys.stdout.reconfigure(encoding="utf-8")
    leer = lambda ruta: Path(ruta).read_text(encoding="utf-8-sig") if ruta else ""  # noqa: E731
    try:
        if args.accion == "instrucciones":
            out = agente.instrucciones(args.tarea)
        elif args.accion == "pendientes":
            out = agente.pendientes_puntuar(db, args.max)
        elif args.accion == "candidatas":
            out = agente.candidatas(cfg, db, args.max)
        elif args.accion == "oferta":
            out = agente.oferta(db, args.id)
        elif args.accion == "nota":
            ev = agente.guardar_nota(db, args.id, agente.leer_json(args.archivo))
            out = {"id": args.id, "nota": ev["nota"], "veredicto": ev["veredicto"],
                   "eliminatorios_no_cumplidos": ev["requisitos_duros_no_cumplidos"]}
        elif args.accion == "documentos":
            out = {"id": args.id, "avisos": agente.guardar_docs(db, args.id, leer(args.cv), leer(args.carta),
                                                                leer(args.respuestas), leer(args.consejos))}
        elif args.accion == "formulario":
            out = agente.leer_formulario(cfg, db, args.id)
        else:
            out = agente.guardar_plan(cfg, db, args.id, agente.leer_json(args.archivo))
    except (ValueError, ValidationError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
