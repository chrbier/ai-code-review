if config_changed:
    lines[5:5] = [
        "⚙️ Dieser PR ändert `.ai-review.yml`. Das Review lief bereits mit der "
        "geänderten Konfiguration (Prompt-Kontext, Muster, Grenzen); bitte die "
        "Änderung selbst prüfen.",
        "",
    ]