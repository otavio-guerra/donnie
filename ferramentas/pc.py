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

    # ------------------------------------------------ area de transferencia (so comandos exatos, sem IA)
    @staticmethod
    def _copiar(texto: str) -> bool:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "[Console]::InputEncoding=[Text.Encoding]::UTF8; Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
                           input=texto, text=True, encoding="utf-8", capture_output=True, timeout=10,
                           creationflags=0x08000000)
        return r.returncode == 0

    def _do_copiar_texto(self, nome: str) -> str:
        """'copia meu pix': textos que o usuario cadastrou em Ajustes (uma linha 'nome: texto' por item)."""
        import difflib

        from acoes_base import _norm

        itens = {}
        for linha in str(self.a.settings.get("textos") or "").splitlines():
            k, sep, v = linha.partition(":")
            if sep and k.strip() and v.strip():
                itens[_norm(k)] = (k.strip(), v.strip())
        chave = _norm(nome)
        achou = chave if chave in itens else next(iter(difflib.get_close_matches(chave, list(itens), 1, 0.6)), None)
        if not achou:
            return f"Você não cadastrou “{nome}”. Cadastre em Ajustes, Textos prontos, no formato “{nome}: texto”."
        nome_dito, texto = itens[achou]
        if not self._copiar(texto):
            return "Não consegui copiar agora."
        self.a.events.add("acao", f"Copiado: {achou}")
        return f"Copiei: {nome_dito}. É só colar."

    def _do_criar_tarefa(self, texto: str) -> str:
        import painel_tarefas

        t = painel_tarefas.compartilhada().add(texto)
        if not t:
            return "Não entendi qual é a tarefa."
        self.a.events.add("acao", f"Tarefa: {t['texto']}", source="tarefa")
        quando = ""
        if t.get("dia"):
            quando = " para " + ("hoje" if t["dia"] == dt.date.today().isoformat() else dt.date.fromisoformat(t["dia"]).strftime("%d/%m"))
            quando += f" às {t['hora']}" if t.get("hora") else ""
        return f"Anotei a tarefa: {t['texto']}{quando}."

    def _do_gerir_tarefa(self, acao: str, texto: str = "") -> str:
        import painel_tarefas

        tr = painel_tarefas.compartilhada()
        if acao == "limpar":
            n = sum(1 for t in tr.lista() if t["feita"])
            tr.limpar_feitas()
            return f"Apaguei {n} tarefa{'s' if n != 1 else ''} feita{'s' if n != 1 else ''}. As abertas ficaram." if n else "Não tem tarefa feita para limpar."
        achadas = tr.buscar(texto)
        if not achadas:
            return f"Não achei uma tarefa aberta com “{texto}”."
        if len(achadas) > 1:
            return "Achei " + str(len(achadas)) + " tarefas parecidas: " + "; ".join(t["texto"] for t in achadas[:3]) + ". Diga mais da tarefa."
        t = achadas[0]
        if acao == "concluir":
            tr.alternar(t["id"])
            self.a.events.add("acao", f"Tarefa feita: {t['texto']}", source="tarefa")
            return f"Marquei como feita: {t['texto']}."
        tr.apagar(t["id"])
        self.a.events.add("acao", f"Tarefa apagada: {t['texto']}", source="tarefa")
        return f"Apaguei a tarefa: {t['texto']}."

    def _do_gerar_senha(self, tamanho: float | None = None) -> str:
        import secrets
        import string

        n = max(8, min(64, round(tamanho or 16)))
        abc = string.ascii_letters + string.digits + "!@#$%&*-_+=?"
        while True:  # garante letra maiuscula, minuscula, numero e simbolo
            senha = "".join(secrets.choice(abc) for _ in range(n))
            if (any(c.islower() for c in senha) and any(c.isupper() for c in senha)
                    and any(c.isdigit() for c in senha) and any(not c.isalnum() for c in senha)):
                break
        ok = self._copiar(senha)
        del senha  # nunca vai para fala, log ou historico
        self.a.events.add("acao", f"Senha de {n} caracteres copiada" if ok else "Senha: falhou ao copiar")
        return f"Copiei uma senha forte de {n} caracteres. É só colar." if ok else "Não consegui copiar a senha."

    def _do_energia(self, acao: str, em_minutos: float | None = None) -> str:
        if acao == "cancelar":  # cancela desligar/reiniciar agendado (o proprio Windows guarda o agendamento)
            r = subprocess.run(["shutdown", "/a"], capture_output=True, creationflags=0x08000000)
            self.a.events.add("acao", "Energia: cancelado" if r.returncode == 0 else "Energia: nada para cancelar")
            return "Cancelado: o PC não vai mais desligar." if r.returncode == 0 else "Não tinha nada agendado para desligar."
        mins = float(em_minutos or 0)
        if mins and acao == "suspender":
            return "Suspender com hora marcada eu ainda não faço; posso desligar ou reiniciar daqui a um tempo."
        secs = max(15, round(mins * 60))
        quando = "15 segundos" if secs == 15 else _tempo_falado(secs)
        verbo = {"reiniciar": "reiniciando", "desligar": "desligando"}.get(acao, "")
        cmds = {"bloquear": ["rundll32.exe", "user32.dll,LockWorkStation"],
                "suspender": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                "reiniciar": ["shutdown", "/r", "/t", str(secs), "/c", f"Donnie: {verbo} em {quando}"],
                "desligar": ["shutdown", "/s", "/t", str(secs), "/c", f"Donnie: {verbo} em {quando}"]}
        if acao not in cmds:
            return "Não sei fazer isso."
        self.a.events.add("acao", f"Energia: {acao}" + (f" em {quando}" if secs > 15 else ""))
        subprocess.Popen(cmds[acao], creationflags=0x08000000)
        return {"bloquear": "Tela bloqueada.", "suspender": "Suspendendo.",
                "reiniciar": f"Reinicio em {quando}. Se mudar de ideia, diga 'cancela o desligamento'.",
                "desligar": f"Desligo em {quando}. Se mudar de ideia, diga 'cancela o desligamento'."}[acao]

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


def _tempo_falado(secs: int) -> str:
    """5400 -> '1 hora e 30 minutos'."""
    h, m = divmod(round(secs / 60), 60)
    partes = ([f"{h} hora" + ("s" if h > 1 else "")] if h else []) + ([f"{m} minuto" + ("s" if m > 1 else "")] if m else [])
    return " e ".join(partes) or "menos de um minuto"
