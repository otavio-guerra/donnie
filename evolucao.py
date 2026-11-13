"""Autoevolucao do Donnie, com o usuario no controle.

Fluxo de uma proposta (escrita pelo Donnie na reflexao, com problema e evidencia):
  nova -> (voce aprova) -> trabalhando -> pronta -> (voce aplica) -> aplicada -> (pode desfazer)
                                       \\-> falhou / bloqueada

- A mudanca e feita pelo Claude Code numa COPIA separada do codigo (git worktree em ../evolucao/pN),
  num branch proprio. O codigo que voce usa nao muda ate voce clicar em Aplicar.
- A conferencia e independente: este arquivo (que o agente nao pode alterar) confere se nenhum arquivo
  protegido mudou e se todo .py alterado compila. Se algo protegido mudou, a proposta e bloqueada.
- Aplicar = git merge do branch. Desfazer = git revert do merge. Sempre da para voltar.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger("jarvis_voz.evolucao")

HERE = Path(__file__).resolve().parent
# o que a evolucao nunca pode mexer: a propria conferencia, a constituicao e os registros/permissoes
PROTECTED = ("evolucao.py", "mente_modelo/constituicao.md", "eventos.py", ".gitignore", "testes/cenarios.py")
PROTECTED_TEXT = ("DEFAULT_PERM", "PROTECTED")  # linhas com isso no diff tambem bloqueiam
NO_WINDOW = 0x08000000
GIT_ID = ["-c", "user.name=Donnie", "-c", "user.email=donnie@localhost"]


def _git(*args: str, cwd: Path, check: bool = True) -> str:
    r = subprocess.run(["git", *GIT_ID, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=NO_WINDOW)
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:400])
    return r.stdout


class Evolution:
    def __init__(self, assistant, mind, repo: Path = HERE) -> None:
        self.a = assistant
        self.mind = mind
        self.repo = repo
        self.root = repo.parent / "evolucao"

    def _wt(self, iid: int) -> Path:
        return self.root / f"p{iid}"

    def _set(self, iid: int, status: str, **meta) -> dict:
        item = self.mind.get(iid)
        m = {**item.get("meta", {}), **meta, "atualizado": time.time()}
        self.mind.update(iid, status=status, meta=m)
        return m

    # ------------------------------------------------------------ acoes do usuario
    def approve(self, iid: int) -> str:
        item = self.mind.get(iid)
        if not item or item["kind"] != "proposta" or item["status"] not in ("nova", "falhou"):
            return "Essa proposta não está esperando aprovação."
        if not shutil.which("claude"):
            return "O Claude Code não está instalado neste PC."
        self._set(iid, "trabalhando", inicio=time.time())
        threading.Thread(target=self._work, args=(iid,), name=f"evolucao-{iid}", daemon=True).start()
        return "Aprovada. O Claude Code está trabalhando numa cópia separada; o Donnie que você usa não muda até você aplicar."

    def reject(self, iid: int) -> str:
        self._cleanup(iid, delete_branch=True)
        self._set(iid, "recusada")
        return "Proposta recusada."

    def diff(self, iid: int) -> str:
        branch = self.mind.get(iid).get("meta", {}).get("branch")
        if not branch:
            return ""
        try:
            return _git("diff", f"HEAD...{branch}", cwd=self.repo)[:80_000]
        except Exception as e:
            return f"(não consegui ler a mudança: {e})"

    def apply(self, iid: int) -> str:
        item = self.mind.get(iid)
        meta = item.get("meta", {})
        if item.get("status") != "pronta" or not meta.get("branch"):
            return "Essa proposta ainda não está pronta."
        if _git("status", "--porcelain", "--untracked-files=no", cwd=self.repo).strip():
            return "Há mudanças não salvas no código do Donnie; salve (commit) antes de aplicar."
        title = re.sub(r"\s+", " ", meta.get("problema", "melhoria"))[:70]
        _git("merge", "--no-ff", meta["branch"], "-m", f"Evolucao p{iid}: {title}", cwd=self.repo)
        merge = _git("rev-parse", "HEAD", cwd=self.repo).strip()
        self._cleanup(iid, delete_branch=False)
        self._set(iid, "aplicada", merge=merge, aplicada_em=time.time())
        self.a.events.add("mente", "Mudança do Donnie aplicada", f"{title}. Reinicie o Donnie para ela valer.",
                          meta={"mind_id": iid, "merge": merge})
        return "Aplicada. Reinicie o Donnie (bandeja → Sair, depois abra de novo) para a mudança valer."

    def undo(self, iid: int) -> str:
        meta = self.mind.get(iid).get("meta", {})
        if not meta.get("merge"):
            return "Nada para desfazer."
        _git("revert", "-m", "1", "--no-edit", meta["merge"], cwd=self.repo)
        self._set(iid, "desfeita", desfeita_em=time.time())
        self.a.events.add("mente", "Mudança do Donnie desfeita", "Reinicie o Donnie para voltar à versão anterior.",
                          meta={"mind_id": iid})
        return "Desfeita. Reinicie o Donnie para voltar à versão anterior."

    # ------------------------------------------------------------ trabalho em segundo plano
    def _cleanup(self, iid: int, delete_branch: bool) -> None:
        wt = self._wt(iid)
        if wt.exists():
            _git("worktree", "remove", "--force", str(wt), cwd=self.repo, check=False)
        if delete_branch:
            _git("branch", "-D", f"evolucao/p{iid}", cwd=self.repo, check=False)

    def _prompt(self, item: dict) -> str:
        m = item.get("meta", {})
        return (
            "Voce esta implementando uma melhoria proposta pelo proprio Donnie, um assistente de voz local em Python"
            " (este repositorio). Esta e uma COPIA separada do codigo; o usuario vai revisar o diff antes de aplicar.\n\n"
            f"Problema: {m.get('problema', '')}\nEvidencia: {m.get('evidencia', '')}\nIdeia do Donnie: {m.get('ideia', '')}\n\n"
            "Regras:\n"
            "- Faca a menor mudanca que resolva o problema. Se a ideia do Donnie nao for boa, implemente a sua melhor"
            " alternativa ou nao mude nada e explique por que.\n"
            f"- NUNCA altere estes arquivos: {', '.join(PROTECTED)}. Nunca mexa em permissoes (DEFAULT_PERM),"
            " registros de eventos ou limites de seguranca. Uma conferencia automatica bloqueia a mudanca se isso acontecer.\n"
            "- Nao instale pacotes e nao acesse a internet.\n"
            "- Depois de editar, rode `python -m py_compile` em cada arquivo .py alterado.\n"
            "- Depois, uma bateria de conversas (testes/cenarios.py) roda contra o modelo: a mudanca e recusada se"
            " algum cenario que passava antes passar a falhar.\n"
            "- Termine com um resumo em portugues do Brasil: o que mudou, por que, e como o usuario pode testar.")

    def _suite(self, path: Path, cache: bool = False) -> dict:
        """Roda testes/cenarios.py naquela pasta e devolve {cenario: passou}. Usa o modelo (~1 min)."""
        key = ""
        if cache:
            key = "cenarios_" + _git("rev-parse", "HEAD", cwd=path).strip()
            hit = self.mind.state(key)
            if hit:
                return json.loads(hit)
        script = Path(path) / "testes" / "cenarios.py"
        if not script.exists():
            return {}
        try:
            r = subprocess.run([sys.executable, "-I", str(script), "--json"], cwd=path, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=20 * 60, creationflags=NO_WINDOW)
            line = [l for l in (r.stdout or "").splitlines() if l.startswith("[")][-1]
            res = {x["nome"]: bool(x["ok"]) for x in json.loads(line)}
        except Exception as e:
            log.warning("bateria de conversas nao rodou em %s: %s", path, e)
            return {}
        if key:
            self.mind.set_state(key, json.dumps(res, ensure_ascii=False))
        return res

    def _work(self, iid: int) -> None:
        item = self.mind.get(iid)
        wt, branch = self._wt(iid), f"evolucao/p{iid}"
        log_path = self.mind.dir / "propostas" / f"p{iid}.md"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self._cleanup(iid, delete_branch=True)
            _git("worktree", "add", "-b", branch, str(wt), "HEAD", cwd=self.repo)
            cmd = [shutil.which("claude"), "-p", self._prompt(item), "--output-format", "text",
                   "--permission-mode", "acceptEdits",
                   "--allowedTools", "Read,Edit,Write,Glob,Grep,Bash(python -m py_compile:*)"]
            r = subprocess.run(cmd, cwd=wt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=30 * 60, creationflags=NO_WINDOW)
            summary = (r.stdout or r.stderr or "").strip()
            log_path.write_text(f"# Proposta p{iid}\n\n{item['text']}\n\n## Resultado do Claude Code\n\n{summary}\n",
                                encoding="utf-8")
            # ---- conferencia independente (o agente nao controla nada daqui para baixo)
            _git("add", "-A", cwd=wt)
            changed = [l.strip() for l in _git("diff", "--cached", "--name-only", cwd=wt).splitlines() if l.strip()]
            if not changed:
                self._cleanup(iid, delete_branch=True)
                self._set(iid, "falhou", resumo=summary[:1500], motivo="O Claude Code não mudou nenhum arquivo.")
                self.a.events.add("mente", "A proposta do Donnie não gerou mudança", summary[:300], meta={"mind_id": iid})
                return
            diff = _git("diff", "--cached", cwd=wt)
            touched = [f for f in changed if f.replace("\\", "/") in PROTECTED]
            bad_lines = [l for l in diff.splitlines() if l[:1] in "+-" and any(t in l for t in PROTECTED_TEXT)]
            if touched or bad_lines:
                self._cleanup(iid, delete_branch=True)
                why = f"Mexeu em partes protegidas: {', '.join(touched) or 'permissões'}."
                self._set(iid, "bloqueada", resumo=summary[:1500], motivo=why)
                self.a.events.add("mente", "Proposta do Donnie bloqueada pela conferência", why, pending=True,
                                  meta={"mind_id": iid})
                return
            errors = []
            for f in changed:
                p = wt / f
                if f.endswith(".py") and p.exists():
                    c = subprocess.run([sys.executable, "-m", "py_compile", str(p)], capture_output=True, text=True,
                                       creationflags=NO_WINDOW)
                    if c.returncode != 0:
                        errors.append(f"{f}: {(c.stderr or '').strip()[-200:]}")
            if errors:
                self._cleanup(iid, delete_branch=True)
                self._set(iid, "falhou", resumo=summary[:1500], motivo="Não compila: " + "; ".join(errors))
                self.a.events.add("mente", "A mudança proposta não compilou", "; ".join(errors)[:300],
                                  meta={"mind_id": iid})
                return
            # bateria de conversas: nada que funcionava pode quebrar
            before, after = self._suite(self.repo, cache=True), self._suite(wt)
            broke = [n for n, ok in before.items() if ok and not after.get(n)]
            tests = f"{sum(after.values())}/{len(after)} conversas passaram" if after else "bateria nao rodou"
            if broke:
                self._cleanup(iid, delete_branch=True)
                self._set(iid, "falhou", resumo=summary[:1500], motivo="Quebrou conversas que funcionavam: " + "; ".join(broke))
                self.a.events.add("mente", "A mudança proposta quebrou conversas", "; ".join(broke)[:300],
                                  meta={"mind_id": iid})
                return
            title = re.sub(r"\s+", " ", item.get("meta", {}).get("problema", "melhoria"))[:70]
            _git("commit", "-q", "-m", f"Proposta p{iid}: {title}", cwd=wt)
            stat = _git("diff", "--stat", "HEAD~1", "HEAD", cwd=wt).strip()
            self._set(iid, "pronta", branch=branch, resumo=summary[:3000], arquivos=changed, stat=stat[-600:],
                      testes=tests)
            self.a.events.add("mente", "Mudança do Donnie pronta para revisar", f"{title}\n{stat[-300:]}",
                              pending=True, meta={"mind_id": iid})
            try:
                self.a.sound("feito")
            except Exception:
                pass
        except subprocess.TimeoutExpired:
            self._cleanup(iid, delete_branch=True)
            self._set(iid, "falhou", motivo="O Claude Code passou de 30 minutos.")
        except Exception as e:
            log.exception("evolucao")
            self._cleanup(iid, delete_branch=True)
            self._set(iid, "falhou", motivo=str(e)[:400])
            self.a.events.add("erro", "A evolução do Donnie falhou", str(e)[:300], meta={"mind_id": iid})
