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
        return "Anotado." if tipo == "nota" else "Tarefa criada."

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
