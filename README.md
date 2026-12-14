# AI job search automation with Claude: find, score and apply to jobs

**English** · [Español](README.es.md)

A self-hosted Python tool that starts from your CV. You upload it, tell the tool what you want to work on, where and under which conditions, and it proposes concrete job titles and sets up the searches. It then searches LinkedIn job listings (public view, no account), follows each one to the company's own application page on Ashby, Greenhouse, Lever, Workable, SmartRecruiters, Personio or Workday, and scores it against your profile with Claude. For the best matches it prepares a tailored CV (résumé), a cover letter and answers for the application form, submits the ones you approve on Ashby, Greenhouse, Lever, Teamtailor and Personio, and keeps an application tracker in a local dashboard. It runs with an Anthropic API key or, without one, through Claude Code commands.

> **Language note:** the interface, the commands (`buscar`, `puntuar`, `preparar`, `enviar`...), `config.yaml` and the profile template are in Spanish. This README explains all of them in English; the commands and file names below are kept exactly as they are in the tool.

```
Your CV ──► your preferences ──► proposed job titles ──► searches set up in config.yaml
                                                              │
                                                              ▼
LinkedIn (public view) ──► job detail ──► company site (Ashby, Greenhouse, Lever,
                                                        Workable, SmartRecruiters, Personio, Workday)
Watched companies (config.yaml) ──► their careers portal directly ─┘
                                     │
                                     ▼
              Still open? ──► Claude scores the fit against perfil/perfil.md
                              (+ fixed rules: unmet knockout requirements ⇒ score ≤ 45)
                                     │
                                     ▼
          Dashboard: recommended → "Me interesa" (interested) → CV + cover letter + answers → Aplicada (applied) → …
```

## Features

- Guides you from your CV to your searches: you upload the CV, answer a few questions and review the job titles it proposes (`/empezar`, in Claude Code).
- Searches LinkedIn jobs without logging in, and reads the jobs of companies you watch directly from their applicant tracking system (ATS).
- Scores each job with Claude against your own profile, with fixed rules on top of the model's answer.
- Prepares a tailored CV and cover letter, converts them to PDF and proposes an answer for each field of the application form.
- Submits approved applications on Ashby, Greenhouse, Lever, Teamtailor and Personio with a real browser (Playwright).
- Tracks every application (status, last email, contact person, interview date, next step) in a local dashboard.
- Works with an Anthropic API key, or without one through Claude Code commands.

## Quick start

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env        # and set your ANTHROPIC_API_KEY
```

## Start here: your CV, your preferences, your job matches

1. **Upload your CV.** Copy it to `perfil/cv.pdf` (`cv.docx`, `cv.md` and `cv.txt` also work). The `perfil/` folder is
   ignored by git: nothing in it is uploaded to the repo.
2. **Tell it what you want.** In Claude Code, open this folder and run `/empezar`. It reads your CV and asks, in one
   message, what you want to work on, where, work mode (on-site, hybrid, remote), minimum salary, languages and what you
   do not want, proposing as defaults what your CV already makes clear. It saves your answers in `perfil/preferencias.yaml`
   and writes `perfil/perfil.md` using only facts from your CV and your answers; whatever is missing is marked
   "por completar" (to be completed) and listed for you.
3. **Review the proposed jobs and search.** `/empezar` proposes 5 to 10 concrete job titles that fit your CV and
   preferences. You pick or correct them, it shows you the change to `config.yaml` before saving it, and it runs the first
   search. Then run `/puntuar` to score the results.

`/empezar` needs Claude Code: there is no equivalent with the API key or in the dashboard.

Prefer to do it by hand, or not using Claude Code?

1. Copy `perfil/perfil.example.md` to `perfil/perfil.md` and fill it in (above all **Experiencia con IA** and
   **Liderazgo y equipos**, the AI experience and leadership sections). Claude only uses facts that are written
   there, both to score jobs and to write your documents.
2. Copy `perfil/preferencias.example.yaml` to `perfil/preferencias.yaml` and fill it in.
3. Edit the searches, watched companies and filters in `config.yaml` (it ships with an example for AI roles in
   Europe: replace it with your own job titles and places).
4. Open the dashboard:

```powershell
.venv\Scripts\python -m jobhunt web
```

It opens at http://127.0.0.1:8642. Click **Buscar ahora** (search now).

## Commands

| Command | What it does |
|---|---|
| `python -m jobhunt web` | Local dashboard |
| `python -m jobhunt buscar` | Searches, follows each job to the company site and scores it (same as the button) |
| `python -m jobhunt puntuar` | Scores whatever is still pending |
| `python -m jobhunt repuntuar` | Re-scores everything (useful after improving your profile) |
| `python -m jobhunt preparar` | Prepares the application forms of the best-scoring jobs |
| `python -m jobhunt enviar` | Submits the approved applications (`--prueba` to fill without submitting) |
| `python -m jobhunt candidaturas` | Lists the applications in progress (`--json` for an agent) |
| `python -m jobhunt registrar ID` | Records an update: `--estado`, `--correo`, `--entrevista`, `--pendiente`, `--contacto`, `--nota` |
| `python -m jobhunt agente …` | Keyless mode: hands material to Claude Code and stores what it returns |

## Automatic applications

For jobs with an **Ashby, Greenhouse, Lever, Teamtailor or Personio** form (common at AI companies). LinkedIn Easy Apply
and Workday are out of scope: they require your account, and automating it goes against their terms.

```powershell
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m playwright install chromium
```

| Step | Where | What happens |
|---|---|---|
| 1. Prepare | `python -m jobhunt preparar` or "Envíos → Preparar las mejores" | Tailors the CV and cover letter, converts them to PDF, reads the form (without filling it in) and Claude proposes an answer per field |
| 2. They need you | "Envíos" | What your profile cannot answer (visa, salary, start date...). You answer once and it is reused everywhere |
| 3. Approval | "Envíos" or the job page | You see what will be answered and approve (one, several or all) |
| 4. Submit | `python -m jobhunt enviar` or "Enviar ahora" | A real browser fills in the form, saves a screenshot and submits. `--prueba` fills in without submitting |

Rules enforced in code: nothing is submitted without approval; Claude cannot answer anything that is not in your
profile or in your saved answers; a required field without an answer blocks the submission; daily and per-company
limits (`envio:` in `config.yaml`); if a CAPTCHA appears it is not bypassed: the tool waits for you to solve it in
the window (with `navegador_visible: false` the job is set aside under "Con problemas", i.e. "With problems").
Order of preparation and submission: Switzerland and companies marked `prioritaria: true` first and, within those,
the most recently published (and, at equal age, the higher score). If the confirmation does not appear after
clicking "Enviar", the job stays in "Sin confirmar" (unconfirmed) and you decide whether it went through: it is never
resubmitted automatically.
Every submission leaves `data/envios/<id>/antes.png` and `despues.png` (before and after), and the job moves to "Aplicada" (applied).

Fill in "Datos para formularios" (form data) in `perfil/perfil.md` beforehand: the more complete it is, the fewer questions it asks you.

### Daily automatic search (Windows)

From the repo folder, create a task that runs the search every morning at 8:30 (the log goes to
`data\buscar.log`):

```powershell
schtasks /Create /SC DAILY /ST 08:30 /TN "Busqueda trabajo" /TR "\"$PWD\buscar.cmd\"" /F
```

## Without an API key (Claude Code)

`ANTHROPIC_API_KEY` is not required. Without it, the AI work is done by Claude Code with your subscription:

| In Claude Code | What it does |
|---|---|
| `/empezar` | First step: reads your CV in `perfil/`, asks your preferences, writes your profile, proposes job titles and sets up `config.yaml` |
| `/puntuar` | Scores the pending jobs (`/puntuar 12 15` to re-score those) |
| `/preparar` | CV, cover letter and form answers for the best ones (`/preparar 12` for a specific job) |
| `/seguimiento` | Checks your email and updates the applications |
| `/humanizer` | Removes the marks of AI writing from a text; `/preparar` always applies it to the CV, cover letter and answers |
| `/rutina` | Everything in a row: search, score, prepare and check email, with a summary at the end |

It uses the same rules and goes through the same checks in code as the API mode (score cap for a knockout
requirement, a check for data that does not come from your profile, validation of every form field).
The difference: it only runs when you launch it; the "Puntuar" and "Preparar" buttons in the dashboard need
the key. Searching, approving, submitting and the board work the same in both modes.

## Application tracking

Each application stores its status, the company's last email, the contact person, the interview date and
what you have to do next. The board shows it at the top: **Próximas entrevistas** (upcoming interviews) and **Te toca a ti** (your turn).

The program does not read your email: Claude does, through the Gmail connector. In Claude Code, type
`/seguimiento` and it will:

1. Look for replies from the companies you applied to.
2. Classify each one (acknowledgement, rejection, request for information, interview, offer) and update the tracker.
3. Write the replies and show you the text in the chat. With your approval, Claude sends them.
4. To propose dates it uses your calendar if a calendar connector is connected; otherwise, the "Disponibilidad para
   entrevistas" (interview availability) section of your profile.

You can also record things by hand on the job page, or add a job from any website by pasting its link into the board.

## Dashboard

- **Ofertas** (jobs): recommended (score ≥ `destacar_desde`), all, unscored, interesting and discarded.
  Each job shows the score, the verdict, the work mode, the salary if listed and whether it was
  found on the company's own site.
- **Job detail**: why it fits and what is missing, knockout requirements, a direct link to the company's
  form, and the **Preparar CV, carta y respuestas** button (prepare CV, cover letter and answers). The CV and cover letter can
  be copied, downloaded as Markdown or opened in a print view to save them as PDF.
- **Candidaturas** (applications): board Interesante → Aplicada → Entrevista → Oferta → Rechazada (interesting → applied → interview → offer → rejected). When a
  job is marked as applied, a follow-up reminder is scheduled for 7 days later (configurable);
  overdue ones appear at the top of the home page.
- **Add by link**: paste a LinkedIn job you found yourself and it enters the same flow.

## Watched companies

Many forward-deployed engineer (FDE) roles at AI labs appear first (or only) on their own careers portal. In `config.yaml` →
`empresas.lista` you give a name, ATS and slug (e.g. `{nombre: OpenAI, ats: ashby, slug: openai}`), and on
every search their jobs are read directly. A job is kept if it meets these conditions:

- **title**: matches `empresas.titulos` (regex);
- **location**: matches `ubicaciones` (Switzerland, the Netherlands, the Nordics, Spain...), **or** it is remote (`remoto`) for a
  region that includes you (`remoto_regiones`: Europe, EMEA, global...) or has no country. A remote role tied to
  another country ("Remote - France") is dropped because it usually requires living there.

Workday and SmartRecruiters do not give the full listing, so the `terminos` (search terms) are searched there.
For Workday the slug is `tenant.wdN/Site` (taken from the URL: `salesforce.wd12.myworkdayjobs.com/External_Career_Site`).

## What it does before and after scoring

- **Closed jobs**: on every search, saved jobs are checked to see whether they are still open
  (LinkedIn "No longer accepting applications", or removed from the ATS). Closed ones are
  marked and not scored.
- **Reposted jobs**: if the same job shows up again, a counter goes up ("republicada ×3", reposted ×3),
  which often suggests the company is struggling to fill it.
- **Duplicates**: the same company and title (ignoring "Inc.", "S.L.", etc.) are stored only once,
  whether they come from LinkedIn or from the portal.
- **Knockout requirements**: Claude breaks the job down into requirements (knockout / important /
  nice to have) and whether you meet each one. If you do not meet a knockout requirement, the score is capped at 45 and the
  verdict becomes "do not apply", whether or not the model says so. Those it cannot know from your profile appear
  as "confirm it in your profile".
- **Invented data**: after the CV, cover letter and answers are generated, the tool looks for figures and technical names
  that are in neither your profile nor the job, and lists them under "Datos a revisar antes de enviar" (data to check before sending).

## How it follows a job to the company site

LinkedIn only shows the external link when you are logged in, and this project **does not use your account**
(to avoid risking a block). Instead it looks for the company's careers portal on the ATS platforms with a
public API and finds the same job by title (match ≥ 85 %). From there it takes the full
description, the link to the form and, on Greenhouse, the form questions so that
Claude can prepare drafts for you.

Workday cannot be discovered from a company name (the URL carries a tenant and a site), and neither can
custom portals: on the job page there is a button to look for it and a field to paste the
link (Ashby, Greenhouse, Lever, Workable, SmartRecruiters, Personio or Workday). Or add the company
to the watched list.

## Limits

- LinkedIn rate-limits requests without a session. The program waits between requests and retries on its own;
  if it still slows down, whatever is missing is completed on the next run.
- **Nothing is submitted without your approval.** Automatic submission only covers Ashby, Greenhouse, Lever, Teamtailor and Personio; on the
  rest of the sites (Workday, custom portals...) it leaves the CV and cover letter ready and you apply by hand.
- It does not solve CAPTCHAs or log in for you: if one appears, it waits for you to solve it in the browser.
- Claude cost: scoring uses low effort; documents use high effort. Change it in `config.yaml`.

## Privacy

`.env`, `perfil/` (except the template) and `data/` are in `.gitignore`: your key, your personal data
and your application history are not uploaded to the repo.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

## FAQ

**Does it use my LinkedIn account?** No. It reads the public job pages and never logs in, to avoid risking a block. Easy Apply is not automated.

**Does it submit applications without my approval?** No. Nothing is submitted until you approve it, and a required form field without an answer blocks the submission.

**Do I need an Anthropic API key?** No. Without a key, Claude Code does the scoring and document preparation through the `/puntuar`, `/preparar`, `/seguimiento` and `/rutina` commands, using your subscription. Only the "Puntuar" and "Preparar" buttons in the dashboard need the key.

**Does it solve CAPTCHAs?** No. If one appears, the tool waits for you to solve it in the browser window.

## License

[MIT](LICENSE).

---

Built by levantelabs. Small things, well made.
