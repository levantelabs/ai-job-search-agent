from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
PERFIL_DIR = ROOT / "perfil"
PERFIL_FILE = PERFIL_DIR / "perfil.md"
PERFIL_EXAMPLE = PERFIL_DIR / "perfil.example.md"

load_dotenv(ROOT / ".env")


@dataclass
class Busqueda:
    keywords: str
    ubicacion: str = "Spain"
    remoto: bool = False

    @property
    def etiqueta(self) -> str:
        return f"{self.keywords} · {self.ubicacion}" + (" · remoto" if self.remoto else "")


@dataclass
class Empresa:
    nombre: str
    ats: str
    slug: str
    prioritaria: bool = False            # te interesa especialmente: se marca con ★ en el dashboard
    ubicaciones_extra: str = ""          # regex de ubicaciones que valen solo para esta empresa
    titulos_extra: str = ""              # regex de títulos que valen solo para esta empresa
    max_envios: int | None = None        # tope de candidaturas propio de esta empresa…
    dias_envios: int | None = None       # …en estos días (si no, los generales de «envio»)


@dataclass
class EnvioCfg:
    nota_minima: int = 75                 # solo se preparan ofertas con esta nota o más
    auto_aprobar_desde: int | None = None # si se pone (p. ej. 85), las listas con esa nota pasan solas a la cola
    max_diarias: int = 25                 # candidaturas enviadas al día, contando las tuyas a mano
    # Ubicaciones que van primero en la cola (junto con las empresas prioritarias). Por defecto, Suiza.
    prioridad_ubicaciones: str = (r"switzerland|schweiz|suisse|suiza|svizzera|z[uüú]rich|gen[eè]v|ginebra|genf|basel|basilea"
                                  r"|lausan|\bbern|\bzug\b|lugano|winterthur|st\.? ?gallen")
    confirmar_espana: bool = True
    espana_aprobadas: tuple[int, ...] = ()  # ofertas de España a las que el usuario ha dicho que sí
    max_por_empresa: int = 2              # por empresa en los últimos «dias_por_empresa» días
    dias_por_empresa: int = 90
    pausa_min_seg: float = 40.0           # pausa entre envíos
    pausa_max_seg: float = 110.0
    navegador_visible: bool = True        # para ver lo que hace y resolver CAPTCHAs
    espera_captcha_seg: int = 180         # cuánto espera a que resuelvas un CAPTCHA
    espera_manual_seg: int = 900          # con --manual: cuánto espera a que revises y pulses «Enviar»
    cv_adaptado: bool = True              # False: usa perfil/cv.pdf en todas
    ats: tuple[str, ...] = ("ashby", "greenhouse", "lever")
    carpeta: Path = DATA_DIR / "envios"


@dataclass
class Config:
    busquedas: list[Busqueda] = field(default_factory=list)
    empresas: list[Empresa] = field(default_factory=list)
    empresas_titulos: str = "forward deployed|applied ai"
    empresas_ubicaciones: str = "spain|madrid|barcelona"
    empresas_remoto: str = "remote|remoto"
    empresas_remoto_regiones: str = "europe|emea|global|worldwide|anywhere"
    empresas_terminos: list[str] = field(default_factory=lambda: ["forward deployed"])
    dias: int = 7
    max_por_busqueda: int = 50
    experiencia: list[int] = field(default_factory=list)
    excluir_ubicacion: list[str] = field(default_factory=list)
    excluir_titulo: list[str] = field(default_factory=list)
    modelo: str = "claude-opus-5-5"
    esfuerzo_puntuacion: str = "low"
    esfuerzo_documentos: str = "high"
    destacar_desde: int = 70
    dias_hasta_recordatorio: int = 7
    pausa_min_seg: float = 2.0
    pausa_max_seg: float = 4.5
    db_path: Path = DATA_DIR / "jobhunt.db"
    envio: "EnvioCfg" = field(default_factory=lambda: EnvioCfg())

    def empresa(self, nombre: str) -> "Empresa | None":
        n = (nombre or "").strip().lower()
        return next((e for e in self.empresas if e.nombre.lower() == n or e.slug.lower() == n), None)

    @property
    def prioritarias(self) -> set[str]:
        return {e.nombre.lower() for e in self.empresas if e.prioritaria}

    @property
    def ia_disponible(self) -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def load_config(path: Path | None = None) -> Config:
    path = path or ROOT / "config.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    filtros = raw.get("filtros", {}) or {}
    ia = raw.get("ia", {}) or {}
    seg = raw.get("seguimiento", {}) or {}
    li = raw.get("linkedin", {}) or {}
    emp = raw.get("empresas", {}) or {}
    defaults = Config()
    env = raw.get("envio", {}) or {}
    de = EnvioCfg()
    envio = EnvioCfg(
        nota_minima=int(env.get("nota_minima", de.nota_minima)),
        auto_aprobar_desde=env.get("auto_aprobar_desde", de.auto_aprobar_desde),
        max_diarias=int(env.get("max_diarias", de.max_diarias)),
        confirmar_espana=bool(env.get("confirmar_espana", de.confirmar_espana)),
        espana_aprobadas=tuple(int(i) for i in env.get("espana_aprobadas") or ()),
        max_por_empresa=int(env.get("max_por_empresa", de.max_por_empresa)),
        dias_por_empresa=int(env.get("dias_por_empresa", de.dias_por_empresa)),
        pausa_min_seg=float(env.get("pausa_min_seg", de.pausa_min_seg)),
        pausa_max_seg=float(env.get("pausa_max_seg", de.pausa_max_seg)),
        navegador_visible=bool(env.get("navegador_visible", de.navegador_visible)),
        espera_captcha_seg=int(env.get("espera_captcha_seg", de.espera_captcha_seg)),
        espera_manual_seg=int(env.get("espera_manual_seg", de.espera_manual_seg)),
        cv_adaptado=bool(env.get("cv_adaptado", de.cv_adaptado)),
        ats=tuple(env.get("ats") or de.ats),
        prioridad_ubicaciones=env.get("prioridad_ubicaciones") or de.prioridad_ubicaciones,
    )
    return Config(
        envio=envio,
        busquedas=[Busqueda(**b) for b in raw.get("busquedas", [])],
        empresas=[Empresa(**e) for e in emp.get("lista", [])],
        empresas_titulos=emp.get("titulos", defaults.empresas_titulos),
        empresas_ubicaciones=emp.get("ubicaciones", defaults.empresas_ubicaciones),
        empresas_remoto=emp.get("remoto", defaults.empresas_remoto),
        empresas_remoto_regiones=emp.get("remoto_regiones", defaults.empresas_remoto_regiones),
        empresas_terminos=list(emp.get("terminos") or defaults.empresas_terminos),
        dias=int(filtros.get("dias", 7)),
        max_por_busqueda=int(filtros.get("max_por_busqueda", 50)),
        experiencia=list(filtros.get("experiencia") or []),
        excluir_titulo=[w.lower() for w in filtros.get("excluir_titulo") or []],
        excluir_ubicacion=[w.lower() for w in filtros.get("excluir_ubicacion") or []],
        modelo=ia.get("modelo", "claude-opus-5-5"),
        esfuerzo_puntuacion=ia.get("esfuerzo_puntuacion", "low"),
        esfuerzo_documentos=ia.get("esfuerzo_documentos", "high"),
        destacar_desde=int(ia.get("destacar_desde", 70)),
        dias_hasta_recordatorio=int(seg.get("dias_hasta_recordatorio", 7)),
        pausa_min_seg=float(li.get("pausa_min_seg", 2.0)),
        pausa_max_seg=float(li.get("pausa_max_seg", 4.5)),
    )


def load_perfil() -> str:
    """Texto del perfil que Claude usa para puntuar y adaptar documentos."""
    if PERFIL_FILE.exists():
        return PERFIL_FILE.read_text(encoding="utf-8")
    return PERFIL_EXAMPLE.read_text(encoding="utf-8")
