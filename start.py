import subprocess
import sys
import time


def main() -> None:
    folyamatok = []
    try:
        backend = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"]
        )
        folyamatok.append(backend)
        time.sleep(2)

        frontend = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                "frontend/app.py",
                "--server.port",
                "8501",
                "--server.headless",
                "true",
            ]
        )
        folyamatok.append(frontend)

        subprocess.run([sys.executable, "-m", "karbantarto.vezerlo"], check=False)

        print("Backend: http://127.0.0.1:8000 | Frontend: http://127.0.0.1:8501")
        print("Leállítás: Ctrl+C")
        while all(p.poll() is None for p in folyamatok):
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nLeállítás...")
    finally:
        for p in folyamatok:
            if p.poll() is None:
                p.terminate()
        for p in folyamatok:
            p.wait(timeout=5)


if __name__ == "__main__":
    main()
