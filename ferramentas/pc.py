"""Arquivos do PC, energia (bloquear, desligar) e comandos."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class PcMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

    # ------------------------------------------------ arquivos do PC
    def _do_arquivos(self, busca: str = "", tipo: str = "", quando: str = "", abrir: bool = False) -> str:
        import arquivos

        tipo = "" if tipo == "qualquer" else _norm(str(tipo or ""))
        abrir = abrir is True or _norm(str(abrir)) in ("true", "sim", "1") or bool(re.search(r"\babr(e|a|ir)\b", _norm(busca)))
        e = arquivos.entender(busca)
        named_folder = tipo == "pasta" or re.search(r"\b(pasta|downloads?|area de trabalho|desktop)\b", _norm(busca))
        if named_folder and not (e["palavras"] or e["tipo"] or e["quando"] or tipo in arquivos.TIPOS):
            label = e["pasta"] or "Downloads"  # "abre a pasta Downloads"
            path = next((p for lb, p in arquivos.pastas() if lb == label), None)
            if not path:
                return f"NAO ACHEI a pasta {label} neste PC."
            if abrir or tipo == "pasta":
                os.startfile(str(path))
                self.a.events.add("acao", f"Abri a pasta {label}", str(path))
                return f"Abri a pasta {label}."
        found = arquivos.buscar(busca, "" if tipo == "pasta" else tipo, quando)
        what = " ".join(x for x in (tipo if tipo in arquivos.TIPOS else e["tipo"], quando or e["quando"],
                                     " ".join(e["palavras"])) if x) or "recente"
        if not found:
            return (f"NAO ACHEI nenhum arquivo ({what}) em Downloads, Documentos, Area de Trabalho, Imagens, Videos,"
                    " Musicas nem nos recentes. Diga isso ao usuario e pergunte o nome do arquivo ou quando ele salvou.")
        lines = [f"- {f['nome']} ({f['pasta']}, {arquivos.quando_falado(f['data'])})" for f in found[:5]]
        if not abrir:
            return (f"ARQUIVOS ACHADOS ({what}), o mais provavel primeiro:\n" + "\n".join(lines)
                    + "\nDiga ao usuario o nome do primeiro (e onde esta) e pergunte se quer abrir.")
        top = found[0]
        if arquivos.perigoso(top["nome"]):
            return (f"ACHEI {top['nome']} ({top['pasta']}), mas e um programa ou instalador: por seguranca nao abro"
                    " isso sozinho. Diga ao usuario onde ele esta para ele abrir se confiar no arquivo.")
        os.startfile(top["caminho"])
        self.a.events.add("acao", f"Abri o arquivo {top['nome']}", top["caminho"], meta={"path": top["caminho"]})
        others = ("\nOutros parecidos (se ele disser que nao era esse):\n" + "\n".join(lines[1:])) if len(lines) > 1 else ""
        return (f"Abri {top['nome']} ({top['pasta']}, {arquivos.quando_falado(top['data'])}). Diga ao usuario o nome"
                f" do arquivo que abriu.{others}")

    def _do_energia(self, acao: str) -> str:
        cmds = {"bloquear": ["rundll32.exe", "user32.dll,LockWorkStation"],
                "suspender": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                "reiniciar": ["shutdown", "/r", "/t", "15", "/c", "Donnie: reiniciando em 15 segundos"],
                "desligar": ["shutdown", "/s", "/t", "15", "/c", "Donnie: desligando em 15 segundos"]}
        if acao not in cmds:
            return "Não sei fazer isso."
        self.a.events.add("acao", f"Energia: {acao}")
        subprocess.Popen(cmds[acao], creationflags=0x08000000)
        return {"bloquear": "Tela bloqueada.", "suspender": "Suspendendo.",
                "reiniciar": "Reinicio em 15 segundos. Diga 'cancela' ou rode shutdown /a para cancelar.",
                "desligar": "Desligo em 15 segundos. Rode shutdown /a para cancelar."}[acao]

    # ------------------------------------------------ comandos
    def _do_executar_comando(self, comando: str) -> str:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", comando], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=0x08000000,
                           cwd=str(HOME))
        out = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        self.a.events.add("acao" if r.returncode == 0 else "erro", f"Comando: {comando[:80]}",
                          (out or err)[:400] or "(sem saída)")
        text = out[:1500] or "(o comando não mostrou nada)"
        if r.returncode != 0:
            text = f"ERRO ({r.returncode}): {(err or out)[:1200]}"
        return text
