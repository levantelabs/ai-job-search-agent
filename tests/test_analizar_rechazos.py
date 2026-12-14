import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "herramientas"))
from analizar_rechazos import anos, dias, patrones, tipo  # noqa: E402


def test_anos_coge_el_requisito_mas_alto_y_no_la_edad_de_la_empresa():
    assert anos("3+ years of experience in Python and 8 years of software experience") == "7 años o más"
    assert anos("1-4 years of experience within AI") == "hasta 3 años"
    assert anos("Mindestens 5 Jahre Berufserfahrung") == "4 a 6 años"
    assert anos("• 5+ years in analytics engineering") == "4 a 6 años"
    assert anos("We have grown for 12 years. Join us!") == "no lo dice"


def test_tipo_y_dias():
    assert tipo("Senior Forward Deployed Engineer") == "Forward Deployed / despliegue"
    assert tipo("AI Engineer") == "Ingeniería de IA"
    assert dias("2026-12-11", "2026-12-12T13:27:17") == 1
    assert dias(None, "2026-12-12") is None


def _filas(n, rechazadas, **campos):
    return [{"puesto": "x", "años": "x", "país": "x", **campos, "rechazada": i < rechazadas} for i in range(n)]


def test_patrones_solo_con_base_suficiente():
    assert patrones(_filas(20, 14, puesto="FDE")) == []
    filas = _filas(20, 12, años="7 años o más") + _filas(80, 8, años="hasta 3 años")
    assert [p.split(":")[0] for p in patrones(filas)] == ["años «7 años o más»"]
