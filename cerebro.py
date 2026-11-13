"""Cerebro do Jarvis: memoria de trabalho, tarefa em andamento e quando vale a pena pensar.

- Memoria de trabalho: as ultimas conversas COM as acoes feitas e os resultados (nao so as frases),
  salva em disco para sobreviver a um reinicio. Some sozinha depois de um tempo sem conversar.
- Tarefa em andamento: o que voce pediu, o que ja foi feito e se ele esta esperando sua resposta.
  Vai em todo pedido, entao "deixa azul" continua a peca do Desigma em vez de comecar do zero.
- Pensar: conversa simples responde direto (rapido); acao, correcao ou tarefa aberta liga o modo
  pensamento do modelo, que pondera as possibilidades antes de agir.
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from collections import deque
from pathlib import Path

log = logging.getLogger("jarvis_voz.cerebro")

KEEP_S = 45 * 60  # conversa mais velha que isso nao entra mais no contexto
TASK_KEEP_S = 30 * 60
MAX_TURNS = 8
TOOL_CHARS = 500  # resultado de ferramenta guardado na memoria (o completo so na hora)

ACTION_RE = re.compile(
    r"\b(abr\w*|fech\w*|entr[ae]\w*|coloc\w*|bot[ae]\w*|toc[ae]\w*|lig[ae]\w*|deslig\w*|cri[ae]\w*|faz\w*|faca|"
    r"mand[ae]\w*|pesquis\w*|procur\w*|lembr\w*|anot\w*|agend\w*|cancel\w*|muda\w*|troc\w*|mud[ae]\w*|"
    r"desenh\w*|monta\w*|ger[ae]\w*|delet\w*|apag\w*|salv\w*|export\w*|instal\w*|rod[ae]\w*|execut\w*|"
    r"pausa\w*|minimiz\w*|maximiz\w*|aument\w*|diminu\w*|pede|pedir|manda|envi\w*|continu\w*)\b")
CORRECTION_RE = re.compile(
    r"\b(errad\w*|errou|erro|nao (e|era) (esse|essa|isso)|nao foi|de novo|outra vez|escreveu|soletr\w*|"
    r"o nome e|com (f|v|b|p|g|k)\b|nao funcionou|nao abriu|nao fechou|ta errado|corrig\w*)\b")
GREETING_RE = re.compile(r"^(oi|ola|e ai|fala|bom dia|boa tarde|boa noite|tudo bem|beleza|valeu|obrigad\w*)\b")


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c)).strip()


def period(h: int) -> str:
    return "madrugada" if h < 5 else "manha" if h < 12 else "tarde" if h < 18 else "noite"


def stamp() -> str:
    dias = ["segunda-feira", "terca-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sabado", "domingo"]
    now = time.localtime()
    return (f"[agora: {time.strftime('%H:%M', now)} ({period(now.tm_hour)}), {dias[now.tm_wday]}, "
            f"{time.strftime('%d/%m/%Y', now)}]")


def ago(ts: float) -> str:
    s = time.time() - ts
    return "agora mesmo" if s < 60 else f"ha {round(s / 60)} min"


class Brain:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.turns: deque[dict] = deque(maxlen=MAX_TURNS)
        self.task: dict | None = None
        self._load()

    # ------------------------------------------------ persistencia
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for t in data.get("turns", []):
                if time.time() - t.get("ts", 0) < KEEP_S:
                    self.turns.append(t)
            task = data.get("task")
            if task and time.time() - task.get("ts", 0) < TASK_KEEP_S:
                self.task = task
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("memoria de trabalho ilegivel; comecando do zero")

    def save(self) -> None:
        try:
            self.path.write_text(json.dumps({"turns": list(self.turns), "task": self.task}, ensure_ascii=False),
                                 encoding="utf-8")
        except Exception:
            log.exception("salvando memoria de trabalho")

    def clear(self) -> None:
        self.turns.clear()
        self.task = None
        self.save()

    # ------------------------------------------------ contexto para o modelo
    def messages(self) -> list[dict]:
        """Conversas recentes, com as acoes e resultados, no formato do Ollama."""
        out: list[dict] = []
        for t in self.turns:
            if time.time() - t["ts"] < KEEP_S:
                out.extend(t["msgs"])
        return out

    def context(self) -> str:
        """Linha que vai antes do seu pedido: hora, periodo do dia e a tarefa em andamento."""
        parts = [stamp()]
        last = self.turns[-1]["ts"] if self.turns else 0
        if last:
            parts.append(f"[ultima conversa: {ago(last)}]")
        t = self.task
        if t and time.time() - t["ts"] < TASK_KEEP_S:
            done = "; ".join(t["log"][-6:]) or "nada ainda"
            state = "ESPERANDO A RESPOSTA DO USUARIO a: " + t["question"] if t.get("question") else (
                "concluida" if t.get("done") else "em andamento")
            parts.append(f"[tarefa ({ago(t['ts'])}): {t['goal']} | feito: {done} | estado: {state}]")
        return " ".join(parts) + " "

    def needs_thought(self, text: str) -> bool:
        """Vale a pena pensar? Acao, correcao ou continuacao de tarefa: sim. Papo rapido: nao."""
        # pensar custa 4-10 s na voz: so quando ele errou e voce corrigiu (ou quando algo falha, no loop)
        return bool(CORRECTION_RE.search(_norm(text)))

    # ------------------------------------------------ tarefa
    def start_task(self, goal: str) -> None:
        t = self.task
        if t and time.time() - t["ts"] < 5 * 60 and (t.get("question") or not t.get("done")):
            t["ts"] = time.time()  # continuacao da mesma tarefa
            t["question"] = ""
            t["followups"] = (t.get("followups") or []) + [goal]
            return
        self.task = {"goal": goal, "log": [], "ts": time.time(), "done": False, "question": ""}

    def log_action(self, name: str, args: dict, result: str) -> None:
        if not self.task:
            return
        brief = ", ".join(f"{k}={str(v)[:40]}" for k, v in (args or {}).items())
        self.task["log"].append(f"{name}({brief}) -> {re.sub(r'\s+', ' ', str(result))[:120]}")
        self.task["log"] = self.task["log"][-12:]
        self.task["ts"] = time.time()

    def end_task(self, answer: str, waiting: bool) -> None:
        if not self.task:
            return
        self.task["ts"] = time.time()
        if waiting or answer.rstrip().endswith("?"):
            self.task["question"] = answer.strip()[:200]
            self.task["done"] = False
        else:
            self.task["question"] = ""
            self.task["done"] = True
        self.save()

    @property
    def waiting(self) -> bool:
        return bool(self.task and self.task.get("question") and time.time() - self.task["ts"] < 5 * 60)

    # ------------------------------------------------ memoria de trabalho
    def add_turn(self, turn_id: str, msgs: list[dict]) -> None:
        """Guarda uma conversa (substitui a mesma se ela continuou depois de um "sim")."""
        slim = []
        for m in msgs:
            m = dict(m)
            if m.get("role") == "tool":
                m["content"] = str(m.get("content", ""))[:TOOL_CHARS]
            elif m.get("role") == "assistant" and m.get("tool_calls"):
                m["tool_calls"] = [{"function": {"name": (c.get("function") or {}).get("name", ""),
                                                 "arguments": (c.get("function") or {}).get("arguments") or {}}}
                                   for c in m["tool_calls"]]
                m.pop("thinking", None)
            slim.append(m)
        for i, t in enumerate(self.turns):
            if t["id"] == turn_id:
                self.turns[i] = {"id": turn_id, "ts": time.time(), "msgs": slim}
                break
        else:
            self.turns.append({"id": turn_id, "ts": time.time(), "msgs": slim})
        self.save()
