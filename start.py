"""A teljes rendszer indítása egy paranccsal: backend, frontend és karbantartó ellenőrzés.

Használat (aktivált virtuális környezetben, a projekt gyökeréből)::

    python start.py              # backend + frontend + időzített állapotellenőrzés
    python start.py --no-maintenance   # karbantartó ellenőrzés nélkül

Leállítás: Ctrl+C – mindhárom folyamat leáll.

A karbantartó program itt CSAK ellenőrző módban indul (``--allow-swap`` nélkül):
az indítószkript önmagában soha nem engedélyez adatbázis-törlést vagy -cserét.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time

PY = sys.executable


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-maintenance", action="store_true")
    parser.add_argument("--backend-port", default="8000")
    parser.add_argument("--frontend-port", default="8501")
    args = parser.parse_args()

    env = os.environ.copy()
    env.setdefault("BACKEND_URL", f"http://localhost:{args.backend_port}")
    commands = {
        "backend": [PY, "-m", "uvicorn", "backend.main:app", "--port", args.backend_port],
        "frontend": [PY, "-m", "streamlit", "run", "frontend/app.py",
                     "--server.port", args.frontend_port, "--server.headless", "true"],
    }
    if not args.no_maintenance:
        if env.get("RENDER_API_KEY") or os.path.exists(".env"):
            commands["karbantartó"] = [PY, "-m", "maintenance", "scheduler"]
        else:
            print("[start] Nincs Render-beállítás (.env), a karbantartó ellenőrzés kimarad.")

    procs: dict[str, subprocess.Popen] = {}
    try:
        subprocess.run([PY, "-m", "scripts.init_db"], check=True, env=env)
        for name, cmd in commands.items():
            procs[name] = subprocess.Popen(cmd, env=env)
            print(f"[start] {name} elindult (pid={procs[name].pid})")
        print(f"[start] Felület: http://localhost:{args.frontend_port}  |  "
              f"API-dokumentáció: http://localhost:{args.backend_port}/docs  |  Leállítás: Ctrl+C")
        while True:
            for name, proc in procs.items():
                if proc.poll() is not None:
                    print(f"[start] {name} leállt (kód: {proc.returncode}), a többit is leállítom.")
                    return proc.returncode or 1
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[start] Leállítás…")
        return 0
    finally:
        for name, proc in procs.items():
            if proc.poll() is None:
                if os.name == "nt":
                    proc.terminate()
                else:
                    proc.send_signal(signal.SIGINT)
        for proc in procs.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    sys.exit(main())
