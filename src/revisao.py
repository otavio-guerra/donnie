"""Mudancas dos agentes (Claude Code / Codex) passam por revisao antes de entrar no seu projeto.

Quando voce pede para um agente MUDAR algo num projeto que usa git:
  1. o Donnie cria uma copia separada do projeto (git worktree) num branch proprio;
  2. o agente trabalha nessa copia, nunca na pasta que voce usa;
  3. no fim, o que mudou vira um commit no branch e aparece para voce revisar (app > Agentes e MCP);
  4. Aplicar = git merge na sua pasta. Descartar = apaga a copia e o branch. Desfazer = git revert.
Projeto sem git: o agente roda so leitura (nao ha como mostrar o que mudou nem desfazer).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("jarvis_voz.revisao")

NO_WINDOW = 0x08000000
GIT_ID = ["-c", "user.name=Donnie", "-c", "user.email=donnie@localhost"]


def git(*args: str, cwd, check: bool = True) -> str:
    r = subprocess.run(["git", *GIT_ID, *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=NO_WINDOW)
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:400])
    return r.stdout


def repo_root(path) -> Path | None:
    try:
        out = git("rev-parse", "--show-toplevel", cwd=path).strip()
        return Path(out) if out else None
    except Exception:
        return None


class Reviews:
    def __init__(self, db_path: Path, base: Path) -> None:
        self.db_path = db_path
        self.root = base / "agentes" / "copias"
        with self._db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS agent_changes (
                id INTEGER PRIMARY KEY, ts REAL, project TEXT, repo TEXT, branch TEXT, worktree TEXT, agent TEXT,
                task TEXT, status TEXT, stat TEXT DEFAULT '', summary TEXT DEFAULT '', merge TEXT DEFAULT '',
                note TEXT DEFAULT '', files TEXT DEFAULT '[]')""")

    @contextmanager
    def _db(self):
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def get(self, cid: int) -> dict:
        with self._db() as c:
            r = c.execute("SELECT * FROM agent_changes WHERE id=?", (cid,)).fetchone()
        if not r:
            return {}
        d = dict(r)
        d["files"] = json.loads(d.get("files") or "[]")
        return d

    def list(self, limit: int = 30) -> list[dict]:
        with self._db() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM agent_changes ORDER BY ts DESC LIMIT ?", (limit,))]
        return [self.get(i) for i in ids]

    def _set(self, cid: int, **fields) -> None:
        if "files" in fields:
            fields["files"] = json.dumps(fields["files"], ensure_ascii=False)
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._db() as c:
            c.execute(f"UPDATE agent_changes SET {cols} WHERE id=?", (*fields.values(), cid))

    # ------------------------------------------------------------ antes do agente
    def prepare(self, project_dir: str, project: str, agent: str, task: str) -> dict | None:
        """Cria a copia separada. Devolve {id, worktree, note} ou None se o projeto nao usa git."""
        repo = repo_root(project_dir)
        if repo is None or not git("rev-parse", "--verify", "HEAD", cwd=repo, check=False).strip():
            return None  # sem git (ou sem nenhum commit ainda): nao da para revisar nem desfazer
        with self._db() as c:
            cid = c.execute("INSERT INTO agent_changes(ts, project, repo, agent, task, status) VALUES (?,?,?,?,?,?)",
                            (time.time(), project or repo.name, str(repo), agent, task, "trabalhando")).lastrowid
        slug = re.sub(r"[^a-z0-9]+", "-", task.lower())[:30].strip("-") or "tarefa"
        branch = f"donnie/{cid}-{slug}"
        wt = self.root / f"{re.sub(r'[^A-Za-z0-9_-]+', '-', repo.name)}-{cid}"
        self.root.mkdir(parents=True, exist_ok=True)
        git("worktree", "add", "-b", branch, str(wt), "HEAD", cwd=repo)
        # a pasta do projeto pedida pode ser uma subpasta do repositorio
        sub = Path(project_dir).resolve().relative_to(repo.resolve()) if Path(project_dir).resolve() != repo.resolve() else Path()
        dirty = git("status", "--porcelain", cwd=repo).strip()
        note = ("Você tinha mudanças não salvas no projeto: elas não entraram na cópia do agente." if dirty else "")
        self._set(cid, branch=branch, worktree=str(wt), note=note)
        return {"id": cid, "worktree": str(wt / sub), "note": note}

    # ------------------------------------------------------------ depois do agente
    def finish(self, cid: int, summary: str, ok: bool) -> dict:
        ch = self.get(cid)
        wt = Path(ch["worktree"])
        try:
            git("add", "-A", cwd=wt)
            files = [l.strip() for l in git("diff", "--cached", "--name-only", cwd=wt).splitlines() if l.strip()]
            if not files:
                self._drop(ch)
                self._set(cid, status="sem_mudanca", summary=summary[:4000])
                return self.get(cid)
            title = re.sub(r"\s+", " ", ch["task"])[:70]
            git("commit", "-q", "-m", f"{ch['agent']}: {title}", cwd=wt)
            stat = git("diff", "--stat", "HEAD~1", "HEAD", cwd=wt).strip()
            self._set(cid, status="pronta" if ok else "pronta_com_erro", stat=stat[-1500:], files=files,
                      summary=summary[:4000])
        except Exception as e:
            log.exception("revisao: finalizar")
            self._set(cid, status="falhou", note=str(e)[:400], summary=summary[:4000])
        return self.get(cid)

    def _drop(self, ch: dict) -> None:
        if ch.get("worktree") and Path(ch["worktree"]).exists():
            git("worktree", "remove", "--force", ch["worktree"], cwd=ch["repo"], check=False)
        if ch.get("branch"):
            git("branch", "-D", ch["branch"], cwd=ch["repo"], check=False)

    # ------------------------------------------------------------ suas decisoes
    def diff(self, cid: int) -> str:
        ch = self.get(cid)
        if not ch.get("branch"):
            return ""
        try:
            return git("diff", f"{ch['branch']}~1", ch["branch"], cwd=ch["repo"])[:120_000]
        except Exception as e:
            return f"(não consegui ler a mudança: {e})"

    def apply(self, cid: int) -> str:
        ch = self.get(cid)
        if ch.get("status") not in ("pronta", "pronta_com_erro"):
            return "Essa mudança não está esperando revisão."
        repo = ch["repo"]
        if git("status", "--porcelain", "--untracked-files=no", cwd=repo).strip():
            return f"O projeto {ch['project']} tem mudanças não salvas. Salve (commit) ou guarde antes de aplicar."
        title = re.sub(r"\s+", " ", ch["task"])[:70]
        r = subprocess.run(["git", *GIT_ID, "merge", "--no-ff", ch["branch"], "-m", f"Donnie: {ch['agent']} - {title}"],
                           cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=NO_WINDOW)
        if r.returncode != 0:
            git("merge", "--abort", cwd=repo, check=False)
            return "Não deu para aplicar: a mudança conflita com o que mudou no projeto depois. Nada foi alterado."
        merge = git("rev-parse", "HEAD", cwd=repo).strip()
        if Path(ch["worktree"]).exists():
            git("worktree", "remove", "--force", ch["worktree"], cwd=repo, check=False)
        self._set(cid, status="aplicada", merge=merge)
        return f"Aplicada no projeto {ch['project']}. Dá para desfazer pelo app."

    def discard(self, cid: int) -> str:
        ch = self.get(cid)
        if ch.get("status") in ("aplicada",):
            return "Essa já foi aplicada; use Desfazer."
        self._drop(ch)
        self._set(cid, status="descartada")
        return "Mudança descartada. Seu projeto não foi tocado."

    def undo(self, cid: int) -> str:
        ch = self.get(cid)
        if ch.get("status") != "aplicada" or not ch.get("merge"):
            return "Nada para desfazer."
        if git("status", "--porcelain", "--untracked-files=no", cwd=ch["repo"]).strip():
            return f"O projeto {ch['project']} tem mudanças não salvas. Salve antes de desfazer."
        git("revert", "-m", "1", "--no-edit", ch["merge"], cwd=ch["repo"])
        git("branch", "-D", ch["branch"], cwd=ch["repo"], check=False)
        self._set(cid, status="desfeita")
        return f"Desfeita no projeto {ch['project']}."
