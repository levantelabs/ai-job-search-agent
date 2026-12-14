"""Ciudad, país y coordenadas de cada oferta, para el análisis de rechazos.

Los portales escriben el mismo sitio de mil formas («Zurich HQ», «Zürich, CH», «Zurich, Zurich, Suiza»). Aquí se busca
en el texto cualquier ciudad conocida. Si sale una que no está, no está, se añade a LUGARES.
"""
import re
import unicodedata

# ciudad: (país, latitud, longitud, otras formas de escribirla)
LUGARES: dict[str, tuple[str, float, float, str]] = {
    "Zúrich": ("Suiza", 47.377, 8.541, "zurich|zuerich|schlieren"),
    "Ginebra": ("Suiza", 46.204, 6.143, "geneva|geneve|ginebra|genf"),
    "Lausana": ("Suiza", 46.520, 6.633, "lausanne|lausana"),
    "Basilea": ("Suiza", 47.560, 7.589, "basel|basilea|bale"),
    "Berna": ("Suiza", 46.948, 7.447, "bern|berna|berne"),
    "Zug": ("Suiza", 47.166, 8.515, "zug|rotkreuz|baar"),
    "Lucerna": ("Suiza", 47.050, 8.309, "luzern|lucerne|lucerna"),
    "San Galo": ("Suiza", 47.424, 9.377, "st\\.? gallen|san galo"),
    "Winterthur": ("Suiza", 47.499, 8.729, "winterthur"),
    "Aarau": ("Suiza", 47.391, 8.044, "aarau"),
    "Chiasso": ("Suiza", 45.832, 9.031, "chiasso"),
    "Lugano": ("Suiza", 46.004, 8.951, "lugano"),
    "Neuchâtel": ("Suiza", 46.990, 6.929, "neuchatel"),
    "Madrid": ("España", 40.417, -3.704, "madrid"),
    "Barcelona": ("España", 41.387, 2.170, "barcelona"),
    "Valencia": ("España", 39.470, -0.376, "valencia"),
    "Málaga": ("España", 36.721, -4.421, "malaga"),
    "Londres": ("Reino Unido", 51.507, -0.128, "london|londres"),
    "Gante": ("Bélgica", 51.054, 3.725, "ghent|gante|gent"),
    "Mullingar": ("Irlanda", 53.526, -7.338, "mullingar"),
    "Nimega": ("Países Bajos", 51.842, 5.853, "nijmegen|nimega"),
    "Viby (Aarhus)": ("Dinamarca", 56.130, 10.164, "viby"),
    "Praga": ("República Checa", 50.076, 14.437, "prague|praga|praha"),
    "Dublín": ("Irlanda", 53.350, -6.260, "dublin"),
    "Cork": ("Irlanda", 51.898, -8.476, "cork"),
    "Limerick": ("Irlanda", 52.664, -8.627, "limerick"),
    "París": ("Francia", 48.857, 2.352, "paris"),
    "Ámsterdam": ("Países Bajos", 52.368, 4.904, "amsterdam"),
    "Bruselas": ("Bélgica", 50.850, 4.352, "brussels|bruselas|bruxelles"),
    "Grimbergen": ("Bélgica", 50.934, 4.372, "grimbergen"),
    "Amberes": ("Bélgica", 51.219, 4.403, "antwerp|amberes|antwerpen"),
    "Waregem": ("Bélgica", 50.889, 3.427, "waregem"),
    "Hoofddorp": ("Países Bajos", 52.303, 4.690, "hoofddorp"),
    "Budapest": ("Hungría", 47.498, 19.040, "budapest"),
    "Utrecht": ("Países Bajos", 52.091, 5.122, "utrecht"),
    "Zaltbommel": ("Países Bajos", 51.811, 5.247, "zaltbommel"),
    "Róterdam": ("Países Bajos", 51.924, 4.478, "rotterdam|roterdam"),
    "Randstad": ("Países Bajos", 52.080, 4.750, "randstad"),
    "Lovaina": ("Bélgica", 50.880, 4.701, "leuven|lovaina|louvain"),
    "Den Bosch": ("Países Bajos", 51.690, 5.304, "den bosch|hertogenbosch|bolduque"),
    "Sabadell": ("España", 41.546, 2.109, "sabadell"),
    "Luxemburgo": ("Luxemburgo", 49.612, 6.130, "luxembourg|luxemburgo"),
    "Múnich": ("Alemania", 48.137, 11.575, "munich|muenchen|munchen"),
    "Berlín": ("Alemania", 52.520, 13.405, "berlin"),
    "Viena": ("Austria", 48.208, 16.373, "vienna|viena|wien"),
    "Milán": ("Italia", 45.464, 9.190, "milan|milano"),
    "Roma": ("Italia", 41.903, 12.496, "rome|roma"),
    "Lisboa": ("Portugal", 38.722, -9.139, "lisbon|lisboa"),
    "Oslo": ("Noruega", 59.914, 10.752, "oslo"),
    "Estocolmo": ("Suecia", 59.329, 18.069, "stockholm|estocolmo"),
    "Gotemburgo": ("Suecia", 57.709, 11.975, "gothenburg|gotemburgo|göteborg"),
    "Malmö": ("Suecia", 55.605, 13.004, "malmo|malmö"),
    "Copenhague": ("Dinamarca", 55.676, 12.568, "copenhagen|copenhague|kobenhavn"),
    "Humlebæk": ("Dinamarca", 55.962, 12.533, "humlebaek|humleb.k"),
    "Helsinki": ("Finlandia", 60.170, 24.938, "helsinki"),
    "Varsovia": ("Polonia", 52.230, 21.012, "warsaw|varsovia|warszawa"),
    "Abu Dabi": ("Emiratos Árabes Unidos", 24.453, 54.377, "abu dhabi|abu dabi"),
    "Dubái": ("Emiratos Árabes Unidos", 25.205, 55.271, "dubai"),
    "Singapur": ("Singapur", 1.352, 103.820, "singapore|singapur"),
    "Tokio": ("Japón", 35.677, 139.650, "tokyo|tokio"),
    "Seúl": ("Corea del Sur", 37.567, 126.978, "seoul|seul"),
    "Sídney": ("Australia", -33.869, 151.209, "sydney|sidney"),
    "Bangalore": ("India", 12.972, 77.595, "bangalore|bengaluru"),
}
# Solo si el texto no nombra ninguna ciudad: la oferta da el cantón y nada más.
ZONAS = {"Cantón de Vaud": ("Suiza", 46.640, 6.480, "vaud"), "Holanda Septentrional": ("Países Bajos", 52.520, 4.788, "holanda septentrional|noord-holland")}
PAISES = {
    "Suiza": "switzerland|suiza|schweiz|suisse", "España": "spain|espana", "Irlanda": "ireland|irlanda",
    "Reino Unido": "united kingdom|uk|reino unido|england", "Francia": "france|francia", "Suecia": "sweden|suecia",
    "Países Bajos": "netherlands|paises bajos", "Noruega": "norway|noruega", "Dinamarca": "denmark|dinamarca",
    "Alemania": "germany|alemania", "Italia": "italy|italia", "Portugal": "portugal", "Bélgica": "belgium|belgica",
    "Austria": "austria", "Finlandia": "finland|finlandia", "Polonia": "poland|polonia", "República Checa": "czech|republica checa",
}
# La ficha solo dice el país y la descripción sí dice la ciudad.
POR_OFERTA: dict[int, str] = {}


def _llano(texto: str) -> str:
    texto = texto.replace("æ", "ae").replace("ø", "o")
    return unicodedata.normalize("NFD", texto).encode("ascii", "ignore").decode().lower()


def _buscar(tabla: dict, texto: str) -> list[str]:
    hallados = []
    for nombre, datos in tabla.items():
        patron = datos if isinstance(datos, str) else datos[3]
        if m := re.search(rf"\b(?:{patron})\b", texto):
            hallados.append((m.start(), nombre))
    return [n for _, n in sorted(hallados)]


def situar(oferta_id: int, ubicacion: str) -> dict:
    """La primera ciudad que nombra la oferta es la suya; las demás van en `otras`."""
    texto = _llano(POR_OFERTA.get(oferta_id) or ubicacion or "")
    tabla = LUGARES
    ciudades = _buscar(LUGARES, texto)
    if not ciudades:
        tabla, ciudades = ZONAS, _buscar(ZONAS, texto)
    if not ciudades:
        pais = (_buscar(PAISES, texto) or [""])[0]
        return {"ciudad": "", "pais": pais, "otras": "", "lat": None, "lon": None}
    pais, lat, lon, _ = tabla[ciudades[0]]
    return {"ciudad": ciudades[0], "pais": pais, "otras": ", ".join(ciudades[1:]), "lat": lat, "lon": lon}
