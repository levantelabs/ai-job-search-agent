"""Puntuación de ofertas y documentos adaptados con Claude."""
from __future__ import annotations

import logging
import re
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_DESC_CHARS = 30_000  # una oferta normal ocupa 3-8k; esto solo corta páginas anómalas

SYSTEM_SCORE = """Eres un headhunter técnico especializado en puestos de IA aplicada y Forward Deployed \
Engineering. Evalúas si una oferta encaja con un candidato concreto y eres franco: una nota alta solo \
cuando el candidato tiene opciones reales de pasar el filtro, no cuando el puesto simplemente le gustaría.

Primero desglosa la oferta en requisitos (5-12, los que de verdad filtran) y clasifica cada uno:
- «eliminatorio»: sin él no pasa el primer filtro. Permiso de trabajo o residencia en el país, presencialidad \
en una ciudad donde el candidato no está ni quiere estar, idioma obligatorio que no habla, titulación o años \
mínimos explícitos («must have», «required», «minimum»).
- «importante»: lo que la oferta pone como responsabilidad principal o requisito sin carácter eliminatorio.
- «deseable»: «nice to have», «bonus», «preferred».
Para cada uno indica si el candidato lo cumple (sí / parcial / no / desconocido) citando la evidencia del \
perfil. Si el perfil no dice nada, es «desconocido», no «no». No supongas permisos de trabajo fuera de lo que \
diga el perfil.

Después pon la nota (0-100):
- Encaje de rol: ¿el día a día del puesto se parece a lo que el candidato hace o quiere hacer?
- Cobertura de requisitos importantes y seniority (ni muy por encima ni muy por debajo).
- Preferencias del candidato (modalidad, ubicación, tipo de empresa, salario si se conoce).
90+ encaje excelente · 75-89 muy bueno · 60-74 posible con buen enfoque · 40-59 forzado · <40 no aplicar.
Un requisito eliminatorio incumplido deja la nota por debajo de 50 sea cual sea el resto.
Responde en español."""

SYSTEM_DOCS = """Eres un experto en candidaturas para puestos de IA aplicada y Forward Deployed Engineering. \
Adaptas el CV y escribes cartas para una oferta concreta.

Reglas que no se negocian:
- Usa SOLO hechos que aparezcan en el perfil del candidato. Nunca inventes empresas, cifras, tecnologías, \
títulos ni logros. Si algo que pide la oferta no está en el perfil, no lo afirmes: como mucho, enlaza con \
experiencia cercana real.
- Escribe en el idioma de la oferta (si la oferta está en inglés, todo en inglés).
- Cada CV y cada carta se escriben para esa oferta en concreto: nada de plantillas reutilizadas. La carta
arranca por algo de la oferta o de la empresa que conecte con un hecho del perfil.
- Estilo directo, concreto y con verbos de acción; nada de relleno ("apasionado", "sinergias"). Debe sonar a
una persona: sin vocabulario típico de IA, sin rayas largas, sin tríos ni cierres de cortesía huecos.
- Prioriza lo que la oferta valora y reordena el perfil en esa dirección."""


class Requisito(BaseModel):
    requisito: str
    tipo: Literal["eliminatorio", "importante", "deseable"]
    cumple: Literal["sí", "parcial", "no", "desconocido"]
    evidencia: str = Field(description="Qué parte del perfil lo demuestra o por qué no; breve")


class Evaluacion(BaseModel):
    requisitos: list[Requisito] = Field(description="Requisitos de la oferta, de más a menos importante")
    nota: int = Field(ge=0, le=100, description="Nota de encaje 0-100")
    veredicto: Literal["aplicar ya", "aplicar", "dudosa", "no aplicar"]
    resumen: str = Field(description="Una o dos frases: por qué esta nota")
    puntos_fuertes: list[str] = Field(description="Lo que el candidato cumple y la oferta valora")
    carencias: list[str] = Field(description="Requisitos que no cumple o cumple a medias")
    seniority: str = Field(description="Nivel que pide la oferta, p. ej. 'senior (5+ años)'")
    modalidad: str = Field(description="remoto / híbrido / presencial y ciudad, según la oferta")
    salario: str = Field(description="Rango salarial si aparece; si no, cadena vacía")
    idioma_oferta: Literal["es", "en", "otro"]


class Respuesta(BaseModel):
    pregunta: str
    respuesta: str


class Documentos(BaseModel):
    cv_markdown: str = Field(description="CV completo adaptado a la oferta, en Markdown, listo para exportar")
    carta: str = Field(description="Carta de presentación de 200-300 palabras, sin cabecera de direcciones")
    respuestas: list[Respuesta] = Field(
        description="Borradores para las preguntas del formulario de la empresa (vacía si no hay preguntas)"
    )
    consejos: list[str] = Field(description="2-4 consejos concretos para esta candidatura")


SYSTEM_FORM = """Rellenas formularios de candidatura en nombre de un candidato. Recibes su perfil, la oferta, \
su carta para esta oferta, las respuestas que él ya dio a preguntas parecidas y la lista de campos del formulario. \
Devuelves una respuesta para cada campo.

Reglas que no se negocian:
- Solo hechos del perfil o de las respuestas ya dadas. Nunca inventes datos personales, fechas, cifras, \
permisos, salarios, titulaciones ni experiencias.
- Si un campo pide un dato o una declaración del candidato que no está en el perfil ni en las respuestas ya \
dadas (permiso de trabajo, patrocinio, salario, fecha de incorporación, si ya trabajó o se entrevistó en la \
empresa, si ha leído o acepta una política, consentimientos), usa accion «falta_dato» y explica en \
«comentario» qué hay que preguntarle. No lo supongas aunque parezca obvio.
- Preguntas abiertas sobre motivación o experiencia («Why X?», «Tell us about…»): redáctalas tú (origen \
«redactada») con hechos del perfil, en el idioma del formulario, 60-150 palabras salvo que pidan otra cosa, \
sin relleno.
- Datos demográficos voluntarios (género, etnia, discapacidad, veterano, orientación): si hay una opción del \
tipo «prefiero no responder», elígela; si no, «omitir».
- Campos opcionales sin dato: «omitir». No rellenes por rellenar.
- Archivos: valor «cv» para el CV/currículum, «carta» para la carta de presentación; otros archivos, \
«falta_dato» si son obligatorios y «omitir» si no.
- Campo de texto para la carta de presentación: pega la carta tal cual (origen «documento»).
- Opciones (tipo opcion, combo): el valor debe ser exactamente una de las opciones dadas. En «multiple», \
separa las elegidas con « | ». Casillas: «sí» o «no».
- Combo de búsqueda (ubicación): escribe solo el texto a buscar, p. ej. «Madrid».
- Usa exactamente la «clave» de cada campo."""


class RespuestaCampo(BaseModel):
    clave: str
    accion: Literal["rellenar", "omitir", "falta_dato"]
    valor: str = Field(description="Texto, opción exacta, «cv»/«carta», o «sí»/«no»; vacío si no se rellena")
    origen: Literal["perfil", "respuesta_guardada", "redactada", "documento", "ninguno"]
    comentario: str = Field(description="Si falta un dato: la pregunta concreta para el candidato; si no, vacío")


class PlanFormulario(BaseModel):
    respuestas: list[RespuestaCampo]


class AI:
    def __init__(self, model: str, effort_score: str = "low", effort_docs: str = "high",
                 client: anthropic.Anthropic | None = None):
        self.model = model
        self.effort_score = effort_score
        self.effort_docs = effort_docs
        self.client = client or anthropic.Anthropic()

    def _parse(self, *, system: str, user: str, schema: type[BaseModel], effort: str, max_tokens: int):
        # El sistema y el perfil van al principio y se cachean: son iguales en todas las ofertas.
        with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=max_tokens,
            betas=[FALLBACK_BETA],
            fallbacks="default",  # si el modelo rechaza por política, la API reintenta con otro modelo
            cache_control={"type": "ephemeral"},
            output_config={"effort": effort},
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
        ) as stream:
            response = stream.get_final_message()
        if response.stop_reason == "refusal":
            raise RuntimeError("Claude rechazó la petición")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("Respuesta cortada por max_tokens")
        if response.parsed_output is None:
            raise RuntimeError("Respuesta sin JSON válido")
        return response.parsed_output

    def score(self, perfil: str, job: dict) -> Evaluacion:
        user = (
            f"<perfil_candidato>\n{perfil}\n</perfil_candidato>\n\n"
            f"<oferta>\nTítulo: {job['title']}\nEmpresa: {job.get('company') or '?'}\n"
            f"Ubicación: {job.get('location') or '?'}\n"
            f"Datos LinkedIn: {job.get('criteria') or {}}\n\n"
            f"{(job.get('description') or '')[:MAX_DESC_CHARS]}\n</oferta>\n\n"
            "Evalúa el encaje del candidato con esta oferta."
        )
        return self._parse(system=SYSTEM_SCORE, user=user, schema=Evaluacion, effort=self.effort_score,
                           max_tokens=16000)

    def documents(self, perfil: str, job: dict) -> Documentos:
        questions = job.get("ats_questions") or []
        q_text = "\n".join(
            f"- {q['label']}" + (" (obligatoria)" if q.get("required") else "")
            + (f" — opciones: {', '.join(q['options'])}" if q.get("options") else "")
            for q in questions
        ) or "(el formulario no expone preguntas; deja la lista vacía)"
        user = (
            f"<perfil_candidato>\n{perfil}\n</perfil_candidato>\n\n"
            f"<oferta>\nTítulo: {job['title']}\nEmpresa: {job.get('company') or '?'}\n"
            f"Ubicación: {job.get('location') or '?'}\n\n"
            f"{(job.get('description') or '')[:MAX_DESC_CHARS]}\n</oferta>\n\n"
            f"<evaluacion_previa>\n{job.get('score_json') or {}}\n</evaluacion_previa>\n\n"
            f"<preguntas_formulario>\n{q_text}\n</preguntas_formulario>\n\n"
            "Prepara el CV adaptado, la carta, los borradores de respuesta y los consejos."
        )
        return self._parse(system=SYSTEM_DOCS, user=user, schema=Documentos, effort=self.effort_docs,
                           max_tokens=64000)

    def form_plan(self, perfil: str, job: dict, campos: list[dict], carta: str,
                  guardadas: dict[str, str]) -> PlanFormulario:
        import json
        g = "\n".join(f"- {p}: {r}" for p, r in guardadas.items()) or "(ninguna todavía)"
        user = (
            f"<perfil_candidato>\n{perfil}\n</perfil_candidato>\n\n"
            f"<respuestas_ya_dadas_por_el_candidato>\n{g}\n</respuestas_ya_dadas_por_el_candidato>\n\n"
            f"<oferta>\nTítulo: {job['title']}\nEmpresa: {job.get('company') or '?'}\n"
            f"Ubicación: {job.get('location') or '?'}\n\n{(job.get('description') or '')[:12_000]}\n</oferta>\n\n"
            f"<carta>\n{carta or '(no hay carta)'}\n</carta>\n\n"
            f"<campos_formulario>\n{json.dumps(campos, ensure_ascii=False, indent=1)}\n</campos_formulario>\n\n"
            "Devuelve una respuesta para cada campo."
        )
        return self._parse(system=SYSTEM_FORM, user=user, schema=PlanFormulario, effort=self.effort_docs,
                           max_tokens=32000)


# ------------------------------------------------------------------ reglas en código, no en el prompt
NOTA_MAX_CON_ELIMINATORIO = 45


def aplicar_filtros(ev: Evaluacion) -> dict:
    """Convierte la evaluación en el dict que se guarda, aplicando los filtros duros de forma determinista:
    un requisito eliminatorio incumplido limita la nota aunque el modelo haya sido generoso."""
    data = ev.model_dump()
    duros = [r.requisito for r in ev.requisitos if r.tipo == "eliminatorio" and r.cumple == "no"]
    dudosos = [r.requisito for r in ev.requisitos if r.tipo == "eliminatorio" and r.cumple == "desconocido"]
    data["requisitos_duros_no_cumplidos"] = duros
    data["eliminatorios_por_confirmar"] = dudosos
    data["nota_modelo"] = ev.nota
    if duros and ev.nota > NOTA_MAX_CON_ELIMINATORIO:
        data["nota"] = NOTA_MAX_CON_ELIMINATORIO
        if ev.veredicto in ("aplicar ya", "aplicar"):
            data["veredicto"] = "no aplicar"
    return data


_NUM = re.compile(r"\d+(?:[.,]\d+)?\s?(?:%|\+|k|K|M)?")
_TERM = re.compile(r"\b(?:[A-Z][a-zA-Z0-9]*[A-Z0-9][a-zA-Z0-9]*|[A-Z]{2,}[a-z]*|[A-Za-z]+-\d[\w.]*)\b")
# Siglas y palabras que pueden aparecer sin estar en el perfil sin que sea un dato inventado.
_PERMITIDAS = {"CV", "AI", "IA", "LLM", "LLMS", "API", "APIS", "UE", "EU", "UK", "US", "USA", "EMEA", "B2B", "B2C",
               "SAAS", "CEO", "CTO", "FDE", "KPI", "KPIS", "ROI", "PDF", "HR", "RRHH", "STAR", "I", "OK"}


_TICS = re.compile(
    r"\b(delve|leverag\w+|harness\w*|spearhead\w*|seamless\w*|cutting[- ]edge|tapestry|testament|pivotal|synerg\w+"
    r"|holistic|results[- ]driven|proven track record|passionate|thrilled|excited to|great fit|not only|moreover"
    r"|furthermore|additionally|in conclusion|i am writing to|time and consideration|look forward to the opportunity"
    r"|apasionad\w+|sinergias?|de vanguardia|orientad\w+ a resultados|amplia experiencia|no solo|asimismo"
    r"|en definitiva|a su entera disposici[oó]n)\b", re.I)


def tics_de_ia(texto: str) -> list[str]:
    """Marcas típicas de texto generado que conviene reescribir (ver .claude/commands/humanizer.md)."""
    avisos = [f"«{m}»" for m in dict.fromkeys(x.group(0).lower() for x in _TICS.finditer(texto or ""))]
    if (texto or "").count("—"):
        avisos.append(f"{texto.count('—')} raya(s) larga(s)")
    return avisos


def verificar_hechos(texto: str, perfil: str, contexto_permitido: str = "") -> list[str]:
    """Cifras y nombres propios técnicos del texto generado que no aparecen en el perfil (ni en el contexto
    permitido, p. ej. la oferta para una carta). No prueba que sean falsos: son lo que conviene revisar."""
    fuente = f"{perfil}\n{contexto_permitido}"
    fuente_norm = re.sub(r"\s+", "", fuente).lower()
    # «1.828» y «356,5» del perfil valen también escritos a la inglesa («1,828», «356.5»).
    fuente_cifras = re.sub(r"(?<=\d)[.,](?=\d)", "", fuente_norm)
    avisos: list[str] = []
    for m in _NUM.finditer(texto):
        n = m.group(0).strip()
        digits = re.sub(r"[^\d]", "", n)
        if len(digits) >= 1 and re.sub(r"\s+", "", n).lower() not in fuente_norm and digits not in fuente_cifras:
            avisos.append(f"cifra «{n}»")
    for m in _TERM.finditer(texto):
        t = m.group(0)
        if t.upper() in _PERMITIDAS or re.search(rf"(?<!\w){re.escape(t)}(?!\w)", fuente, re.IGNORECASE):
            continue
        avisos.append(f"término «{t}»")
    return list(dict.fromkeys(avisos))
