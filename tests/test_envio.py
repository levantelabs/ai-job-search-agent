"""Envío automático: se prueba contra formularios locales que imitan a Ashby, Greenhouse y Lever.
Ningún test toca una web real ni llama a Claude."""
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from jobhunt import envio
from jobhunt import formularios as fm
from jobhunt.config import Config, EnvioCfg
from jobhunt.db import DB

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def nav():
    with fm.Navegador(visible=False) as n:
        yield n


@pytest.fixture
def db(tmp_path):
    return DB(tmp_path / "t.db")


@pytest.fixture
def cv(tmp_path):
    p = tmp_path / "Ana_CV.pdf"
    p.write_bytes(b"%PDF-1.4 prueba")
    return p


def campos_de(nav, nombre):
    page = nav.pagina()
    fm.abrir(page, (FIX / nombre).as_uri())
    return page, fm.extraer(page)


def r(valor, accion="rellenar"):
    return {"accion": accion, "valor": valor}


def enviado(page):
    return json.loads(page.inner_text("#sent"))


# ------------------------------------------------------------------ utilidades puras
def test_mejor_opcion():
    ops = ["Yes, I consent", "No, I do not consent"]
    assert fm.mejor_opcion("Yes", ops) == "Yes, I consent"
    assert fm.mejor_opcion("no", ["Yes", "No"]) == "No"
    assert fm.mejor_opcion("Decline to self identify", ["Male", "Female", "Decline to self-identify"]) == "Decline to self-identify"
    assert fm.mejor_opcion("Klingon", ["English", "Spanish"]) is None


def test_es_exito():
    assert fm.es_exito("", "Thank you for applying to Acme")
    assert fm.es_exito("", "Your application was successfully submitted.")
    assert fm.es_exito("https://jobs.lever.co/acme/123/thanks", "")
    assert not fm.es_exito("", "Please fill out this field")


def test_claves_duplicadas():
    cs = fm.asignar_claves([{"etiqueta": "Type your response", "tipo": "texto"}, {"etiqueta": "Type your response", "tipo": "texto"},
                            {"etiqueta": "Resume", "tipo": "archivo"}])
    assert [c.clave for c in cs] == ["type your response", "type your response #2", "resume (archivo)"]


def test_validar_plan_no_inventa_ni_deja_obligatorias():
    campos = [
        {"clave": "visa", "etiqueta": "Do you require visa sponsorship?", "tipo": "combo", "obligatorio": True, "opciones": ["Yes", "No"]},
        {"clave": "salary", "etiqueta": "Salary expectations", "tipo": "texto", "obligatorio": True, "opciones": []},
        {"clave": "web", "etiqueta": "Website", "tipo": "texto", "obligatorio": False, "opciones": []},
        {"clave": "cv (archivo)", "etiqueta": "Resume", "tipo": "archivo", "obligatorio": True, "opciones": []},
        {"clave": "gender", "etiqueta": "Gender", "tipo": "opcion", "obligatorio": False, "opciones": ["Male", "Decline"]},
    ]
    propuestas = [
        {"clave": "visa", "accion": "rellenar", "valor": "Maybe", "origen": "perfil", "comentario": ""},
        {"clave": "web", "accion": "falta_dato", "valor": "", "origen": "ninguno", "comentario": "¿Tienes web?"},
        {"clave": "cv (archivo)", "accion": "rellenar", "valor": "cv", "origen": "documento", "comentario": ""},
        {"clave": "gender", "accion": "rellenar", "valor": "decline", "origen": "perfil", "comentario": ""},
    ]
    plan = {p["clave"]: p for p in envio.validar_plan(campos, propuestas, {}, {"cv"})}
    assert plan["visa"]["accion"] == "falta_dato"          # «Maybe» no es una opción
    assert plan["salary"]["accion"] == "falta_dato"        # obligatoria y Claude no contestó
    assert plan["web"]["accion"] == "omitir"               # opcional: en blanco, no bloquea
    assert plan["cv (archivo)"]["accion"] == "rellenar"
    assert plan["gender"]["valor"] == "Decline"            # se normaliza a la opción exacta
    assert len(envio.faltan(list(plan.values()))) == 2
    # Con tus respuestas guardadas deja de faltar nada, y mandan sobre lo que dijo Claude.
    plan2 = envio.validar_plan(campos, propuestas, {"Do you require visa sponsorship?": "No", "Salary expectations": "120k CHF"}, {"cv"})
    assert not envio.faltan(plan2)
    assert {p["clave"]: p["valor"] for p in plan2}["visa"] == "No"


def test_archivo_que_no_existe_bloquea():
    campos = [{"clave": "carta (archivo)", "etiqueta": "Cover letter", "tipo": "archivo", "obligatorio": True, "opciones": []}]
    plan = envio.validar_plan(campos, [{"clave": "carta (archivo)", "accion": "rellenar", "valor": "carta", "origen": "documento", "comentario": ""}], {}, {"cv"})
    assert plan[0]["accion"] == "falta_dato"


# ------------------------------------------------------------------ formularios en un navegador real
def test_ashby_extraer_rellenar_enviar(nav, cv):
    page, campos = campos_de(nav, "form_ashby.html")
    por = {c.clave: c for c in campos}
    assert "legal name (archivo)" not in por                         # el «autorrellenar» de Ashby no es el CV
    assert por["resume (archivo)"].tipo == "archivo" and por["resume (archivo)"].obligatorio
    auth = por["are you authorized to work in the country where the job is located"]
    assert auth.tipo == "opcion" and auth.opciones == ["Yes", "No"] and auth.obligatorio
    assert por["where are you currently located"].tipo == "combo_busqueda"
    assert por["i confirm i have read the above"].tipo == "casilla"
    assert not any("recaptcha" in c.clave for c in campos)
    respuestas = {
        "legal name": r("Ana Pérez García"), "email": r("d@example.com"), "resume (archivo)": r("cv"),
        "where are you currently located": r("Madrid"), auth.clave: r("Yes"),
        "additional information": r("", "omitir"), "i confirm i have read the above": r("sí"),
    }
    assert fm.rellenar(page, campos, respuestas, {"cv": cv}) == []
    assert fm.enviar(page, timeout_seg=5) == "enviada"
    s = enviado(page)
    assert s == {"name": "Ana Pérez García", "email": "d@example.com", "file": "Ana_CV.pdf", "auth": "Yes",
                 "loc": "Madrid, Spain", "extra": "", "confirm": True}
    page.close()


def test_greenhouse_extraer_rellenar_enviar(nav, cv):
    page, campos = campos_de(nav, "form_greenhouse.html")
    por = {c.clave: c for c in campos}
    visa = por["do you require visa sponsorship"]
    assert visa.tipo == "combo" and visa.opciones == ["Yes", "No"] and visa.obligatorio
    assert por["resume cv (archivo)"].tipo == "archivo"
    assert por["which tools have you used"].tipo == "multiple"
    assert por["which tools have you used"].opciones == ["Python", "SQL", "Rust"]
    assert len(campos) == 7                                           # ni el botón «Apply» ni el input auxiliar
    respuestas = {
        "first name": r("Ana"), "email": r("d@example.com"), "resume cv (archivo)": r("cv"), visa.clave: r("No"),
        "why us": r("Porque hago que las cosas ocurran."), "which tools have you used": r("Python | SQL"),
    }
    assert fm.rellenar(page, campos, respuestas, {"cv": cv}) == []
    assert fm.enviar(page, timeout_seg=5) == "enviada"
    s = enviado(page)
    assert s["visa"] == "No" and s["tools"] == ["a", "b"] and s["web"] == "" and s["file"] == "Ana_CV.pdf"
    page.close()


def test_lever_extraer_rellenar_enviar(nav, cv):
    page, campos = campos_de(nav, "form_lever.html")
    por = {c.clave: c for c in campos}
    auth = por["are you legally authorized to work in the country for which you are applying"]
    assert auth.tipo == "opcion" and auth.opciones == ["Yes", "No"] and auth.obligatorio
    assert por["how did you hear about us"].opciones == ["LinkedIn", "Friend or Family", "Other"]
    assert por["current location"].tipo == "combo_busqueda"
    assert not por["gender"].obligatorio
    respuestas = {
        "resume cv (archivo)": r("cv"), "full name": r("Ana Pérez García"), "email": r("d@example.com"),
        "current location": r("Madrid"), auth.clave: r("Yes"), "how did you hear about us": r("LinkedIn"),
        "gender": r("Decline to self identify"),
        "acme has my consent to contact me about future job opportunities": r("no"),
    }
    assert fm.rellenar(page, campos, respuestas, {"cv": cv}) == []
    assert fm.enviar(page, timeout_seg=5) == "enviada"
    s = enviado(page)
    assert s["cards[a][field0]"] == "Yes" and s["eeo[gender]"] == "Decline to self-identify"
    assert s["loc"].startswith("Madrid") and "consent[marketing]" not in s
    page.close()


def test_obligatoria_sin_respuesta_no_se_envia(nav, cv):
    page, campos = campos_de(nav, "form_lever.html")
    problemas = fm.rellenar(page, campos, {"full name": r("Ana")}, {"cv": cv})
    assert any("Obligatoria sin respuesta" in p for p in problemas)
    page.close()


def test_envio_fallido_se_detecta(nav, cv):
    page, campos = campos_de(nav, "form_greenhouse.html")
    fm.rellenar(page, campos, {"first name": r("Ana")}, {"cv": cv})
    with pytest.raises(fm.ErrorFormulario, match="no se envió"):
        fm.enviar(page, timeout_seg=3)
    page.close()


# ------------------------------------------------------------------ cola, límites y estados
def cfg_de(tmp_path, **kw):
    base = dict(carpeta=tmp_path / "envios", navegador_visible=False, cv_adaptado=True, pausa_min_seg=0, pausa_max_seg=0)
    base.update(kw)
    return Config(envio=EnvioCfg(**base))


def oferta(db, i, company="Acme AI", fixture="form_lever.html", score=90):
    jid, _ = db.upsert_listing({"source": "ats", "source_id": str(i), "url": "x", "title": f"FDE {i}", "company": company,
                                "location": "Zurich", "posted_at": "2026-12-01"}, "t")
    db.update_job(jid, ats="lever", apply_url=(FIX / fixture).as_uri(), score=score)
    return jid


PLAN_LEVER = {
    "resume cv (archivo)": "cv", "full name": "Ana Pérez García", "email": "d@example.com", "current location": "Madrid",
    "are you legally authorized to work in the country for which you are applying": "Yes", "how did you hear about us": "LinkedIn",
}


def aprobar_con_plan(cfg, db, jid, monkeypatch, tmp_path):
    monkeypatch.setattr(envio, "load_perfil", lambda: "- Nombre: Ana Pérez García")
    carpeta = cfg.envio.carpeta / str(jid)
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / "Ana_Perez_Garcia_CV.pdf").write_bytes(b"%PDF-1.4")
    plan = [{"clave": k, "etiqueta": k, "tipo": "texto", "obligatorio": True, "opciones": [], "accion": "rellenar",
             "valor": v, "origen": "perfil", "comentario": ""} for k, v in PLAN_LEVER.items()]
    envio.guardar_plan(db, jid, db.get_job(jid)["apply_url"], plan)
    db.set_envio(jid, "lista")
    assert envio.aprobar(db, [jid]) == 1


def test_cola_envia_y_marca_aplicada(db, tmp_path, monkeypatch, nav):
    cfg = cfg_de(tmp_path)
    jid = oferta(db, 1)
    aprobar_con_plan(cfg, db, jid, monkeypatch, tmp_path)
    p = envio.enviar_cola(cfg, db, dormir=lambda s: None, nav=nav)
    job = db.get_job(jid)
    assert p.stats == {"enviada": 1}
    assert job["envio_estado"] == "enviada" and job["status"] == "aplicada" and job["applied_at"] == date.today().isoformat()
    assert (cfg.envio.carpeta / str(jid) / "antes.png").exists() and (cfg.envio.carpeta / str(jid) / "despues.png").exists()


def test_prueba_rellena_pero_no_envia(db, tmp_path, monkeypatch, nav):
    cfg = cfg_de(tmp_path)
    jid = oferta(db, 1)
    aprobar_con_plan(cfg, db, jid, monkeypatch, tmp_path)
    p = envio.enviar_cola(cfg, db, prueba=True, nav=nav)
    job = db.get_job(jid)
    assert p.stats == {"prueba": 1}
    assert job["envio_estado"] == "aprobada" and job["status"] == "nueva" and job["applied_at"] is None


def test_sin_aprobar_no_se_envia(db, tmp_path):
    cfg = cfg_de(tmp_path)
    jid = oferta(db, 1)
    db.set_envio(jid, "lista")
    p = envio.enviar_cola(cfg, db, ids=[jid])
    assert p.stats == {} and db.get_job(jid)["envio_estado"] == "lista"


def test_limite_por_empresa_y_diario(db, tmp_path, monkeypatch, nav):
    cfg = cfg_de(tmp_path, max_por_empresa=1, max_diarias=2)
    a, b, c = oferta(db, 1), oferta(db, 2), oferta(db, 3, company="Otra SA")
    for j in (a, b, c):
        aprobar_con_plan(cfg, db, j, monkeypatch, tmp_path)
    p = envio.enviar_cola(cfg, db, dormir=lambda s: None, nav=nav)
    assert p.stats == {"enviada": 2, "en espera": 1}
    assert db.get_job(a)["envio_estado"] == "enviada" and db.get_job(c)["envio_estado"] == "enviada"
    assert db.get_job(b)["envio_estado"] == "aprobada"               # segunda a la misma empresa: espera
    d = oferta(db, 4, company="Tercera")
    aprobar_con_plan(cfg, db, d, monkeypatch, tmp_path)
    assert "tope diario" in envio.motivo_limite(cfg, db, db.get_job(d))
    assert envio.motivo_limite(cfg, db, db.get_job(d), hoy=date.today() + timedelta(days=1)) == ""


def test_formulario_que_cambia_no_se_envia(db, tmp_path, monkeypatch, nav):
    cfg = cfg_de(tmp_path)
    jid = oferta(db, 1, fixture="form_greenhouse.html")           # plan de Lever contra otro formulario
    aprobar_con_plan(cfg, db, jid, monkeypatch, tmp_path)
    envio.enviar_cola(cfg, db, nav=nav)
    job = db.get_job(jid)
    assert job["envio_estado"] == "error" and "ha cambiado" in job["envio_detalle"] and job["status"] == "nueva"


def test_responder_completa_otras_candidaturas(db, tmp_path, monkeypatch):
    cfg = cfg_de(tmp_path)
    monkeypatch.setattr(envio, "load_perfil", lambda: "- Nombre: Ana")
    ids = [oferta(db, 1), oferta(db, 2, company="Otra")]
    for jid in ids:
        plan = [{"clave": "visa", "etiqueta": "Do you require visa sponsorship?", "tipo": "combo", "obligatorio": True,
                 "opciones": ["Yes", "No"], "accion": "falta_dato", "valor": "", "origen": "ninguno", "comentario": "?"}]
        envio.guardar_plan(db, jid, "x", plan)
        db.set_envio(jid, "necesita_datos")
    assert envio.responder(cfg, db, ids[0], {"visa": "No"}) == []
    assert [db.get_job(j)["envio_estado"] for j in ids] == ["lista", "lista"]   # contestada una vez, vale para las dos
    assert db.respuestas_guardadas() == {"Do you require visa sponsorship?": "No"}


def test_auto_aprobar_solo_desde_la_nota_configurada(db, tmp_path):
    cfg = cfg_de(tmp_path, auto_aprobar_desde=85)
    alta, baja = oferta(db, 1, score=90), oferta(db, 2, company="Otra", score=80)
    for jid in (alta, baja):
        envio._estado_tras_plan(cfg, db, db.get_job(jid), [])
    assert db.get_job(alta)["envio_estado"] == "aprobada" and db.get_job(baja)["envio_estado"] == "lista"


def test_pdf_del_cv(nav, tmp_path):
    destino = fm.pdf_desde_html(nav, envio.html_documento("# Ana\n\n- Hago que las cosas ocurran", "CV"), tmp_path / "cv.pdf")
    assert destino.read_bytes()[:4] == b"%PDF" and destino.stat().st_size > 1000


# ------------------------------------------------------------------ modo sin clave (agente)
EVALUACION = {
    "requisitos": [
        {"requisito": "Permiso de trabajo en EE. UU.", "tipo": "eliminatorio", "cumple": "no", "evidencia": "No lo tiene"},
        {"requisito": "Python", "tipo": "importante", "cumple": "sí", "evidencia": "Lo usa a diario"},
    ],
    "nota": 82, "veredicto": "aplicar", "resumen": "Encaja en el rol", "puntos_fuertes": ["Python"],
    "carencias": ["Permiso"], "seniority": "senior", "modalidad": "remoto", "salario": "", "idioma_oferta": "en",
}


def test_agente_guarda_nota_con_los_mismos_filtros(db):
    from pydantic import ValidationError

    from jobhunt import agente
    jid = oferta(db, 1, score=None)
    db.update_job(jid, description="We need a Forward Deployed Engineer.")
    assert [j["id"] for j in agente.pendientes_puntuar(db)] == [jid]
    ev = agente.guardar_nota(db, jid, EVALUACION)
    assert ev["nota"] == 45 and ev["veredicto"] == "no aplicar" and ev["nota_modelo"] == 82
    assert db.get_job(jid)["score"] == 45 and agente.pendientes_puntuar(db) == []
    with pytest.raises(ValidationError):
        agente.guardar_nota(db, jid, {**EVALUACION, "nota": 140})
    assert "esquema_json" in agente.instrucciones("puntuar") and agente.instrucciones("documentos")["reglas"]


def test_agente_prepara_formulario_sin_clave(db, tmp_path, nav, monkeypatch):
    from jobhunt import agente
    cfg = cfg_de(tmp_path)
    monkeypatch.setattr(agente, "load_perfil", lambda: "- Nombre: Ada Lovelace")
    jid = oferta(db, 1)
    with pytest.raises(ValueError):
        agente.leer_formulario(cfg, db, jid, nav)  # sin CV adaptado no se sigue
    with pytest.raises(ValueError):
        agente.guardar_docs(db, jid, "corto", "corta")
    avisos = agente.guardar_docs(db, jid, "# Ada Lovelace\n\n" + "Ingeniera de IA aplicada. " * 30,
                                 "Dear team, " + "I build things that ship. " * 15)
    assert isinstance(avisos, str) and "cv" in agente.oferta(db, jid)["documentos"]
    leido = agente.leer_formulario(cfg, db, jid, nav)
    assert leido["campos"] and "cv" in leido["archivos_disponibles"]
    assert db.get_job(jid)["envio_estado"] == "preparando"
    respuestas = []
    for c in leido["campos"]:
        if c["tipo"] == "archivo":
            respuestas.append({"clave": c["clave"], "accion": "rellenar", "valor": "cv", "origen": "documento", "comentario": ""})
        else:
            respuestas.append({"clave": c["clave"], "accion": "falta_dato", "valor": "", "origen": "ninguno",
                               "comentario": "¿Qué respondo?"})
    out = agente.guardar_plan(cfg, db, jid, {"respuestas": respuestas})
    obligatorias = [c for c in leido["campos"] if c["obligatorio"] and c["tipo"] != "archivo"]
    assert out["estado"] == "necesita_datos" and len(out["faltan"]) == len(obligatorias)
    assert envio.leer_plan(db, jid)["plan"]


def test_casillas_sueltas_bajo_una_pregunta_son_una_sola(nav):
    page, campos = campos_de(nav, "form_casillas.html")
    try:
        por = {c.etiqueta: c for c in campos}
        oficinas = por["Which offices would you consider?"]
        assert oficinas.tipo == "multiple" and oficinas.opciones == ["Zurich", "Amsterdam", "Remote"] and oficinas.obligatorio
        assert por["Privacy notice"].tipo == "casilla" and len(campos) == 3
        problemas = fm.rellenar(page, campos, {oficinas.clave: {"accion": "rellenar", "valor": "Zurich | Remote"},
                                               por["Privacy notice"].clave: {"accion": "rellenar", "valor": "sí"}}, {})
        assert problemas == []
        assert page.evaluate("[...document.querySelectorAll('input:checked')].map(e => e.id)") == ["q1_a", "q1_c", "q2"]
    finally:
        page.close()


def test_el_cv_se_adjunta_aunque_nadie_lo_pida():
    campos = [{"clave": "resume (archivo)", "etiqueta": "Resume", "tipo": "archivo", "obligatorio": False, "opciones": []},
              {"clave": "cover letter (archivo)", "etiqueta": "Cover Letter", "tipo": "archivo", "obligatorio": False, "opciones": []}]
    plan = envio.validar_plan(campos, [], {}, {"cv", "carta"})
    assert (plan[0]["accion"], plan[0]["valor"]) == ("rellenar", "cv") and plan[1]["accion"] == "omitir"
    assert envio.validar_plan(campos, [], {}, set())[0]["accion"] == "omitir"


# ------------------------------------------------------------------ arreglos de la revisión
def test_frase_de_gracias_previa_no_cuenta_como_envio(nav, tmp_path):
    f = tmp_path / "falso.html"
    f.write_text("""<html><body><p>Thank you for your interest in applying to Acme.</p>
      <form onsubmit="document.getElementById('e').style.display='block'; return false">
      <input name="n"><div id="e" class="error" role="alert" style="display:none">This field is required</div>
      <button type="submit">Submit</button></form></body></html>""", encoding="utf-8")
    page = nav.pagina()
    try:
        fm.abrir(page, f.as_uri())
        with pytest.raises(fm.ErrorFormulario):
            fm.enviar(page, timeout_seg=3)
    finally:
        page.close()


def test_la_cola_no_envia_lo_quitado_ni_lo_ya_aplicado(db, tmp_path, monkeypatch, nav):
    cfg = cfg_de(tmp_path, max_por_empresa=9)
    a, b, c = (oferta(db, i) for i in (1, 2, 3))
    for j in (a, b, c):
        aprobar_con_plan(cfg, db, j, monkeypatch, tmp_path)
    db.set_envio(b, "lista", "quitada de la cola")       # la quitas
    db.set_status(c, "aplicada", 7)                       # ya aplicaste a mano
    p = envio.enviar_cola(cfg, db, dormir=lambda s: None, nav=nav, ids=[a, b, c])
    assert p.stats.get("enviada") == 1 and db.get_job(b)["envio_estado"] == "lista"
    assert db.get_job(c)["envio_estado"] == "aprobada" and db.get_job(a)["envio_estado"] == "enviada"
    assert envio.enviar_cola(cfg, db, nav=nav, ids=[]).stats == {}   # «--id» vacío no envía la cola entera


def test_no_se_vuelve_a_preparar_lo_enviado(db, tmp_path, monkeypatch, nav):
    from jobhunt import agente
    cfg = cfg_de(tmp_path)
    jid = oferta(db, 1)
    aprobar_con_plan(cfg, db, jid, monkeypatch, tmp_path)
    envio.enviar_cola(cfg, db, dormir=lambda s: None, nav=nav)
    assert db.get_job(jid)["envio_estado"] == "enviada"
    with pytest.raises(ValueError):
        agente.leer_formulario(cfg, db, jid, nav)
    with pytest.raises(ValueError):
        agente.guardar_plan(cfg, db, jid, {"respuestas": []})
    assert envio.preparar(cfg, db, jid, nav) == "enviada" and envio.aprobar(db, [jid]) == 0


def test_prioridad_suiza_y_empresas_prioritarias(db, tmp_path):
    from jobhunt.config import Empresa
    cfg = cfg_de(tmp_path)
    cfg.empresas = [Empresa("OpenAI", "ashby", "openai", prioritaria=True, max_envios=5, dias_envios=180)]
    madrid = oferta(db, 1, score=95)
    zurich = oferta(db, 2, score=60)
    tokio = oferta(db, 3, company="OpenAI", score=40)
    db.update_job(madrid, location="Madrid, Spain"); db.update_job(tokio, location="Tokyo, Japan")
    orden = [j["id"] for j in envio.ordenar(cfg, [db.get_job(i) for i in (madrid, zurich, tokio)])]
    assert orden == [zurich, tokio, madrid]
    for i in range(10, 15):
        j = oferta(db, i, company="OpenAI"); db.set_status(j, "aplicada", 7)
    assert "5 candidaturas a OpenAI en 180 días" in envio.motivo_limite(cfg, db, db.get_job(tokio))
    assert "España" in envio.motivo_limite(cfg, db, db.get_job(madrid))
    cfg.envio.espana_aprobadas = (madrid,)
    assert envio.motivo_limite(cfg, db, db.get_job(madrid)) == ""


def test_dashboard_rechaza_peticiones_de_otros_sitios(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from jobhunt import web
    monkeypatch.setattr(web, "db", DB(tmp_path / "w.db"))
    cl = TestClient(web.app, follow_redirects=False)
    assert cl.post("/envios/aprobar", data={"todas": "1"}).status_code == 303
    assert cl.post("/envios/aprobar", data={"todas": "1"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert cl.post("/envios/aprobar", data={"todas": "1"}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert cl.get("/envios", headers={"host": "evil.example"}).status_code == 403
    r = cl.post("/envios/aprobar", data={"todas": "1", "volver": "//evil.example"})
    assert r.headers["location"] == "/envios"
    assert cl.post("/anadir", data={"enlace": "http://127.0.0.1:1/x"}).status_code == 400


def test_las_recientes_van_antes_que_las_de_mejor_nota(db, tmp_path):
    cfg = cfg_de(tmp_path)
    hace = lambda dias: (date.today() - timedelta(days=dias)).isoformat()
    vieja, nueva, nueva_mejor, sin_fecha, madrid_hoy = (oferta(db, i, score=s) for i, s in
                                                        enumerate((95, 60, 70, 99, 90), start=1))
    for j, dias in ((vieja, 20), (nueva, 0), (nueva_mejor, 1), (madrid_hoy, 0)):
        db.update_job(j, posted_at=hace(dias))
    db.update_job(sin_fecha, posted_at=None)
    db.update_job(madrid_hoy, location="Madrid, Spain")
    jobs = [db.get_job(i) for i in (vieja, nueva, nueva_mejor, sin_fecha, madrid_hoy)]
    assert [j["id"] for j in envio.ordenar(cfg, jobs)] == [nueva_mejor, nueva, vieja, sin_fecha, madrid_hoy]
