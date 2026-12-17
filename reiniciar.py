"""Reinicia o Donnie com seguranca: pede para parar, espera sair, liga UMA copia e confere.

Uso: python reiniciar.py            (falha com codigo 1 se algo der errado; nunca mata processos a forca)
     python reiniciar.py --se-ocioso  (so reinicia se o usuario estiver longe do PC ha 10+ min)
"""

from __future__ import annotations

import csv
import io
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def donnie_pids() -> list[int]:
    out = subprocess.run(["tasklist", "/v", "/fo", "csv", "/fi", "IMAGENAME eq python.exe"],
                         capture_output=True, text=True, errors="replace").stdout
    rows = list(csv.reader(io.StringIO(out)))
    return [int(r[1]) for r in rows[1:] if len(r) > 8 and r[-1].strip() == "Donnie"]


def idle_seconds() -> float:
    sys.path.insert(0, str(HERE / "src"))
    import bomdia

    return bomdia.user_idle_seconds()


def main() -> int:
    if "--se-ocioso" in sys.argv and idle_seconds() < 600:
        print("usuario no PC: nao reiniciei (as mudancas entram no proximo inicio)")
        return 0
    before = donnie_pids()
    if before:
        (HERE / "PARAR").touch()
        for _ in range(60):
            time.sleep(1)
            if not donnie_pids():
                break
        else:
            print("ERRO: o Donnie nao parou em 60 s; nao liguei outro")
            return 1
        time.sleep(2)
    (HERE / "PARAR").unlink(missing_ok=True)
    subprocess.Popen(["wscript", str(HERE / "Iniciar_Jarvis.vbs")])
    for _ in range(90):
        time.sleep(2)
        pids = donnie_pids()
        if pids:
            time.sleep(6)
            pids = donnie_pids()
            print(f"ok: Donnie rodando ({len(pids)} copia(s): {pids})")
            return 0 if len(pids) == 1 else 1
    print("ERRO: o Donnie nao voltou em 3 min; veja jarvis_voz.log")
    return 1


if __name__ == "__main__":
    sys.exit(main())
