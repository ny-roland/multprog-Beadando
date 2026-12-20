"""A teljes rendszer helyi indítása: backend, frontend és karbantartó ellenőrzés.

Használat (aktivált virtuális környezetben, a projekt gyökeréből)::

    python start.py            # backend + frontend + időzített állapotellenőrzés
    python start.py --no-maintenance

Leállítás: Ctrl+C – mindhárom folyamat leáll.

A karbantartó itt csak ellenőriz (``monitor`` --allow-swap nélkül): az indítószkript
önmagában soha nem engedélyez adatbázis-törlést vagy -cserét.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    parser = argparse.ArgumentParser(description="Raktár rendszer indítása")
    parser.add_argument("--no-maintenance", action="store_true", help="karbantartó ellenőrzés nélkül")
    parser.add_argument("--backend-port", default="8000")
    parser.add_argument("--frontend-port", default="8501")
    args = parser.parse_args()

    env = os.environ.copy()
    env.setdefault("BACKEND_URL", f"http://127.0.0.1:{args.backend_port}")
    py = sys.executable
    commands = {
        "backend": [py, "-m", "uvicorn", "backend.main:app", "--port", args.backend_port],
        "frontend": [py, "-m", "streamlit", "run", "frontend/app.py",
                     "--server.port", args.frontend_port, "--server.headless", "true"],
    }
    if not args.no_maintenance:
        if env.get("RENDER_API_KEY") or _dotenv_has("RENDER_API_KEY"):
            commands["maintenance"] = [py, "-m", "maintenance", "monitor"]
        else:
            print("[start] RENDER_API_KEY nincs beállítva – a karbantartó ellenőrzés kimarad.")

    processes: dict[str, subprocess.Popen] = {}
    try:
        for name, cmd in commands.items():
            print(f"[start] {name}: {' '.join(cmd[1:])}")
            processes[name] = subprocess.Popen(cmd, cwd=ROOT, env=env)
            if name == "backend":
                time.sleep(2)
        print(f"[start] Frontend: http://localhost:{args.frontend_port}  |  "
              f"API-dokumentáció: http://localhost:{args.backend_port}/docs  |  Leállítás: Ctrl+C")
        while True:
            for name, proc in processes.items():
                if proc.poll() is not None:
                    print(f"[start] A(z) {name} folyamat leállt (kód: {proc.returncode}), minden leáll.")
                    return proc.returncode or 1
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[start] Leállítás…")
        return 0
    finally:
        for proc in processes.values():
            if proc.poll() is None:
                if os.name == "nt":
                    proc.terminate()
                else:
                    proc.send_signal(signal.SIGINT)
        for proc in processes.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


def _dotenv_has(key: str) -> bool:
    path = os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8") as f:
        return any(line.strip().startswith(f"{key}=") and line.strip() != f"{key}=" for line in f)


if __name__ == "__main__":
    sys.exit(main())
