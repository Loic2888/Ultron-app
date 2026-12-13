"""Vérifie que tout est prêt avant les tests à faire à la main (#38, #39, #40).

Usage (depuis la racine du repo) :
    uv run python scripts/preflight_manual_tests.py            # tout, sans réseau
    uv run python scripts/preflight_manual_tests.py --online   # + demande getMe à Telegram

Ne modifie rien. N'affiche jamais le jeton ni l'identifiant : seulement « présent »
ou « absent » et la forme. `--online` envoie le jeton à api.telegram.org (le service
du robot, rien d'autre) ; sans l'option, aucun appel sortant.
"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8010
results: list[tuple[str, str, str]] = []  # (état, sujet, détail)


def report(state: str, subject: str, detail: str = "") -> None:
    results.append((state, subject, detail))
    mark = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}[state]
    print(f"[{mark}] {subject}" + (f" — {detail}" if detail else ""))


def read_env_file() -> dict[str, str]:
    """Lit .env.local comme le lanceur ; les valeurs restent en mémoire."""
    values: dict[str, str] = {}
    path = ROOT / ".env.local"
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip().removeprefix("export ").strip()] = value.strip().strip("'\"")
    return values


def phone_value(env: dict[str, str], suffix: str) -> str:
    for prefix in ("OPENULTRON_PHONE_", "OPENJARVIS_PHONE_"):
        value = (
            os.environ.get(prefix + suffix) or env.get(prefix + suffix) or ""
        ).strip()
        if value:
            return value
    return ""


def check_common() -> None:
    claude = shutil.which("claude")
    if not claude:
        report("fail", "binaire claude", "introuvable dans le PATH")
    else:
        try:
            out = subprocess.run(
                [claude, "--version"], capture_output=True, text=True, timeout=20
            ).stdout.strip()
            report("ok", "binaire claude", out or "présent")
        except (OSError, subprocess.SubprocessError) as exc:
            report("fail", "binaire claude", str(exc))
    index = ROOT / "src/openjarvis/server/static/index.html"
    if index.is_file():
        report("ok", "interface construite", "static/index.html présent")
    else:
        report("fail", "interface construite", "lancer : cd frontend && npm run build")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
            report("ok", f"serveur sur le port {PORT}", f"HTTP {r.status} (déjà lancé)")
    except OSError:
        report(
            "warn", f"serveur sur le port {PORT}", "éteint : `jarvis desktop` le lance"
        )


def check_telegram(online: bool) -> None:
    env = read_env_file()
    token = phone_value(env, "BOT_TOKEN")
    owner = phone_value(env, "OWNER_ID")
    if not token:
        report(
            "fail",
            "#38 jeton du robot",
            "OPENULTRON_PHONE_BOT_TOKEN absent (.env.local)",
        )
    elif not re.fullmatch(r"\d{6,}:[A-Za-z0-9_-]{30,}", token):
        report("fail", "#38 jeton du robot", "présent mais de forme inattendue")
    else:
        report(
            "ok", "#38 jeton du robot", "présent, forme valide (valeur non affichée)"
        )
    if not owner:
        report(
            "fail", "#38 identifiant propriétaire", "OPENULTRON_PHONE_OWNER_ID absent"
        )
    elif not owner.isdigit() or int(owner) <= 0:
        report("fail", "#38 identifiant propriétaire", "doit être un nombre positif")
    else:
        report("ok", "#38 identifiant propriétaire", "présent, nombre positif")
    if not (token and owner):
        return
    journal = Path.home() / ".openjarvis/journal"
    leaked = [
        f.name
        for f in (journal.glob("*") if journal.is_dir() else [])
        if f.is_file() and token in f.read_text(encoding="utf-8", errors="replace")
    ]
    report(
        "fail" if leaked else "ok",
        "#38 jeton absent des journaux",
        f"trouvé dans {', '.join(leaked)}"
        if leaked
        else "aucune trace dans ~/.openjarvis/journal",
    )
    if shutil.which("ffmpeg") is None:
        report(
            "warn", "#38 vocaux", "ffmpeg absent : le décodage des vocaux peut échouer"
        )
    try:
        import faster_whisper  # noqa: F401

        report(
            "ok",
            "#38 vocaux",
            "faster-whisper installé (modèle téléchargé au 1er vocal)",
        )
    except ImportError:
        report(
            "warn", "#38 vocaux", "faster-whisper absent : les vocaux seront refusés"
        )
    if not online:
        report("warn", "#38 Telegram en ligne", "non vérifié (relance avec --online)")
        return
    try:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/getMe", timeout=10
        ) as r:
            data = json.load(r)
        name = data.get("result", {}).get("username", "?")
        report(
            "ok" if data.get("ok") else "fail", "#38 Telegram getMe", f"robot @{name}"
        )
    except Exception as exc:  # noqa: BLE001 - le message ne contient pas le jeton
        report("fail", "#38 Telegram getMe", type(exc).__name__)


def check_windows() -> None:
    cmd = ROOT / "scripts/windows/jarvis.cmd"
    raw = cmd.read_bytes()
    if b"\r\n" in raw and raw.count(b"\n") == raw.count(b"\r\n"):
        report("ok", "#39 jarvis.cmd", "fins de ligne CRLF")
    else:
        report(
            "fail",
            "#39 jarvis.cmd",
            "fins de ligne LF : cmd.exe peut mal lire goto/labels",
        )
    for exe in ("cmd.exe", "powershell.exe", "wsl.exe"):
        report(
            "ok" if shutil.which(exe) else "warn",
            f"#39 {exe} depuis WSL",
            "joignable"
            if shutil.which(exe)
            else "introuvable (interop Windows coupée ?)",
        )
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    declared = re.search(r"^set DISTRO=(\S+)", raw.decode("utf-8", "replace"), re.M)
    if distro and declared and distro != declared.group(1):
        report(
            "fail",
            "#39 nom de la distribution",
            f"WSL={distro} mais jarvis.cmd={declared.group(1)}",
        )
    else:
        report("ok", "#39 nom de la distribution", distro or "non WSL")
    launcher = Path.home() / ".local/bin/jarvis"
    report(
        "ok" if launcher.exists() else "fail",
        "#39 ~/.local/bin/jarvis",
        "présent" if launcher.exists() else "absent : jarvis.cmd l'appelle",
    )


def check_browser() -> None:
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from openjarvis.server import browser_mcp

        st = browser_mcp.status()
    except Exception as exc:  # noqa: BLE001
        report(
            "fail",
            "#40 navigateur headless",
            f"statut illisible : {type(exc).__name__}",
        )
        return
    if st.get("available"):
        report("ok", "#40 Chromium + npx", st.get("chromium") or "disponible")
    else:
        report("fail", "#40 Chromium + npx", st.get("problem") or "indisponible")
    if st.get("enabled"):
        report("ok", "#40 navigateur activé", "Settings : activé")
    else:
        report(
            "warn",
            "#40 navigateur activé",
            "désactivé : l'activer dans Settings avant le test",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--online", action="store_true", help="vérifier le jeton auprès de Telegram"
    )
    args = parser.parse_args()
    print("== Commun ==")
    check_common()
    print("== #38 Telegram ==")
    check_telegram(args.online)
    print("== #39 Windows ==")
    check_windows()
    print("== #40 Navigateur headless ==")
    check_browser()
    fails = sum(1 for s, _, _ in results if s == "fail")
    warns = sum(1 for s, _, _ in results if s == "warn")
    print(f"\n{fails} bloquant(s), {warns} avertissement(s).")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
