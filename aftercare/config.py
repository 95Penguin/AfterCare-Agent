"""Only load AfterCare settings. Never evaluate shell code or print secrets."""

import os
from pathlib import Path

ALIASES = {
    "LLM_BASE_URL": "AFTERCARE_BASE_URL",
    "LLM_MODEL": "AFTERCARE_MODEL",
    "LLM_API_KEY": "AFTERCARE_API_KEY",
    "AFTERCARE_MODE": "AFTERCARE_MODE",
}


def load_config(path=Path(".env")):
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        name = ALIASES.get(key, key)
        if sep and name in ALIASES.values():
            if len(value) > 1 and value[0] in ("'", '"') and value[0] == value[-1]:
                value = value[1:-1]
            if value:
                os.environ.setdefault(name, value)
