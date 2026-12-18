"""Notas, tarefas e listas."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class NotasMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

    # ------------------------------------------------ notas e tarefas
    def notes_dir(self) -> Path:
        d = Path(self.settings.get("notes_dir") or (self.base / "notas"))
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _do_anotar(self, texto: str, tipo: str = "nota") -> str:
        d = self.notes_dir()
        stamp = time.strftime("%d/%m %H:%M")
        if tipo == "tarefa":
            f = d / "Tarefas.md"
            line = f"- [ ] {texto} ({stamp})\n"
            if not f.exists():
                line = "# Tarefas\n\n" + line
            self.a.events.add("tarefa", texto, "Anotada por voz.", pending=True, source="nota", meta={"path": str(f)})
        else:
            f = d / "Caixa de entrada.md"
            line = f"- {texto} ({stamp})\n"
            if not f.exists():
                line = "# Caixa de entrada\n\n" + line
            self.a.events.add("acao", f"Nota: {texto}", f"Salva em {f.name}.", meta={"path": str(f)})
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(line)
        if tipo == "nota" and self.settings.get("notas_no_vault", True):
            try:
                import cofre

                cofre.inbox_voice_note(texto, self.settings.get("vault", ""))
            except Exception:
                log.exception("nota no cofre")  # a nota ja esta salva na caixa de entrada local
        return "Anotado." if tipo == "nota" else "Tarefa criada."

    def _do_consultar_notas(self, busca: str) -> str:
        """Procura no Segundo Cerebro (so leitura) e devolve o que achou para o Donnie responder."""
        import cofre

        vault = self.settings.get("vault", "")
        if not cofre.find_vault(vault):
            return "NAO ACHEI o cofre do Obsidian neste PC. Diga isso ao usuario."
        hits = cofre.search(busca, vault, 3)
        if not hits:
            return f"NAO ACHEI nada sobre \u201c{busca}\u201d nas notas. Diga isso ao usuario; nao invente."
        top = cofre.note(hits[0]["id"], vault)
        lines = [f"- {h['title']} ({h['group']}): {h['snip']}" for h in hits]
        return ("NOTAS ACHADAS (do Segundo Cerebro do usuario, so leitura):\n" + "\n".join(lines)
                + f"\n\nTEXTO DA PRIMEIRA ({hits[0]['title']}):\n{top.get('text', '')[:900]}"
                + "\nResponda so com o que esta nas notas, em poucas frases, dizendo de qual nota veio.")

    def _do_lista(self, acao: str = "ver", itens: str = "", nome: str = "compras") -> str:
        """Lista de compras/tarefas/outra em Markdown na pasta de notas (listas.py)."""
        import listas

        out, mudou = listas.executar(self.notes_dir(), acao, itens, nome or "compras")
        f = listas.arquivo(self.notes_dir(), nome or "compras")
        if mudou:
            dito = listas.falado(nome or "compras")
            acao_n = listas.fold(acao or "")
            if acao_n.startswith("adic") and f.name == "Tarefas.md":
                for t in mudou:  # tarefa nova aparece no Feed como a do anotar
                    self.a.events.add("tarefa", t, "Anotada por voz.", pending=True, source="nota", meta={"path": str(f)})
            else:
                sinal = "+" if acao_n.startswith("adic") else "-"
                self.a.events.add("acao", f"{dito[:1].upper() + dito[1:]}: {sinal} {', '.join(mudou)[:200]}",
                                  f"Em {f.name}.", meta={"path": str(f)})
        return out
