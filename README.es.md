[English](README.md) · **Español**

# Búsqueda de trabajo automatizada (FDE · IA)

Parte de tu CV: lo subes, dices de qué quieres trabajar, dónde y con qué condiciones, y la herramienta
te propone puestos concretos y configura las búsquedas. Después busca ofertas en LinkedIn, las sigue hasta
la web de empleo de la empresa, las puntúa con Claude contra tu perfil, te prepara CV, carta y respuestas
para el formulario, y lleva el seguimiento de tus candidaturas en un dashboard local.

```
Tu CV ──► tus preferencias ──► puestos propuestos ──► búsquedas configuradas en config.yaml
                                                        │
                                                        ▼
LinkedIn (vista pública) ──► detalle de la oferta ──► web de la empresa (Ashby, Greenhouse, Lever,
                                                      Workable, SmartRecruiters, Personio, Workday)
Empresas vigiladas (config.yaml) ──► su portal de empleo directamente ─┘
                                     │
                                     ▼
              ¿Sigue abierta? ──► Claude puntúa el encaje con perfil/perfil.md
                                  (+ reglas fijas: eliminatorios no cumplidos ⇒ nota ≤ 45)
                                     │
                                     ▼
          Dashboard: recomendadas → «Me interesa» → CV + carta + respuestas → Aplicada → …
```

## Puesta en marcha

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env        # y pon tu ANTHROPIC_API_KEY
```

## Empieza aquí: tu CV, tus preferencias, tus puestos

1. **Sube tu CV.** Cópialo a `perfil/cv.pdf` (también valen `cv.docx`, `cv.md` y `cv.txt`). La carpeta `perfil/`
   está ignorada por git: nada de lo que hay en ella se sube al repo.
2. **Cuéntale qué quieres.** En Claude Code, abre esta carpeta y ejecuta `/empezar`. Lee tu CV y te pregunta, en un
   solo mensaje, de qué quieres trabajar, dónde, modalidad (presencial, híbrido, remoto), salario mínimo, idiomas
   y qué no quieres, proponiendo como respuesta por defecto lo que tu CV ya deja claro. Guarda tus respuestas en
   `perfil/preferencias.yaml` y escribe `perfil/perfil.md` solo con hechos de tu CV y de tus respuestas; lo que
   falte queda marcado como «por completar» y te lo lista.
3. **Revisa los puestos propuestos y busca.** `/empezar` propone entre 5 y 10 títulos de puesto concretos que
   encajan con tu CV y tus preferencias. Tú eliges o corriges, te enseña el cambio en `config.yaml` antes de
   guardarlo y lanza la primera búsqueda. Después, `/puntuar` pone nota a los resultados.

`/empezar` necesita Claude Code: no hay equivalente con la clave de API ni en el dashboard.

¿Prefieres hacerlo a mano o no usas Claude Code?

1. Copia `perfil/perfil.example.md` a `perfil/perfil.md` y complétalo (sobre todo **Experiencia con IA** y
   **Liderazgo y equipos**). Claude solo usa hechos que estén ahí, para puntuar y para escribir tus documentos.
2. Copia `perfil/preferencias.example.yaml` a `perfil/preferencias.yaml` y complétalo.
3. Edita las búsquedas, las empresas vigiladas y los filtros en `config.yaml` (viene con un ejemplo de puestos de
   IA en Europa: cámbialo por tus puestos y lugares).
4. Abre el dashboard:

```powershell
.venv\Scripts\python -m jobhunt web
```

Se abre en http://127.0.0.1:8642. Pulsa **Buscar ahora**.

## Comandos

| Comando | Qué hace |
|---|---|
| `python -m jobhunt web` | Dashboard local |
| `python -m jobhunt buscar` | Busca, sigue a la web de la empresa y puntúa (lo mismo que el botón) |
| `python -m jobhunt puntuar` | Puntúa lo que quede pendiente |
| `python -m jobhunt repuntuar` | Vuelve a puntuar todo (útil tras mejorar tu perfil) |
| `python -m jobhunt preparar` | Prepara los formularios de las ofertas con mejor nota |
| `python -m jobhunt enviar` | Envía las candidaturas aprobadas (`--prueba` para no enviar) |
| `python -m jobhunt candidaturas` | Lista las candidaturas en marcha (`--json` para un agente) |
| `python -m jobhunt registrar ID` | Apunta una novedad: `--estado`, `--correo`, `--entrevista`, `--pendiente`, `--contacto`, `--nota` |
| `python -m jobhunt agente …` | Modo sin clave: entrega material a Claude Code y guarda lo que devuelve |

## Envío automático de candidaturas

Para ofertas con formulario de **Ashby, Greenhouse, Lever, Teamtailor o Personio** (habituales en empresas de IA). LinkedIn Easy Apply
y Workday quedan fuera: exigen tu cuenta y automatizarla va contra sus condiciones.

```powershell
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m playwright install chromium
```

| Paso | Dónde | Qué pasa |
|---|---|---|
| 1. Preparar | `python -m jobhunt preparar` o «Envíos → Preparar las mejores» | Adapta CV y carta, los pasa a PDF, lee el formulario (sin rellenarlo) y Claude propone una respuesta por campo |
| 2. Te necesitan | «Envíos» | Lo que tu perfil no responde (visado, salario, fecha…). Lo contestas una vez y se reutiliza en todas |
| 3. Visto bueno | «Envíos» o la ficha de la oferta | Ves qué se va a contestar y apruebas (una, varias o todas) |
| 4. Enviar | `python -m jobhunt enviar` o «Enviar ahora» | Un navegador real rellena, guarda captura y envía. `--prueba` rellena sin enviar |

Reglas fijas en código: nada se envía sin aprobar; Claude no puede contestar lo que no esté en tu perfil o en
tus respuestas guardadas; una obligatoria sin respuesta bloquea el envío; tope diario y por empresa
(`envio:` en `config.yaml`); si sale un CAPTCHA no se salta: espera a que lo resuelvas tú en la ventana (con `navegador_visible: false` la oferta se aparta en «Con problemas»). Orden de preparación y envío: Suiza y empresas `prioritaria: true` primero y, dentro, las publicadas hace menos tiempo (y, a igual antigüedad, mejor nota). Si tras pulsar «Enviar» no aparece la confirmación, la oferta queda en «Sin confirmar» y decides tú si llegó: nunca se reenvía sola.
Cada envío deja `data/envios/<id>/antes.png` y `despues.png`, y la oferta pasa a «Aplicada».

Rellena antes «Datos para formularios» en `perfil/perfil.md`: cuanto más completo, menos te pregunta.

### Búsqueda diaria automática (Windows)

Desde la carpeta del repo, crea una tarea que busque cada mañana a las 8:30 (el registro queda en
`data\buscar.log`):

```powershell
schtasks /Create /SC DAILY /ST 08:30 /TN "Busqueda trabajo" /TR "\"$PWD\buscar.cmd\"" /F
```

## Sin clave de API (con Claude Code)

No hace falta `ANTHROPIC_API_KEY`. Sin ella, el trabajo de IA lo hace Claude Code con tu suscripción:

| En Claude Code | Qué hace |
|---|---|
| `/empezar` | Primer paso: lee tu CV en `perfil/`, pregunta tus preferencias, escribe tu perfil, propone puestos y configura `config.yaml` |
| `/puntuar` | Pone nota a las ofertas pendientes (`/puntuar 12 15` para repuntuar esas) |
| `/preparar` | CV, carta y respuestas del formulario de las mejores (`/preparar 12` para una concreta) |
| `/seguimiento` | Revisa el correo y actualiza las candidaturas |
| `/humanizer` | Quita de un texto las marcas de escritura de IA; `/preparar` lo aplica siempre a CV, carta y respuestas |
| `/rutina` | Todo seguido: buscar, puntuar, preparar y revisar el correo, con un resumen al final |

Usa las mismas reglas y pasa por los mismos controles en código que con la API (tope de nota por requisito
eliminatorio, control de datos que no salen de tu perfil, validación de cada campo del formulario).
La diferencia: solo corre cuando lo lanzas tú; los botones «Puntuar» y «Preparar» del dashboard necesitan
la clave. Buscar, aprobar, enviar y el tablero funcionan igual en los dos modos.

## Seguimiento de candidaturas

Cada candidatura guarda su estado, el último correo de la empresa, la persona de contacto, la fecha de la
entrevista y lo que te toca hacer. El tablero lo enseña arriba: **Próximas entrevistas** y **Te toca a ti**.

El correo no lo lee el programa: lo revisa Claude con el conector de Gmail. En Claude Code, escribe
`/seguimiento` y hará esto:

1. Busca respuestas de las empresas a las que has aplicado.
2. Clasifica cada una (acuse, rechazo, petición de datos, entrevista, oferta) y actualiza el tracker.
3. Escribe las respuestas y te enseña el texto en el chat. Con tu visto bueno, las envía Claude.
4. Para proponer fechas usa tu calendario si hay un conector conectado; si no, la «Disponibilidad para
   entrevistas» de tu perfil.

También puedes apuntar las cosas a mano en la ficha de la oferta o añadir una oferta de cualquier web
pegando su enlace en el tablero.

## El dashboard

- **Ofertas**: recomendadas (nota ≥ `destacar_desde`), todas, sin puntuar, interesantes y descartadas.
  Cada oferta muestra la nota, el veredicto, la modalidad, el salario si aparece y si la hemos
  encontrado en la web de la empresa.
- **Detalle de oferta**: por qué encaja y qué te falta, requisitos eliminatorios, enlace directo al
  formulario de la empresa, y el botón **Preparar CV, carta y respuestas**. El CV y la carta se
  pueden copiar, descargar en Markdown o abrir en una vista de impresión para guardarlos como PDF.
- **Candidaturas**: tablero Interesante → Aplicada → Entrevista → Oferta → Rechazada. Al marcar una
  oferta como aplicada se programa un recordatorio de seguimiento a los 7 días (configurable);
  los vencidos salen arriba en la portada.
- **Añadir por enlace**: pega una oferta de LinkedIn que hayas visto tú y entra en el mismo flujo.

## Empresas vigiladas

Muchas ofertas de FDE en laboratorios de IA salen antes (o solo) en su portal. En `config.yaml` →
`empresas.lista` pones nombre, ATS y slug (p. ej. `{nombre: OpenAI, ats: ashby, slug: openai}`), y en
cada búsqueda se leen sus ofertas directamente. Se quedan las que cumplen:

- **título**: encaja con `empresas.titulos` (regex);
- **ubicación**: encaja con `ubicaciones` (Suiza, Países Bajos, nórdicos, España…), **o** es remota (`remoto`) para una
  región que te incluye (`remoto_regiones`: Europe, EMEA, global…) o sin país. Un remoto ligado a
  otro país («Remote - France») se descarta porque suele exigir residir allí.

Workday y SmartRecruiters no dan el listado completo, así que ahí se buscan los `terminos`.
Para Workday el slug es `tenant.wdN/Sitio` (sale de la URL: `salesforce.wd12.myworkdayjobs.com/External_Career_Site`).

## Qué hace antes y después de puntuar

- **Ofertas cerradas**: en cada búsqueda se comprueba si las ofertas guardadas siguen abiertas
  (LinkedIn «No longer accepting applications», o que hayan desaparecido del ATS). Las cerradas
  salen marcadas y no se puntúan.
- **Republicadas**: si la misma oferta vuelve a aparecer, se suma a un contador («republicada ×3»),
  que suele indicar que les cuesta cubrirla.
- **Duplicados**: misma empresa y título (ignorando «Inc.», «S.L.», etc.) se guardan una sola vez,
  vengan de LinkedIn o del portal.
- **Requisitos eliminatorios**: Claude desglosa la oferta en requisitos (eliminatorio / importante /
  deseable) y si cumples cada uno. Si no cumples uno eliminatorio, la nota se limita a 45 y el
  veredicto pasa a «no aplicar», lo diga o no el modelo. Los que no puede saber por tu perfil salen
  como «confírmalo en tu perfil».
- **Datos inventados**: tras generar CV, carta y respuestas se buscan cifras y nombres técnicos que
  no estén en tu perfil ni en la oferta, y se listan en «Datos a revisar antes de enviar».

## Cómo sigue la oferta hasta la empresa

LinkedIn solo enseña el enlace externo con sesión iniciada, y este proyecto **no usa tu cuenta**
(para no arriesgar un bloqueo). En su lugar busca el portal de empleo de la empresa en los ATS con
API pública y localiza la misma oferta por el título (coincidencia ≥ 85 %). De ahí saca la
descripción completa, el enlace al formulario y, en Greenhouse, las preguntas del formulario para
que Claude te prepare borradores.

Workday no se puede descubrir a partir del nombre de la empresa (la URL lleva tenant y sitio), y los
portales propios tampoco: en el detalle tienes un botón para buscarla y un campo para pegar el
enlace (Ashby, Greenhouse, Lever, Workable, SmartRecruiters, Personio o Workday). O añade la empresa
a la lista de vigiladas.

## Límites

- LinkedIn limita las peticiones sin sesión. El programa espera entre peticiones y reintenta solo;
  si aun así frena, lo que falte se completa en la siguiente ejecución.
- **Nada se envía sin tu visto bueno.** El envío automático solo cubre Ashby, Greenhouse, Lever, Teamtailor y Personio; en el
  resto de webs (Workday, portales propios…) te deja CV y carta preparados y aplicas tú a mano.
- No resuelve CAPTCHAs ni inicia sesión por ti: si aparece uno, espera a que lo resuelvas en el navegador.
- Coste de Claude: puntuar usa esfuerzo bajo; los documentos, esfuerzo alto. Se cambia en `config.yaml`.

## Privacidad

`.env`, `perfil/` (salvo la plantilla) y `data/` están en `.gitignore`: tu clave, tus datos personales
y tu historial de candidaturas no se suben al repo.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

## Licencia

[MIT](LICENSE).
