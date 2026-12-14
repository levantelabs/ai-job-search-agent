from datetime import date, timedelta
from pathlib import Path

import pytest

from jobhunt.ats import AtsJob, best_match, parse_ats_url, slug_candidates, title_similarity
from jobhunt.db import DB, dedupe_key
from jobhunt.linkedin import parse_detail, parse_search
from jobhunt.pipeline import is_excluded

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def db(tmp_path):
    return DB(tmp_path / "t.db")


def card(i="1", title="Forward Deployed Engineer", company="Acme AI"):
    return {"source": "linkedin", "source_id": i, "url": f"https://x/{i}", "title": title, "company": company,
            "location": "Madrid", "posted_at": "2026-11-28"}


def test_parse_search_fixture():
    jobs = parse_search((FIX / "linkedin_search.html").read_text(encoding="utf-8"))
    assert len(jobs) >= 5
    j = jobs[0]
    assert j["source_id"].isdigit() and j["title"] and j["company"] and j["url"].startswith("https://")
    assert "?" not in j["url"]


def test_parse_detail_fixture():
    d = parse_detail((FIX / "linkedin_detail.html").read_text(encoding="utf-8"))
    assert d["title"] == "Mid Forward Deployed Engineer"
    assert d["company"] == "Prosper AI"
    assert d["location"].startswith("Barcelona")
    assert d["offsite"] is True
    assert len(d["description"]) > 500
    assert "Employment type" in d["criteria"] or d["criteria"]


def test_dedupe_same_job_reposted(db):
    a, new_a = db.upsert_listing(card("1"), "s1")
    b, new_b = db.upsert_listing(card("2", title="Forward  Deployed Engineer!"), "s2")
    c, new_c = db.upsert_listing(card("1"), "s3")
    assert new_a and not new_b and not new_c
    assert a == b == c
    assert dedupe_key("Acme AI", "FDE") != dedupe_key("Other", "FDE")


def test_status_flow_sets_follow_up(db):
    jid, _ = db.upsert_listing(card(), "s")
    db.set_status(jid, "aplicada", follow_up_days=7)
    job = db.get_job(jid)
    assert job["applied_at"] == date.today().isoformat()
    assert job["next_action_at"] == (date.today() + timedelta(days=7)).isoformat()
    assert db.follow_ups_due() == []
    db.update_job(jid, next_action_at=date.today().isoformat())
    assert [j["id"] for j in db.follow_ups_due()] == [jid]
    db.set_status(jid, "rechazada", follow_up_days=7)
    assert db.get_job(jid)["next_action_at"] is None
    with pytest.raises(ValueError):
        db.set_status(jid, "inventado", 7)


def test_slug_candidates():
    assert slug_candidates("Prosper AI")[:2] == ["prosperai", "prosper-ai"]
    assert "acme" in slug_candidates("Acme Technologies, Inc.")


def test_title_matching():
    jobs = [AtsJob("ashby", "x", "Senior AI Engineer", "u1", "a1", "Barcelona"),
            AtsJob("ashby", "x", "Mid Forward Deployed Engineer", "u2", "a2", "Barcelona")]
    hit = best_match(jobs, "Mid Forward Deployed Engineer", "Barcelona, Catalonia, Spain")
    assert hit and hit.url == "u2" and hit.match == 1.0
    assert best_match(jobs, "Account Executive") is None
    assert title_similarity("Forward Deployed Engineer (AI)", "Forward Deployed Engineer - AI") > 0.85


def test_parse_ats_url():
    assert parse_ats_url("https://jobs.ashbyhq.com/prosper-ai/7784d5bc") == ("ashby", "prosper-ai", "7784d5bc")
    assert parse_ats_url("https://job-boards.greenhouse.io/anthropic/jobs/5456619008") == (
        "greenhouse", "anthropic", "5456619008")
    assert parse_ats_url("https://jobs.lever.co/acme/abc-123/apply")[:2] == ("lever", "acme")
    assert parse_ats_url("https://example.com/careers/1") is None


def test_excluded_titles():
    assert is_excluded("AI Engineer Intern", ["intern"])
    assert not is_excluded("Forward Deployed Engineer", ["intern"])


class _FakeStream:
    def __init__(self, parsed, stop="end_turn"):
        self.msg = type("M", (), {"parsed_output": parsed, "stop_reason": stop})()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.msg


class _FakeClient:
    def __init__(self, parsed, stop="end_turn"):
        self.calls = []
        outer = self

        class Messages:
            def stream(self, **kw):
                outer.calls.append(kw)
                return _FakeStream(parsed, stop)

        self.beta = type("B", (), {"messages": Messages()})()


def _evaluacion():
    return _ev()


def _ev(nota=82, veredicto="aplicar", requisitos=()):
    from jobhunt.ai import Evaluacion, Requisito
    reqs = [Requisito(requisito=r, tipo=t, cumple=c, evidencia="") for r, t, c in requisitos]
    return Evaluacion(requisitos=reqs, nota=nota, veredicto=veredicto, resumen="r", puntos_fuertes=["a"],
                      carencias=[], seniority="mid", modalidad="Madrid híbrido", salario="", idioma_oferta="en")


def test_ai_score_request_shape():
    from jobhunt.ai import AI, Evaluacion
    fake = _FakeClient(_evaluacion())
    ev = AI("claude-opus-5-5", "low", "high", client=fake).score("PERFIL", {"title": "FDE", "description": "x"})
    assert ev.nota == 82
    kw = fake.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["output_format"] is Evaluacion
    assert kw["output_config"] == {"effort": "low"} and kw["fallbacks"] == "default"
    assert "PERFIL" in kw["messages"][0]["content"]


def test_ai_raises_on_refusal():
    from jobhunt.ai import AI
    with pytest.raises(RuntimeError):
        AI("m", client=_FakeClient(None, stop="refusal")).score("p", {"title": "t"})


def test_score_pending_saves_scores(db):
    from jobhunt.ai import AI
    from jobhunt.config import Config
    from jobhunt.pipeline import Progress, score_pending
    jid, _ = db.upsert_listing(card(), "s")
    db.update_job(jid, description="desc")
    p = Progress()
    score_pending(Config(), db, AI("m", client=_FakeClient(_evaluacion())), p, lambda *a: None)
    job = db.get_job(jid)
    assert p.scored == 1 and job["score"] == 82 and job["score_json"]["veredicto"] == "aplicar"


def test_hard_gate_caps_score():
    from jobhunt.ai import NOTA_MAX_CON_ELIMINATORIO, aplicar_filtros
    d = aplicar_filtros(_ev(88, "aplicar ya", [("UK right to work", "eliminatorio", "no"),
                                                ("Python", "importante", "sí")]))
    assert d["nota"] == NOTA_MAX_CON_ELIMINATORIO and d["veredicto"] == "no aplicar" and d["nota_modelo"] == 88
    assert d["requisitos_duros_no_cumplidos"] == ["UK right to work"]
    d = aplicar_filtros(_ev(80, "aplicar", [("Spanish", "eliminatorio", "desconocido")]))
    assert d["nota"] == 80 and d["eliminatorios_por_confirmar"] == ["Spanish"]


def test_fabrication_check():
    from jobhunt.ai import verificar_hechos
    perfil = "Lideró una CDP en Iberia con BigQuery y GA4. 3 años de Python."
    avisos = verificar_hechos("Led a CDP at Iberia with BigQuery, GA4 and LangChain, cutting costs 35%. "
                              "3+ years of Python. Excited about Cohere.", perfil, "Cohere is hiring")
    assert "término «LangChain»" in avisos and "cifra «35%»" in avisos
    assert not any("Iberia" in a or "BigQuery" in a or "Cohere" in a or "«3+»" in a for a in avisos)


def test_reposts_counted_and_company_suffixes(db):
    a, _ = db.upsert_listing(card("1", company="Docker, Inc"), "s")
    b, new = db.upsert_listing(card("2", company="Docker"), "s")
    assert a == b and not new and db.get_job(a)["reposts"] == 1
    db.upsert_listing({**card("ashby:x", company="Docker"), "source": "ats"}, "vigilada")
    assert db.get_job(a)["reposts"] == 1  # verla también en la web de la empresa no es republicarla


def test_parse_workday_and_personio_urls():
    assert parse_ats_url("https://salesforce.wd12.myworkdayjobs.com/en-US/External_Career_Site/job/Oslo/FDE_JR1") == (
        "workday", "salesforce.wd12/External_Career_Site", "/job/Oslo/FDE_JR1")
    assert parse_ats_url("https://acme.jobs.personio.de/job/123?lang=en") == ("personio", "acme", "123")


def test_teamtailor_rss():
    from jobhunt.ats import _teamtailor

    class R:
        status_code = 200
        text = """<rss xmlns:tt="https://teamtailor.com/locations"><channel><item>
          <title>Data &amp; AI Analyst</title><description>&lt;p&gt;Hola&lt;/p&gt;</description>
          <pubDate>Tue, 08 Dec 2026 10:51:27 +0100</pubDate><link>https://careers.acme.com/jobs/77-data-ai</link>
          <remoteStatus>onsite</remoteStatus><tt:locations><tt:location><tt:name>HQ</tt:name><tt:city>Zug</tt:city>
          <tt:country>Switzerland</tt:country></tt:location></tt:locations></item></channel></rss>"""
        content = text.encode()

    class Http:
        def get(self, url, **kw):
            assert url == "https://careers.acme.com/jobs.rss"
            return R()

    (j,) = _teamtailor(Http(), "careers.acme.com")
    assert (j.job_id, j.title, j.location, j.posted, j.remote) == (
        "77", "Data & AI Analyst", "Zug, Switzerland", "2026-12-08", False)
    assert j.description.strip() == "Hola"


def test_linkedin_closed_detection():
    html = (FIX / "linkedin_detail.html").read_text(encoding="utf-8")
    assert parse_detail(html)["closed"] is False
    closed = html + '<figcaption class="closed-job__flavor--closed">No longer accepting applications</figcaption>'
    assert parse_detail(closed)["closed"] is True


def test_location_filter():
    from jobhunt.config import load_config
    from jobhunt.pipeline import location_ok
    cfg = load_config()
    for ok in ["Madrid, Spain", "Germany, Bosnia, Spain", "London, United Kingdom; Remote - Europe", "EMEA (Remote)",
               "Remote", "Zürich, Switzerland", "Amsterdam", "BE-Belgium-Remote", "København",
               "Europe, Brussels, Munich, London"]:
        assert location_ok(ok, cfg), ok
    for bad in ["Remote - California", "US - Remote", "Bangalore - Remote", "Tokyo, Japan", "Milan, Italy",
                "Munich, Germany", "Berlin",
                "Remote-Friendly (Travel-Required) | San Francisco, CA", "Remote - France", "CO-Colombia-Remote",
                "London, United Kingdom"]:
        assert not location_ok(bad, cfg), bad
    assert location_ok("Europe, Paris, London", cfg, remote=True)  # Ashby marca isRemote aparte
    assert not location_ok("Europe, Paris, London", cfg)
    assert not location_ok("Tokyo, Japan", cfg, remote=True)


def test_seguimiento_registra_correo_entrevista_y_pendiente(db):
    jid, _ = db.upsert_listing(card(), "s")
    db.set_status(jid, "aplicada", follow_up_days=7)
    j = db.registrar(jid, estado="entrevista", correo="Invitan a una primera llamada de 30 min",
                     correo_url="https://mail.google.com/x", contacto="Ana, recruiter", pendiente="Elegir fecha")
    assert j["status"] == "entrevista" and j["contacto"] == "Ana, recruiter" and j["correo_resumen"].startswith("Invitan")
    assert [c["id"] for c in db.con_pendiente()] == [jid] and db.proximas_entrevistas() == []
    cuando = (date.today() + timedelta(days=3)).isoformat() + "T10:30"
    j = db.registrar(jid, entrevista=cuando, pendiente="")
    assert j["entrevista_at"] == cuando and j["pendiente"] is None and j["correo_resumen"].startswith("Invitan")
    assert [c["id"] for c in db.proximas_entrevistas()] == [jid] and db.con_pendiente() == []
    assert [c["id"] for c in db.candidaturas()] == [jid]
    with pytest.raises(ValueError):
        db.registrar(jid, entrevista="mañana a las 10")
    db.registrar(jid, estado="rechazada", correo="Rechazo")
    assert db.candidaturas() == [] and db.proximas_entrevistas() == []


def test_parse_jobposting_de_cualquier_web():
    from jobhunt.linkedin import parse_jobposting
    html = '''<html><script type="application/ld+json">{"@type": "JobPosting", "title": "Data & AI Analyst",
      "datePosted": "2026-10-07T09:09:55+02:00", "hiringOrganization": {"name": "Acme Europe"},
      "jobLocation": [{"address": {"addressLocality": "Bruxelles", "addressRegion": "Belgium"}}],
      "description": "<p>Deploy AI.</p><ul><li>Power BI</li></ul>"}</script></html>'''
    d = parse_jobposting(html)
    assert d["title"] == "Data & AI Analyst" and d["company"] == "Acme Europe" and d["location"] == "Bruxelles, Belgium"
    assert d["posted_at"] == "2026-10-07" and "Power BI" in d["description"]
    assert parse_jobposting("<html><body>nada</body></html>") is None


def test_filtros_de_titulo_y_ubicacion_afinados():
    import re

    from jobhunt.config import load_config
    from jobhunt.pipeline import is_excluded, location_ok
    cfg = load_config()
    assert is_excluded("AI Engineer Intern", ["intern"]) and not is_excluded("Solutions Engineer, International", ["intern"])
    assert not is_excluded("Internal Tools AI Engineer", ["intern"])
    t = re.compile(cfg.empresas_titulos, re.I)
    assert t.search("Forward-Deployed Engineer") and t.search("LLM Engineer") and t.search("Applied AI Architect")
    assert not t.search("Order Fulfillment Specialist") and not t.search("Thai Engineer")
    for ok in ["Bern, Switzerland", "St. Gallen", "Dublin, Ireland", "Brussel", "Ginebra, Suiza", "Vienna, Austria"]:
        assert location_ok(ok, cfg), ok
    for bad in ["San Bernardino, CA", "Dublin, CA", "Vienna, VA", "Belfast, Northern Ireland", "Czechoslovakia", "Valencia, CA"]:
        assert not location_ok(bad, cfg), bad
    openai = cfg.empresa("OpenAI")
    assert openai.prioritaria and location_ok("San Francisco, CA", cfg, extra=openai.ubicaciones_extra)
    assert openai.max_envios == 5 and cfg.empresa("openai") is openai and cfg.empresa("Nadie") is None


def test_ats_solo_en_dominios_exactos():
    from jobhunt.ats import parse_ats_url
    assert parse_ats_url("https://jobs.ashbyhq.com/openai/abc")[0] == "ashby"
    assert parse_ats_url("https://job-boards.greenhouse.io/anthropic/jobs/123")[0] == "greenhouse"
    assert parse_ats_url("https://jobs.lever.co/palantir/abc")[0] == "lever"
    for falso in ["https://jobs.clever.co/acme/123", "https://evilashbyhq.com/acme/1", "https://boards.greenhouse.io.evil.com/a/jobs/1"]:
        assert parse_ats_url(falso) is None, falso


def test_avisos_de_estilo_de_ia():
    from jobhunt.ai import tics_de_ia
    assert tics_de_ia("I built the pipeline and cut reporting time by half.") == []
    a = tics_de_ia("I am passionate about AI — I leverage seamless synergies. Moreover, I am a great fit.")
    assert "«passionate»" in a and "«leverage»" in a and "1 raya(s) larga(s)" in a and len(a) >= 5


def test_mismo_puesto_en_otra_ciudad_es_otra_oferta(db):
    base = {"source": "ats", "url": "x", "title": "Forward Deployed Engineer", "company": "Anthropic", "posted_at": None}
    a, n1 = db.upsert_listing({**base, "source_id": "g:1", "location": "Paris, France"}, "t")
    b, n2 = db.upsert_listing({**base, "source_id": "g:2", "location": "London, UK"}, "t")
    c, n3 = db.upsert_listing({**base, "source_id": "g:3", "location": "London, UK"}, "t")   # republicada
    d, n4 = db.upsert_listing({**base, "source": "linkedin", "source_id": "99", "location": "París"}, "t")
    assert (n1, n2, n3, n4) == (True, True, False, False) and a != b and c == b and d == a


def test_cifras_del_perfil_valen_en_formato_ingles():
    from jobhunt.ai import verificar_hechos
    perfil = "1.828 versiones, 356,5 horas, 17.750 € al mes"
    assert verificar_hechos("1,828 versions, 356.5 hours and 17,750 euros", perfil) == []
    assert verificar_hechos("2,500 versions", perfil) == ["cifra «2,500»"]


def test_teamtailor_y_personio_por_url():
    from jobhunt.ats import parse_ats_url
    from jobhunt.formularios import url_formulario

    u = "https://careers.acme.com/jobs/8871559-ai-lead"
    assert parse_ats_url(u) == ("teamtailor", "careers.acme.com", "8871559")
    assert url_formulario({"ats": "teamtailor", "apply_url": u + "?x=1"}) == u + "/applications/new"
    assert parse_ats_url("https://acme.jobs.personio.com/job/29?x=1") == ("personio", "acme", "29")
    assert parse_ats_url("https://www.amazon.jobs/jobs/10600928/architect") is None


def test_espana_no_se_envia_sin_permiso():
    from dataclasses import replace
    from jobhunt.config import Config
    from jobhunt.envio import falta_permiso
    cfg = Config()
    for lugar in ("Madrid, Spain", "España", "Barcelona", "Málaga", "San Sebastián/Donostia y alrededores"):
        assert falta_permiso(cfg, {"id": 5, "location": lugar})
    for lugar in ("Zurich, Suiza", "Dublin, Ireland", "Valencia, CA", None):
        assert not falta_permiso(cfg, {"id": 5, "location": lugar})
    assert falta_permiso(cfg, {"id": 5, "location": "Pozuelo de Alarcón", "url": "https://es.linkedin.com/jobs/view/x-1"})
    cfg.envio = replace(cfg.envio, espana_aprobadas=(5,))
    assert not falta_permiso(cfg, {"id": 5, "location": "Madrid"})
