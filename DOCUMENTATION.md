# AI Code Review – Technische Dokumentation

> Automatisiertes Code Review mit OpenAI GPT, integriert als GitHub Actions Composite Action.

---

## Inhaltsverzeichnis

1. [Projektübersicht](#1-projektübersicht)
2. [Architektur & Datenfluss](#2-architektur--datenfluss)
3. [Projektstruktur](#3-projektstruktur)
4. [Datei-Referenz (Detail)](#4-datei-referenz-detail)
5. [Konfiguration](#5-konfiguration)
6. [Integration in Ziel-Repos](#6-integration-in-ziel-repos)
7. [Feature-Liste](#7-feature-liste)
8. [Tests](#8-tests)
9. [Bekannte Einschränkungen & offene Punkte](#9-bekannte-einschränkungen--offene-punkte)
10. [Abhängigkeiten](#10-abhängigkeiten)

---

## 1. Projektübersicht

Dieses Projekt ist ein **zentrales GitHub-Repository** (`chrbier/ai-code-review`), das als **Composite GitHub Action** funktioniert. Es wird in beliebigen Ziel-Repos referenziert und führt bei jedem Push automatisch ein AI-gestütztes Code Review durch.

### Was passiert bei einem Push?

```
Push auf Branch → GitHub Action startet → Diff + Dateiinhalt extrahiert
    → OpenAI GPT analysiert den Code → Findings werden klassifiziert
        → Critical: Pipeline schlägt fehl + GitHub Issue wird erstellt
        → Warning: Fix-PR wird automatisch erstellt
        → Info: Wird geloggt, keine Aktion
```

### Kernprinzip

Der Reviewer schickt **nicht nur den Diff**, sondern auch den **vollständigen Dateiinhalt** (post-change) an GPT. Dadurch kann das Modell:
- Variablen-Typen und Funktionssignaturen im Kontext verstehen
- Korrekte Import-Nutzung prüfen
- False Positives bei Refactorings vermeiden

---

## 2. Architektur & Datenfluss

```
┌─────────────────────────────────────────────────────────────────┐
│                        Ziel-Repository                          │
│  .github/workflows/ci.yml                                       │
│    └─ uses: chrbier/ai-code-review@main                         │
└──────────────────────────┬──────────────────────────────────────┘
                           │ triggers
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                   ai-code-review (Action)                        │
│                                                                  │
│  action.yml                                                      │
│    ├─ Setup Python 3.12                                          │
│    ├─ pip install requirements.txt                               │
│    └─ python -m src --action-path $ACTION_PATH                   │
│                           │                                      │
│  src/__main__.py          │ Entry Point                          │
│    └─ setzt prompt_dir    │                                      │
│    └─ ruft run() auf      │                                      │
│                           ▼                                      │
│  src/reviewer.py  ◄── Orchestrierung                             │
│    ├─ load_config()         Konfig laden (.ai-review.yml + ENV)  │
│    ├─ get_changed_files()   Geänderte Dateien ermitteln          │
│    ├─ _filter_files()       Binaries/Workflows ausfiltern        │
│    ├─ get_commit_diff()     Unified Diff holen                   │
│    ├─ _split_diff_by_file() Diff pro Datei aufsplitten           │
│    ├─ _read_file_contents() Vollständige Dateien lesen           │
│    ├─ _build_review_payload() Diff + Content zusammenbauen       │
│    ├─ review_diff()  ──►  src/openai_client.py  ──►  OpenAI API │
│    │                        ▲                                    │
│    │                  prompts/review_system.md (System Prompt)    │
│    │                                                             │
│    ├─ post_summary_issue()  ──►  src/github_client.py            │
│    ├─ create_fix_pr()       ──►     └─► GitHub API (PyGithub)    │
│    └─ sys.exit(1) bei Critical Findings                          │
└─────────────────────────────────────────────────────────────────┘
```

### Zusammenspiel der Module

| Modul | Verantwortung | Abhängigkeiten |
|-------|---------------|----------------|
| `__main__.py` | Entry Point, CLI-Argumente | `openai_client`, `reviewer` |
| `reviewer.py` | Orchestrierung des gesamten Ablaufs | `openai_client`, `github_client`, `models` |
| `openai_client.py` | Kommunikation mit OpenAI API | `models` |
| `github_client.py` | Git-Operationen + GitHub API | `models` |
| `models.py` | Datenstrukturen (Pydantic) | – (keine internen Deps) |

**Abhängigkeitsgraph:**
```
__main__.py
    └─► reviewer.py
            ├─► openai_client.py
            │       └─► models.py
            ├─► github_client.py
            │       └─► models.py
            └─► models.py
```

---

## 3. Projektstruktur

```
ai-code-review/
├── action.yml                      # GitHub Action Definition (Composite)
├── requirements.txt                # Python-Abhängigkeiten
├── README.md                       # Kurzanleitung
├── DOCUMENTATION.md                # Diese Datei
├── .gitignore
│
├── src/                            # Hauptcode
│   ├── __init__.py
│   ├── __main__.py                 # Entry Point (python -m src)
│   ├── models.py                   # Pydantic Datenmodelle
│   ├── openai_client.py            # OpenAI API Wrapper
│   ├── github_client.py            # GitHub API + Git Operationen
│   └── reviewer.py                 # Orchestrierung & Geschäftslogik
│
├── prompts/
│   └── review_system.md            # System Prompt für GPT
│
├── tests/
│   ├── __init__.py
│   └── test_reviewer.py            # Unit Tests (18 Tests)
│
├── examples/
│   └── caller-workflow.yml         # Beispiel-Workflow für Ziel-Repos
│
└── .github/
    └── workflows/
        └── code-review.yml         # Self-Test Workflow für dieses Repo
```

---

## 4. Datei-Referenz (Detail)

### 4.1 `src/models.py` – Datenmodelle

Definiert die Pydantic-Modelle für die strukturierte Kommunikation mit der OpenAI API.

| Klasse/Enum | Beschreibung |
|-------------|-------------|
| `Severity` | Enum mit drei Stufen: `CRITICAL`, `WARNING`, `INFO` |
| `Finding` | Einzelnes Review-Finding mit Severity, Datei, Zeile, Nachricht und optionalem Fix |
| `ReviewResponse` | Antwort-Wrapper mit Summary-Text und Liste von Findings |

**Finding-Felder:**
- `severity: Severity` – Schweregrad
- `file: str` – Relativer Dateipfad
- `line: Optional[int]` – Zeilennummer (approximiert)
- `message: str` – Beschreibung des Problems
- `suggested_fix: Optional[str]` – Vorgeschlagener Fix-Code

---

### 4.2 `src/openai_client.py` – OpenAI API Wrapper

Zuständig für die Kommunikation mit der OpenAI API.

| Funktion/Variable | Beschreibung |
|-------------------|-------------|
| `prompt_dir: Path` | Pfad zum Prompt-Verzeichnis (überschreibbar zur Laufzeit) |
| `_load_system_prompt()` | Lädt `review_system.md` als System Prompt |
| `review_diff(diff_text, model, api_key)` | Sendet Payload an GPT, parsed JSON-Antwort zu `ReviewResponse` |

**Konfiguration des API-Calls:**
- `temperature: 0.2` – Niedrig für konsistente, deterministische Reviews
- `response_format: {"type": "json_object"}` – Erzwingt JSON-Output
- System Prompt wird aus externer Markdown-Datei geladen (editierbar ohne Code-Änderung)

---

### 4.3 `src/github_client.py` – GitHub API Client

Kapselt alle Interaktionen mit Git (CLI) und der GitHub API (PyGithub).

| Funktion | Beschreibung |
|----------|-------------|
| `get_commit_diff(base_ref)` | Holt den Unified Diff via `git diff HEAD~1 HEAD` |
| `get_changed_files()` | Listet geänderte Dateien via `git diff --name-only HEAD~1 HEAD` |
| `create_issue(title, body, labels)` | Erstellt ein GitHub Issue |
| `create_fix_pr(finding, branch_base)` | Erstellt einen Branch mit Fix und öffnet einen PR |
| `post_summary_issue(findings, summary, commit_sha)` | Erstellt ein Summary-Issue für alle Critical Findings |

**Fix-PR Ablauf (create_fix_pr):**
1. Neuen Branch `ai-fix/<uuid>` vom Basis-Branch erstellen
2. Dateiinhalt über GitHub API lesen
3. Datei mit `suggested_fix` überschreiben und committen
4. Pull Request öffnen mit Beschreibung des Findings

---

### 4.4 `src/reviewer.py` – Hauptlogik / Orchestrierung

Das Herzstück des Systems. Steuert den gesamten Review-Ablauf.

#### Konstanten

| Konstante | Wert | Beschreibung |
|-----------|------|-------------|
| `DEFAULT_CONFIG` | dict | Standard-Konfiguration (Model, Fail-On, etc.) |
| `SKIP_EXTENSIONS` | set | Dateiendungen die ignoriert werden (.lock, .png, .svg, ...) |
| `SKIP_PATHS` | set | Pfade die ignoriert werden (.github/workflows) |
| `max_context_chars` (Config) | 300.000 | Max. Zeichen je Anfrage (~75k Tokens) |

#### Funktionen

| Funktion | Beschreibung |
|----------|-------------|
| `load_config()` | Lädt Konfig aus `.ai-review.yml` → überschrieben durch ENV-Variablen (INPUT_*) |
| `_get_current_branch()` | Aktueller Git Branch via `git rev-parse` |
| `_get_commit_sha()` | Aktueller Commit SHA via `git rev-parse HEAD` |
| `_split_reviewable(files, max_files)` | Filtert Binaries, Lockfiles, Workflows; liefert (geprüft, über max_files) |
| `_area_key(path)` | Fachbereich einer Datei, z. B. `portal/patients` für Route, Lib und Test |
| `_plan_batches(...)` | Teilt Dateien in Anfragen auf, Dateien eines Fachbereichs bleiben zusammen |
| `_format_pr_comment(...)` | Baut den PR-Kommentar inkl. Liste nicht geprüfter Dateien |
| `_split_diff_by_file(diff_text)` | Splittet Unified Diff in Dict {Dateiname: Diff-Chunk} |
| `_read_file_contents(files)` | Liest den vollständigen Inhalt jeder geänderten Datei |
| `_build_review_payload(files, diffs, contents)` | Baut strukturierten Payload (Diff + Full Content) pro Datei |
| `run()` | **Hauptfunktion** – orchestriert den gesamten Ablauf |

#### Ablauf von `run()`

```
1. Konfiguration laden
2. Commit SHA + Branch ermitteln
3. Geänderte Dateien auflisten
4. Dateien filtern (Binaries, Workflows, Max-Limit)
5. Diff holen + nach Dateien splitten
6. Vollständige Dateiinhalte lesen
7. Review-Payload bauen (Diff + Full Content)
8. Anfragen planen (_plan_batches) und an OpenAI senden (Responses API, store=False)
   - Passt alles in max_context_chars: eine Anfrage
   - Sonst: nach Fachbereich gruppiert; zu große Dateien nur mit Diff,
     noch größere als "nicht geprüft" vermerkt
9. Findings nach Severity sortieren + loggen
10. Im PR: ein Kommentar mit allen Findings und nicht geprüften Dateien
    (wird bei jedem Push aktualisiert); außerhalb eines PRs bei Critical ein Issue
11. Bei Warning + suggested_fix: Fix-PR erstellen
12. Bei Critical: sys.exit(1) → Pipeline schlägt fehl
```

---

### 4.5 `src/__main__.py` – Entry Point

Ermöglicht `python -m src` als Aufruf. Akzeptiert `--action-path` um den Prompt-Pfad korrekt zu setzen, wenn das Tool als Composite Action läuft (das `src`-Package liegt dann im Action-Verzeichnis, nicht im Workspace).

---

### 4.6 `action.yml` – GitHub Action Definition

Definiert die Composite Action mit:

**Inputs:**

| Input | Required | Default | Beschreibung |
|-------|----------|---------|-------------|
| `openai_api_key` | ja | – | OpenAI API Key |
| `github_token` | ja | – | GitHub Token für Issues/PRs |
| `model` | nein | leer | OpenAI Modell; leer = `.ai-review.yml` bzw. `gpt-6.2-sol` |
| `fail_on` | nein | leer | Ab welcher Severity die Pipeline fehlschlägt; leer = `.ai-review.yml` bzw. `critical` |
| `create_fix_prs` | nein | leer | Ob Fix-PRs erstellt werden sollen; leer = `.ai-review.yml` bzw. `true` |

**Steps:**
1. Python 3.12 einrichten
2. Dependencies installieren (`pip install -r requirements.txt`)
3. Review starten (`python -m src --action-path ...`)

**Wichtig:** `PYTHONPATH` wird auf das Action-Verzeichnis gesetzt, damit Python das `src`-Package findet.

---

### 4.7 `prompts/review_system.md` – System Prompt

Der System Prompt instruiert GPT als Code Reviewer. Er definiert:

- **Eingabeformat:** Diff + vollständiger Dateiinhalt pro Datei
- **Severity-Stufen:** Critical, Warning, Info mit klaren Definitionen
- **Review-Kategorien:** Security, Bugs, Performance, Error Handling, Maintainability
- **Regeln:** Nur echte Issues reporten, präzise Zeilen referenzieren, bei sauberem Code leere Liste zurückgeben
- **Output-Format:** Exaktes JSON-Schema mit `summary` und `findings`-Array

> Der Prompt ist als separate Markdown-Datei ausgelagert und kann ohne Code-Änderung angepasst werden.

---

### 4.8 `examples/caller-workflow.yml` – Beispiel für Ziel-Repos

Minimaler GitHub Actions Workflow, der in ein Ziel-Repo kopiert wird. Enthält:
- Push-Trigger auf `main`
- Notwendige Permissions (`contents: write`, `issues: write`, `pull-requests: write`)
- Checkout mit `fetch-depth: 2` (nötig für `git diff HEAD~1`)
- Referenz auf `chrbier/ai-code-review@main`

---

### 4.9 `tests/test_reviewer.py` – Unit Tests

18 Tests in 8 Testklassen, alle ohne echte API-Calls (Mock/Offline):

| Testklasse | Tests | Was wird getestet? |
|------------|-------|--------------------|
| `TestModels` | 4 | Pydantic-Modelle: minimales Finding, vollständiges Finding, leere Response, JSON-Parsing |
| `TestDiffSplitting` | 2 | Diff-Splitting nach Dateien, leerer Diff |
| `TestFilterFiles` | 3 | Binary-Filter, Max-Files-Limit, Lock-File-Filter |
| `TestConfig` | 2 | Default-Konfiguration, Custom YAML-Config |
| `TestBuildReviewPayload` | 3 | Diff+Content kombiniert, nur Diff (gelöschte Datei), mehrere Dateien |
| `TestReadFileContents` | 2 | Existierende Dateien lesen, fehlende Dateien überspringen |
| `TestFilterWorkflowPaths` | 1 | .github/workflows wird gefiltert |
| `TestOpenAIClient` | 1 | Gemockter OpenAI-Call, JSON-Parsing der Response |

---

## 5. Konfiguration

### Prioritätsreihenfolge (höchste zuerst)

1. **GitHub Action Inputs** (werden zu `INPUT_*` ENV-Variablen)
2. **`.ai-review.yml`** im Root des Ziel-Repos
3. **`DEFAULT_CONFIG`** in `reviewer.py`

### Konfigurationsoptionen

| Option | Typ | Default | Beschreibung |
|--------|-----|---------|-------------|
| `model` | string | `gpt-6.2-sol` | OpenAI Modell |
| `fail_on` | string | `critical` | `critical` oder `warning` |
| `create_fix_prs` | bool | `true` | Automatische Fix-PRs erstellen |
| `review_rules` | string | `all` | Welche Review-Kategorien (aktuell nicht differenziert) |
| `max_files` | int | `300` | Max. Anzahl Dateien pro Review, Rest erscheint als "nicht geprüft" |
| `max_context_chars` | int | `300000` | Max. Zeichen je Anfrage |
| `language` | string | `de` | Sprache von Summary und Findings |
| `project_context` | string | leer | App-spezifische Rollen und Sicherheitsregeln, wird an den System-Prompt angehängt |
| `reasoning_effort` | string | `medium` | Nur Reasoning-Modelle: `low`, `medium`, `high` |
| `pr_comment` | bool | `true` | Ergebnis als Kommentar im PR |
| `skip_patterns` | list | `[]` | Glob-Muster für Dateien, die nicht geprüft werden |
| `diff_only_patterns` | list | `[]` | Glob-Muster für Dateien, von denen nur der Diff geschickt wird (z. B. große Übersetzungsdateien) |

### Beispiel `.ai-review.yml`

```yaml
model: gpt-6.2-sol
fail_on: warning
create_fix_prs: false
project_context: |
  Patienten sehen nur eigene Daten. Login-E-Mail nur mit Bestätigung änderbar.
```

---

## 6. Integration in Ziel-Repos

### Voraussetzungen

1. **Secret `OPENAI_API_KEY`** im Ziel-Repo hinterlegen (Settings → Secrets → Actions)
2. **`GITHUB_TOKEN`** wird automatisch von GitHub Actions bereitgestellt

### Variante A: Eigener Workflow (neues Repo)

Datei `examples/caller-workflow.yml` nach `.github/workflows/ai-review.yml` kopieren.

### Variante B: In bestehenden Workflow integrieren

Beispiel aus dem Nutrilotse-Repo:

```yaml
permissions:
  contents: write
  issues: write
  pull-requests: write

jobs:
  test:
    # ... bestehende Tests ...

  ai-review:
    runs-on: ubuntu-latest
    if: github.event_name == 'push'
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 2
      - uses: chrbier/ai-code-review@main
        with:
          openai_api_key: ${{ secrets.OPENAI_API_KEY }}
          github_token: ${{ secrets.GITHUB_TOKEN }}

  deploy:
    needs: [test, ai-review]   # Deployment blockiert bei Critical Findings
    # ...
```

### Aktuell integrierte Repos

| Repo | Workflow-Datei | Deployment-Abhängigkeit |
|------|---------------|------------------------|
| Nutrilotse | `.github/workflows/ci.yml` | `deploy-staging` + `deploy-production` hängen von `ai-review` ab |
| Enzymrechner | `.github/workflows/test.yml` | `deploy` hängt von `ai-review` ab |

---

## 7. Feature-Liste

### Implementiert

- [x] **Automatisches Code Review bei Push** – kein manueller Trigger nötig
- [x] **Diff + Full File Context** – GPT bekommt den Diff und die vollständige Datei
- [x] **3-stufige Severity** – Critical (Pipeline fail), Warning (Fix-PR), Info (nur Log)
- [x] **Automatische Fix-PRs** – bei Warnings mit `suggested_fix` wird ein PR erstellt
- [x] **GitHub Issues bei Critical Findings** – mit detailliertem Summary
- [x] **Pipeline-Blockierung** – `sys.exit(1)` bei kritischen Findings stoppt Deployment
- [x] **Konfigurierbares Modell** – per YAML-Config oder Action-Input
- [x] **File-Filtering** – Binaries, Lock-Files, Workflow-Dateien werden übersprungen
- [x] **Batching** – kleine Repos als ein API-Call, große Repos pro Datei
- [x] **Reusable Composite Action** – einmal pflegen, in beliebig vielen Repos nutzen
- [x] **Externe Prompt-Datei** – System Prompt editierbar ohne Code-Änderung
- [x] **18 Unit Tests** – alle Kernfunktionen getestet (ohne API-Calls)

---

## 8. Tests

### Tests ausführen

```bash
cd D:\ai-code-review
python -m pytest tests/ -v
```

### Testabdeckung

Die Tests decken alle internen Funktionen ab. Externe API-Calls (OpenAI, GitHub) werden gemockt. Der `run()`-Integrationsfluss ist aktuell nicht durch einen End-to-End-Test abgedeckt.

---

## 9. Bekannte Einschränkungen & offene Punkte

### Einschränkungen

| Thema | Beschreibung |
|-------|-------------|
| **Workflow-Dateien** | `.github/workflows/*` werden komplett übersprungen, da `GITHUB_TOKEN` keine Workflows ändern darf |
| **Fix-PR Qualität** | `suggested_fix` von GPT ersetzt die gesamte Datei – kein Line-Level-Patching |
| **Nur letzter Commit** | Es wird nur `HEAD~1..HEAD` analysiert – Force-Pushes mit mehreren Commits werden nicht vollständig erfasst |
| **Token-Limit** | Dateien über `max_context_chars` werden nur mit Diff geprüft oder, wenn auch der zu groß ist, als "nicht geprüft" gemeldet |
| **Kein Caching** | Jeder Push triggert eine volle Review – keine inkrementelle Analyse |
| **Kosten** | Jeder Push verursacht OpenAI API-Kosten (abhängig von Dateigröße und Modell) |

### Offene Verbesserungsmöglichkeiten

| Priorität | Verbesserung | Beschreibung |
|-----------|-------------|-------------|
| Hoch | **Line-Level Patching** | Fix-PRs sollten nur die betroffenen Zeilen ändern statt die gesamte Datei |
| Hoch | **Review-Kommentare am PR** | Wenn ein PR-Workflow existiert, Findings als Review-Comments posten |
| Mittel | **Referenzierte Dateien als Kontext** | Imports parsen und referenzierte Dateien mitlesen (Stufe 2 Kontext) |
| Mittel | **Konfigurierbare Skip-Patterns** | `SKIP_EXTENSIONS` und `SKIP_PATHS` per `.ai-review.yml` konfigurierbar machen |
| Mittel | **Kosten-Tracking** | Token-Verbrauch und geschätzte Kosten pro Review loggen |
| Mittel | **Review-Ergebnis als Action Output** | Findings als structured output für nachgelagerte Steps bereitstellen |
| Niedrig | **Sprach-Konfiguration** | `language`-Config tatsächlich an den System Prompt übergeben |
| Niedrig | **review_rules differenzieren** | Nur bestimmte Kategorien prüfen (z.B. nur Security) |
| Niedrig | **End-to-End Tests** | Integrationstests mit gemocktem GitHub + OpenAI |
| Niedrig | **Rate Limiting** | Retry-Logik bei OpenAI API-Rate-Limits |

---

## 10. Abhängigkeiten

### Python Packages (`requirements.txt`)

| Package | Version | Zweck |
|---------|---------|-------|
| `openai` | ≥1.40.0 | OpenAI API Client |
| `PyGithub` | ≥2.3.0 | GitHub API Client (Issues, PRs, Branches) |
| `pydantic` | ≥2.7.0 | Datenvalidierung und JSON-Parsing |
| `pyyaml` | ≥6.0.1 | YAML-Config Parsing |

### GitHub Actions

| Action | Version | Zweck |
|--------|---------|-------|
| `actions/checkout` | v4 | Repository auschecken |
| `actions/setup-python` | v5 | Python 3.12 einrichten |

### Secrets (im Ziel-Repo)

| Secret | Beschreibung |
|--------|-------------|
| `OPENAI_API_KEY` | Muss manuell in den Repo-Settings hinterlegt werden |
| `GITHUB_TOKEN` | Wird automatisch von GitHub Actions bereitgestellt |
