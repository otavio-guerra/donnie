"""Mandar tarefas para agentes (Claude Code, Codex)."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class DelegarMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

    # ------------------------------------------------ delegar para agentes
    def _do_delegar(self, tarefa: str, agente: str = "claude", projeto: str = "") -> str:
        agente = agente if agente in AGENT_NAME else "claude"
        cwd = None
        if projeto:
            name = _best(projeto, list(self.projects()), cutoff=0.7)
            if not name:
                return f"Não achei o projeto {projeto} nas suas pastas de trabalho."
            cwd, projeto = self.projects()[name], name
        cwd = cwd or str(self.base)
        exe = shutil.which("claude" if agente == "claude" else "codex")
        if not exe:
            return f"O {AGENT_NAME[agente]} não está instalado neste PC."
        edits = bool(self.settings.get("delegate_edits", False))
        review = None
        if edits:
            # o agente nunca mexe na sua pasta: trabalha numa copia (git worktree) e voce revisa antes de aplicar
            review = self.a.reviews.prepare(cwd, projeto, AGENT_NAME[agente], tarefa)
            if review is None:
                edits = False  # sem git nao ha como mostrar o que mudou nem desfazer: so leitura
                self._no_git = projeto or cwd
            else:
                cwd = review["worktree"]
        out_dir = self.base / "agentes"
        out_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", _norm(tarefa))[:40].strip("-") or "tarefa"
        out = out_dir / f"{time.strftime('%Y-%m-%d_%H%M')}_{agente}_{slug}.md"
        prompt = (f"{tarefa}\n\nResponda em portugues do Brasil, de forma objetiva. "
                  + ("Voce pode editar arquivos se for necessario (esta e uma copia do projeto; o usuario revisa o"
                     " diff antes de aplicar). Nao faca commit nem troque de branch. Termine com um resumo do que"
                     " mudou e de como testar." if edits else
                     "Nao altere nenhum arquivo: apenas analise e relate o que encontrou e o que recomenda."))
        if agente == "claude":
            cmd = [exe, "-p", prompt, "--output-format", "text"] + (["--permission-mode", "acceptEdits"] if edits else [])
        else:
            cmd = [exe, "exec", "-s", "workspace-write" if edits else "read-only", "-C", cwd, "--skip-git-repo-check",
                   "-o", str(out), prompt]
        label = f"{AGENT_NAME[agente]}{' em ' + projeto if projeto else ''}"
        eid = self.a.events.add("acao", f"Pedi para o {label}: {tarefa}",
                                "Rodando em segundo plano" + ("" if edits else ", só leitura") + ".",
                                meta={"agent": agente, "cwd": cwd})
        rid = review["id"] if review else None
        threading.Thread(target=self._run_agent, args=(cmd, cwd, out, label, tarefa, agente, eid, rid),
                         name=f"agente-{agente}", daemon=True).start()
        if review:
            return (f"Pedi para o {label}. Ele vai trabalhar numa cópia do projeto; quando terminar, você revisa"
                    " e aplica pelo app." + (" " + review["note"] if review["note"] else ""))
        if getattr(self, "_no_git", None):
            self._no_git = None
            if self.settings.get("delegate_edits", False):
                return (f"Pedi para o {label}, mas só para analisar: esse projeto não usa git, então eu não teria"
                        " como te mostrar o que mudou nem desfazer. Te aviso quando terminar.")
        return f"Pedi para o {label}. Te aviso quando terminar."

    def _run_agent(self, cmd, cwd, out: Path, label, tarefa, agente, eid, rid=None) -> None:
        t0 = time.time()
        try:
            r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=30 * 60, creationflags=0x08000000)
            text = r.stdout.strip() if agente == "claude" else (out.read_text(encoding="utf-8") if out.exists() else r.stdout)
            if agente == "claude" or not out.exists():
                out.write_text(f"# {label}: {tarefa}\n\n{text or r.stderr}\n", encoding="utf-8")
            ok = r.returncode == 0 and bool(text.strip())
            secs = time.time() - t0
            took = f"{round(secs)} s" if secs < 90 else f"{round(secs / 60)} min"
            first = re.sub(r"\s+", " ", re.sub(r"[#*`>_-]", " ", text or r.stderr or ""))[:280]
            spoken = f"O {label} terminou: {_task(tarefa)}. O resultado está no Feed."
            title = f"{label} {'terminou' if ok else 'não conseguiu'}: {_task(tarefa)}"
            if rid:
                ch = self.a.reviews.finish(rid, text or r.stderr or "", ok)
                n = len(ch.get("files") or [])
                if ch.get("status", "").startswith("pronta"):
                    title = f"{label} mudou {n} arquivo{'s' if n != 1 else ''} (falta você revisar): {_task(tarefa)}"
                    spoken = (f"O {label} terminou: {_task(tarefa)}. Mudou {n} arquivo{'s' if n != 1 else ''} numa"
                              " cópia do projeto; revise no app, em Agentes, para aplicar.")
                    ok = True
                elif ch.get("status") == "sem_mudanca":
                    title = f"{label} terminou sem mudar nada: {_task(tarefa)}"
                    spoken = f"O {label} terminou, mas não mudou nenhum arquivo. O relatório está no Feed."
            self.a.events.add("acao" if ok else "erro", title,
                              first + (f" ({took})" if ok else ""), pending=True, source="agente",
                              meta={"path": str(out), "review": rid})
            self.a.sound("feito" if ok else "erro")
            toast(f"{label} {'terminou' if ok else 'falhou'}", tarefa)
            if ok and self.a.mode == "normal" and not self.a.settings.get("muted"):
                self.a.say_async(spoken)
        except subprocess.TimeoutExpired:
            if rid:
                self.a.reviews.finish(rid, "Passou de 30 minutos e foi parado.", False)
            self.a.events.add("erro", f"{label} passou de 30 minutos e foi parado", tarefa, pending=True)
        except Exception as e:
            log.exception("agente")
            if rid:
                self.a.reviews.finish(rid, str(e), False)
            self.a.events.add("erro", f"Não consegui rodar o {label}", str(e), pending=True)
