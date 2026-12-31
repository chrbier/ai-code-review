# AI Code Review

Automatisiertes Code-Review-Tool als **wiederverwendbare GitHub Action**. Nutzt OpenAI GPT-4o um den Commit-Diff zu analysieren und je nach Schweregrad die Pipeline stoppt oder Fix-PRs erstellt.

## Funktionsweise

```
Push auf main (in deinem Repo)
  → GitHub Actions triggert
    → Action checkt dein Repo + dieses Tool aus
      → Commit-Diff wird an OpenAI GPT-4o gesendet
        → CRITICAL → Pipeline FAIL + GitHub Issue
        → WARNING  → Automatischer Fix-PR
        → INFO     → Nur im Log
```

## Setup in deinem Repo (3 Schritte)

### 1. Repository Secret anlegen

Unter **Settings → Secrets and variables → Actions** den Secret `OPENAI_API_KEY` mit deinem OpenAI API Key anlegen.

### 2. Workflow-Datei kopieren

Erstelle `.github/workflows/ai-review.yml` in deinem Ziel-Repo:

```yaml
name: AI Code Review

on:
  push:
    branches: [main]

permissions:
  contents: write
  issues: write
  pull-requests: write

jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout repository
        uses: actions/checkout@v4
        with:
          fetch-depth: 2

      - name: Run AI Code Review
        uses: <dein-username>/ai-code-review@main
        with:
          openai_api_key: ${{ secrets.OPENAI_API_KEY }}
          github_token: ${{ secrets.GITHUB_TOKEN }}
```

Ersetze `<dein-username>` mit deinem GitHub-Benutzernamen.

### 3. Pushen – fertig!

Bei jedem Push auf `main` läuft das Review automatisch.

## Konfiguration

### Via Action-Inputs (im Workflow)

```yaml
- uses: <dein-username>/ai-code-review@main
  with:
    openai_api_key: ${{ secrets.OPENAI_API_KEY }}
    github_token: ${{ secrets.GITHUB_TOKEN }}
    model: gpt-6.2-sol     # Modell fest vorgeben (sonst .ai-review.yml)
    fail_on: warning          # auch bei Warnings failen
    create_fix_prs: "false"   # keine automatischen Fix-PRs
```

### Via `.ai-review.yml` (im Ziel-Repo)

```yaml
model: gpt-6.2-sol        # Standard, wenn nichts gesetzt ist
reasoning_effort: medium    # nur fuer Reasoning-Modelle: low | medium | high
fail_on: critical
create_fix_prs: true
max_files: 300              # darueber hinaus: im PR-Kommentar als "Nicht geprueft"
max_context_chars: 300000   # Zeichen je Anfrage (Diff + volle Dateien)
language: de
pr_comment: true            # Kommentar im PR, nur bei pull_request-Ereignissen (nicht bei push)
skip_patterns:              # gar nicht pruefen (fnmatch, "*" passt auch auf "/")
  - "src/generated/*"
diff_only_patterns:         # nur den Diff schicken, nicht die ganze Datei
  - "src/lib/i18n/messages/*"
project_context: |
  Rollen, Vertrauensgrenzen und Sicherheitsregeln der App.
  Wird an den System-Prompt angehaengt.
```

Action-Inputs (`model`, `fail_on`, `create_fix_prs`) haben Vorrang vor der
Datei-Konfiguration, aber nur, wenn sie im Workflow gesetzt sind. Fehlen sie,
gilt der Wert aus `.ai-review.yml`, sonst der Standard des Tools.

### PR-Kommentar

Der Kommentar entsteht nur, wenn der Workflow auf `pull_request` laeuft; bei
`push` gibt es keine PR-Nummer. Er wird bei jedem neuen Push auf den PR
aktualisiert. Wiederverwendet werden nur Kommentare von `github-actions[bot]`
(bzw. dem Login in der Umgebungsvariable `AI_REVIEW_COMMENT_AUTHOR`, wenn mit
einem anderen Token gearbeitet wird). Im PR ist ein Merge-Commit ohne Branch
ausgecheckt, deshalb dort `create_fix_prs: "false"` setzen. PRs aus Forks
erhalten keine Secrets; dort laeuft das Review nicht.

`.ai-review.yml` wird aus dem geprueften Stand gelesen. Aendert ein PR die
Datei, weist der Kommentar darauf hin.

### Grosse PRs

Passt der PR nicht in eine Anfrage, werden die Dateien nach Fachbereich
gruppiert (z. B. `src/app/api/portal/patients/**`, `src/lib/portal/patients/**`
und die zugehoerigen Tests landen zusammen in einer Anfrage). Dateien, die
nicht geprueft werden konnten, stehen im PR-Kommentar und im Log.

Fuer den PR-Kommentar braucht der Workflow `pull-requests: write`.

## Severity-Level

| Level | Aktion | Beispiele |
|-------|--------|-----------|
| **critical** | Pipeline FAIL + Issue | Security-Lücken, Crashes, Datenverlust |
| **warning** | Fix-PR erstellt | Code Smells, fehlende Fehlerbehandlung |
| **info** | Nur Log-Output | Style-Hinweise, Dokumentation |

## Lokal testen

```bash
cd ai-code-review
pip install -r requirements.txt
export OPENAI_API_KEY="sk-..."
export GITHUB_TOKEN="ghp_..."
export GITHUB_REPOSITORY="owner/repo"
python -m src
```

## Projektstruktur

```
ai-code-review/              ← Dieses Repo (zentral)
├── action.yml                # Composite Action Definition
├── .github/workflows/        # Self-Test Workflow
├── src/
│   ├── models.py             # Pydantic Models
│   ├── openai_client.py      # OpenAI API Integration
│   ├── github_client.py      # GitHub API (Issues, PRs)
│   └── reviewer.py           # Hauptlogik
├── prompts/
│   └── review_system.md      # System-Prompt (konfigurierbar)
├── examples/
│   └── caller-workflow.yml   # Kopiervorlage für Ziel-Repos
├── requirements.txt
└── tests/

dein-projekt/                 ← Dein Ziel-Repo
└── .github/workflows/
    └── ai-review.yml         # ~15 Zeilen, referenziert dieses Repo
```
