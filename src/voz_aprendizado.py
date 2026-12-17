"""Donnie Voice Intelligence: aprende, de forma passiva e local, como o usuario se comunica.

Como funciona
-------------
- Recebe o TEXTO que o motor de voz ja transcreve (mesma captura de microfone, mesmo
  faster-whisper). Nenhum audio e gravado em disco.
- Guarda as falas num buffer temporario (tabela voice_buffer) que e apagado depois de
  cada consolidacao, e nunca fica mais de 24 h.
- Estatisticas baratas, sem LLM: expressoes recorrentes, tamanho das frases, marcas de
  concordancia/discordancia e correcoes.
- De tempos em tempos (lote de falas ou intervalo), e so quando o PC esta folgado, o
  qwen3:8b do Ollama resume o lote em poucos insights por categoria.
- Os insights ficam na tabela voice_insights do memory.db do OpenJarvis e podem ser
  vistos, editados e apagados no painel.

Privacidade: tudo local; filtro bloqueia atributos sensiveis; o aprendizado so liga
quando o usuario ativa.
"""

from __future__ import annotations

import ctypes
import json
import logging
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.request
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("jarvis_voz.aprendizado")

OLLAMA = "http://127.0.0.1:11434"

CATEGORIES = {
    "comunicacao": "Preferências de comunicação",
    "expressoes": "Expressões frequentes",
    "padroes": "Padrões de linguagem",
    "correcoes": "Correções explícitas",
    "comportamento": "Preferências de comportamento",
}

BATCH_MIN = 40  # falas para consolidar logo
BATCH_SLOW = 8  # minimo de falas para consolidar por tempo
SLOW_INTERVAL_S = 30 * 60
BUFFER_TTL_S = 24 * 3600
MAX_PER_CATEGORY = 25
MAX_INSIGHT_LEN = 160

# Nada sobre saude, religiao, politica, sexualidade, etnia, financas pessoais ou dados
# identificaveis entra na memoria.
SENSITIVE_RE = re.compile(
    r"\b(saude|doenc|doente|remedio|medicament|diagnost|depress|ansiedade|terapia|psiquiat|"
    r"gravid|religi|igreja|evangel|catolic|espirit|ateu|"
    r"politic|partido|eleic|vot[oa]|esquerda|direita|lula|bolsonaro|"
    r"sexual|gay|lesbic|bissexual|trans\b|orientacao|"
    r"etnia|raca|racial|negr[oa]s?\b|branc[oa]s?\b|indigen|"
    r"salario|divida|renda|banco|cartao|senha|cpf|rg\b|endereco|telefone|e-?mail)",
)

AGREE = ("fechou", "beleza", "show", "pode ser", "isso mesmo", "exato", "com certeza",
         "bora", "massa", "tranquilo", "boa", "perfeito", "concordo", "verdade")
DISAGREE = ("nao acho", "discordo", "nada a ver", "peraí", "pera ai", "de jeito nenhum",
            "nem a pau", "nao e bem assim", "acho que nao")
CORRECTION_RE = re.compile(
    r"\b(na verdade|eu quis dizer|nao foi isso|nao e isso|errado|corrigindo|"
    r"nao,? (e|eu)|melhor dizendo|ou melhor)\b"
)
STOP = set("""a o e de da do das dos que um uma para pra com no na nos nas em por se
nao sim eu voce ele ela isso esse essa aqui la ai ta to tu me te lhe mais mas como
ja so tem ter vai vou foi ser era sao estou esta ate tipo entao ne ou ao aos""".split())


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ,.?!]+", " ", text)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _norm(text))


def is_sensitive(text: str) -> bool:
    return bool(SENSITIVE_RE.search(_norm(text)))


# ---------------------------------------------------------------- recursos
class ResourceGuard:
    """Diz se da para aprender agora sem atrapalhar o PC."""

    def __init__(self, settings: dict) -> None:
        self.settings = settings
        self._cpu = 0.0
        try:
            import psutil

            self._ps = psutil
            psutil.cpu_percent(interval=None)
        except Exception:
            self._ps = None

    @staticmethod
    def fullscreen_app() -> bool:
        """Jogo ou app em tela cheia / modo apresentacao (API do Windows)."""
        try:
            state = ctypes.c_int(0)
            ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
            return state.value in (2, 3, 4)  # BUSY, D3D_FULL_SCREEN, PRESENTATION_MODE
        except Exception:
            return False

    def check(self) -> tuple[bool, str]:
        s = self.settings
        if s.get("learn_pause_fullscreen", True) and self.fullscreen_app():
            return False, "app ou jogo em tela cheia"
        if self._ps:
            self._cpu = self._cpu * 0.6 + self._ps.cpu_percent(interval=None) * 0.4
            if self._cpu > float(s.get("learn_cpu_max", 70)):
                return False, f"processador ocupado ({self._cpu:.0f}%)"
            free_gb = self._ps.virtual_memory().available / 1024 ** 3
            if free_gb < float(s.get("learn_ram_min_gb", 2.0)):
                return False, f"pouca memoria livre ({free_gb:.1f} GB)"
        return True, ""


def _lower_thread_priority() -> None:
    try:
        k = ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), -2)  # THREAD_PRIORITY_LOWEST
    except Exception:
        pass


# ---------------------------------------------------------------- aprendizado
class Learner:
    def __init__(self, db_path: Path, settings: dict, model_fn, busy_fn, on_consolidated=None) -> None:
        """
        db_path:  memory.db do OpenJarvis (mesma base, tabelas proprias).
        settings: dicionario de ajustes do Donnie (lido ao vivo).
        model_fn: devolve o nome do modelo do Ollama para analise (qwen3:8b).
        busy_fn:  True quando o Donnie esta conversando (nao disputa o modelo).
        """
        self.db_path = db_path
        self.settings = settings
        self.model_fn = model_fn
        self.busy_fn = busy_fn
        self.on_consolidated = on_consolidated  # (novos, reforcados, segundos) -> feed do painel
        self.last_added = 0
        self.guard = ResourceGuard(settings)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.state = "desligado"
        self.reason = ""
        self.last_speech_ts = 0.0
        self.last_consolidation = 0.0
        self.last_error = ""
        self._force = False
        self._init_db()

    # ---------------------------------------------------- banco
    @contextmanager
    def _db(self):
        """Conexao curta: commit no fim e sempre fecha."""
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def _init_db(self) -> None:
        with self._lock, self._db() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS voice_buffer (
                id INTEGER PRIMARY KEY, ts REAL NOT NULL, text TEXT NOT NULL, ctx TEXT DEFAULT '');
            CREATE TABLE IF NOT EXISTS voice_insights (
                id INTEGER PRIMARY KEY, category TEXT NOT NULL, text TEXT NOT NULL,
                confidence REAL DEFAULT 0.5, hits INTEGER DEFAULT 1,
                created_at REAL, updated_at REAL, edited INTEGER DEFAULT 0,
                UNIQUE(category, text));
            CREATE TABLE IF NOT EXISTS voice_stats (key TEXT PRIMARY KEY, value TEXT);
            """)

    def _stat(self, c, key, default):
        row = c.execute("SELECT value FROM voice_stats WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def _set_stat(self, c, key, value) -> None:
        c.execute("INSERT OR REPLACE INTO voice_stats(key, value) VALUES (?, ?)",
                  (key, json.dumps(value, ensure_ascii=False)))

    def _upsert(self, c, category: str, text: str, confidence: float, hits: int = 1) -> bool:
        text = text.strip().strip("-•").strip()[:MAX_INSIGHT_LEN]
        if category not in CATEGORIES or len(text) < 4 or is_sensitive(text):
            return False
        now = time.time()
        c.execute("""
            INSERT INTO voice_insights(category, text, confidence, hits, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(category, text) DO UPDATE SET
              hits = hits + excluded.hits,
              confidence = MIN(1.0, MAX(confidence, excluded.confidence) + 0.05),
              updated_at = excluded.updated_at""",
                  (category, text, confidence, hits, now, now))
        return True

    # ---------------------------------------------------- entrada (barata, sem LLM)
    def ingest(self, text: str, ctx: str = "ambiente") -> None:
        """Chamado pelo motor de voz para cada fala transcrita."""
        if (not self.settings.get("learning") or self.settings.get("muted")
                or self.settings.get("_mode_no_learning")):  # o modo atual (foco, reuniao...) pausa
            return
        text = (text or "").strip()
        words = _words(text)
        if len(words) < 3 or is_sensitive(text):
            return
        ok, why = self.guard.check()
        if not ok:
            self.state, self.reason = "suspenso", why
            return
        self.last_speech_ts = time.time()
        self.state, self.reason = "ouvindo", ""
        norm = _norm(text)
        with self._lock, self._db() as c:
            c.execute("INSERT INTO voice_buffer(ts, text, ctx) VALUES (?, ?, ?)",
                      (time.time(), text[:600], ctx))
            # estatisticas leves
            st = self._stat(c, "stats", {"falas": 0, "palavras": 0, "concorda": 0,
                                          "discorda": 0, "correcoes": 0})
            st["falas"] += 1
            st["palavras"] += len(words)
            st["concorda"] += sum(1 for m in AGREE if m in norm)
            st["discorda"] += sum(1 for m in DISAGREE if m in norm)
            if CORRECTION_RE.search(norm):
                st["correcoes"] += 1
            self._set_stat(c, "stats", st)
            grams = Counter(self._stat(c, "ngrams", {}))
            for n in (2, 3):
                for i in range(len(words) - n + 1):
                    g = words[i:i + n]
                    if all(w in STOP for w in g) or any(len(w) < 2 for w in g):
                        continue
                    grams[" ".join(g)] += 1
            if len(grams) > 600:  # decai e corta a cauda
                grams = Counter({k: v * 0.8 for k, v in grams.most_common(400) if v * 0.8 >= 1})
            self._set_stat(c, "ngrams", dict(grams))
        self._wake.set()

    # ---------------------------------------------------- consolidacao (LLM)
    def _pending(self) -> int:
        with self._lock, self._db() as c:
            c.execute("DELETE FROM voice_buffer WHERE ts < ?", (time.time() - BUFFER_TTL_S,))
            return c.execute("SELECT COUNT(*) FROM voice_buffer").fetchone()[0]

    def _should_consolidate(self, force: bool) -> bool:
        n = self._pending()
        if n == 0:
            return False
        if force:
            return True
        return n >= BATCH_MIN or (n >= BATCH_SLOW and time.time() - self.last_consolidation > SLOW_INTERVAL_S)

    def _promote_ngrams(self, c) -> None:
        grams = self._stat(c, "ngrams", {})
        for g, v in sorted(grams.items(), key=lambda kv: -kv[1])[:12]:
            if v >= 5:
                self._upsert(c, "expressoes", f"Usa com frequência “{g}”", min(0.4 + v / 40, 0.9), 0)
        st = self._stat(c, "stats", {})
        if st.get("falas", 0) >= 30:
            avg = st["palavras"] / max(st["falas"], 1)
            kind = "frases curtas e diretas" if avg < 9 else ("frases médias" if avg < 18 else "frases longas e explicativas")
            c.execute("DELETE FROM voice_insights WHERE category='padroes' AND text LIKE 'Costuma falar em %' AND edited=0")
            self._upsert(c, "padroes", f"Costuma falar em {kind} (~{avg:.0f} palavras)", 0.7, 0)

    def _llm(self, prompt: str) -> dict:
        body = json.dumps({
            "model": self.model_fn(), "prompt": prompt, "stream": False, "think": False,
            "format": "json", "keep_alive": "2h",
            "options": {"temperature": 0.2, "num_predict": 500, "num_ctx": 12288, "num_batch": 128},
        }).encode()
        req = urllib.request.Request(f"{OLLAMA}/api/generate", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=240) as r:
            raw = json.load(r)["response"]
        raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
        return json.loads(raw)

    def consolidate(self) -> int:
        """Resume o buffer em insights. Devolve quantos insights novos/reforcados."""
        with self._lock, self._db() as c:
            rows = c.execute("SELECT id, text, ctx FROM voice_buffer ORDER BY ts LIMIT 120").fetchall()
            current = c.execute(
                "SELECT id, category, text FROM voice_insights ORDER BY confidence DESC LIMIT 60").fetchall()
        if not rows:
            return 0
        falas = "\n".join(f"- [{r['ctx']}] {r['text']}" for r in rows)
        atuais = "\n".join(f"{r['id']}: [{r['category']}] {r['text']}" for r in current) or "(nenhum)"
        prompt = f"""Voce analisa como uma pessoa se COMUNICA, a partir de falas transcritas do proprio microfone dela
(portugues do Brasil; podem ter erros de transcricao). Objetivo: um assistente entender melhor o jeito dela falar.

Regras:
- Descreva padroes de comunicacao (tom, formalidade, vocabulario recorrente, como concorda, discorda e corrige,
  como prefere explicacoes, termos que usa no trabalho). Nao copie frases inteiras.
- NUNCA infira ou registre: saude, religiao, politica, sexualidade, etnia, financas, dados pessoais, nem nada
  sobre outras pessoas.
- So registre o que aparece com consistencia. Na duvida, nao registre.
- Frases curtas (ate 140 caracteres), em portugues, na terceira pessoa ("Prefere...", "Costuma...").
- Categorias: comunicacao, expressoes, padroes, correcoes, comportamento.
- [jarvis] = falas dirigidas ao assistente; [ambiente] = fala do dia a dia.

Insights atuais (id: [categoria] texto):
{atuais}

Falas novas:
{falas}

Responda SO com JSON:
{{"adicionar": [{{"categoria": "...", "texto": "..."}}], "reforcar": [ids], "remover": [ids que as falas novas contradizem]}}"""
        result = self._llm(prompt)
        changed = 0
        self.last_added = 0
        with self._lock, self._db() as c:
            for item in (result.get("adicionar") or [])[:12]:
                txt = str(item.get("texto", "")) if isinstance(item, dict) else ""
                # descreve padroes; nao guarda frases inteiras do usuario entre aspas
                if re.search(r"['\"“‘][^'\"”’]{28,}['\"”’]", txt):
                    continue
                if isinstance(item, dict) and self._upsert(
                        c, str(item.get("categoria", "")).strip().lower(), str(item.get("texto", "")), 0.55):
                    changed += 1
                    self.last_added += 1
            for iid in (result.get("reforcar") or [])[:30]:
                if isinstance(iid, int):
                    c.execute("UPDATE voice_insights SET hits=hits+1, confidence=MIN(1.0, confidence+0.08), "
                              "updated_at=? WHERE id=?", (time.time(), iid))
                    changed += 1
            for iid in (result.get("remover") or [])[:10]:
                if isinstance(iid, int):  # nunca apaga o que o usuario editou; so enfraquece
                    c.execute("UPDATE voice_insights SET confidence=confidence-0.3 WHERE id=? AND edited=0", (iid,))
            c.execute("DELETE FROM voice_insights WHERE confidence <= 0.1 AND edited=0")
            self._promote_ngrams(c)
            for cat in CATEGORIES:  # limita o tamanho de cada categoria
                c.execute("""DELETE FROM voice_insights WHERE category=? AND edited=0 AND id NOT IN (
                    SELECT id FROM voice_insights WHERE category=? ORDER BY edited DESC, confidence DESC, hits DESC LIMIT ?)""",
                          (cat, cat, MAX_PER_CATEGORY))
            ids = [r["id"] for r in rows]
            c.execute(f"DELETE FROM voice_buffer WHERE id IN ({','.join('?' * len(ids))})", ids)
        return changed

    def run(self) -> None:
        """Loop em segundo plano, prioridade baixa."""
        _lower_thread_priority()
        force = False
        while not self._stop.is_set():
            force = self._wake.wait(60) and getattr(self, "_force", False)
            self._wake.clear()
            self._force = False
            if not self.settings.get("learning"):
                self.state, self.reason = "desligado", ""
                continue
            if self.settings.get("muted"):
                self.state, self.reason = "pausado", "microfone pausado"
                continue
            if not self._should_consolidate(force):
                if self.state not in ("suspenso",):
                    self.state = "ouvindo"
                continue
            if self.busy_fn():
                continue
            ok, why = self.guard.check()
            if not ok:
                self.state, self.reason = "suspenso", why
                continue
            self.state, self.reason = "consolidando", ""
            try:
                t0 = time.monotonic()
                n = self.consolidate()
                self.last_consolidation = time.time()
                self.last_error = ""
                secs = time.monotonic() - t0
                log.info("consolidacao: %d insights em %.1fs", n, secs)
                if self.on_consolidated:
                    try:
                        self.on_consolidated(self.last_added, max(n - self.last_added, 0), secs)
                    except Exception:
                        log.exception("aviso de consolidacao")
            except Exception as e:
                self.last_error = str(e)
                log.exception("falha na consolidacao")
            self.state = "ouvindo"

    def consolidate_now(self) -> None:
        self._force = True
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    # ---------------------------------------------------- leitura / edicao (painel)
    def status(self) -> dict:
        with self._lock, self._db() as c:
            pending = c.execute("SELECT COUNT(*) FROM voice_buffer").fetchone()[0]
            total = c.execute("SELECT COUNT(*) FROM voice_insights").fetchone()[0]
            st = self._stat(c, "stats", {})
        return {"enabled": bool(self.settings.get("learning")), "state": self.state,
                "reason": self.reason, "last_speech_ts": self.last_speech_ts,
                "last_consolidation": self.last_consolidation, "pending": pending,
                "insights": total, "falas_total": st.get("falas", 0), "error": self.last_error}

    def insights(self) -> list[dict]:
        with self._lock, self._db() as c:
            rows = c.execute("SELECT id, category, text, confidence, hits, edited FROM voice_insights "
                             "ORDER BY category, edited DESC, confidence DESC, hits DESC").fetchall()
        return [dict(r) | {"category_label": CATEGORIES.get(r["category"], r["category"])} for r in rows]

    def update_insight(self, iid: int, text: str, category: str | None = None) -> bool:
        text = (text or "").strip()[:MAX_INSIGHT_LEN]
        if not text:
            return self.delete_insight(iid)
        with self._lock, self._db() as c:
            c.execute("UPDATE voice_insights SET text=?, category=COALESCE(?, category), edited=1, "
                      "confidence=1.0, updated_at=? WHERE id=?",
                      (text, category if category in CATEGORIES else None, time.time(), iid))
        return True

    def add_insight(self, category: str, text: str) -> bool:
        with self._lock, self._db() as c:
            ok = self._upsert(c, category, text, 1.0)
            if ok:
                c.execute("UPDATE voice_insights SET edited=1 WHERE category=? AND text=?",
                          (category, text.strip()[:MAX_INSIGHT_LEN]))
        return ok

    def delete_insight(self, iid: int) -> bool:
        with self._lock, self._db() as c:
            c.execute("DELETE FROM voice_insights WHERE id=?", (iid,))
        return True

    def clear_all(self) -> None:
        with self._lock, self._db() as c:
            c.execute("DELETE FROM voice_insights")
            c.execute("DELETE FROM voice_buffer")
            c.execute("DELETE FROM voice_stats")
        log.info("dados aprendidos apagados pelo usuario")

    def profile_prompt(self, max_items: int = 10) -> str:
        """Resumo curto para as instrucoes do Donnie (entender, nao imitar)."""
        with self._lock, self._db() as c:
            rows = c.execute("SELECT category, text FROM voice_insights WHERE confidence >= 0.5 "
                             "ORDER BY edited DESC, confidence DESC, hits DESC LIMIT ?", (max_items,)).fetchall()
        # expressoes literais ("usa 'tal palavra'") fazem o modelo pequeno imitar o usuario: ficam de fora
        rows = [r for r in rows if r["category"] != "expressoes" and not re.search(r"['\"“”‘’]", r["text"])]
        seen, uniq = set(), []
        for r in rows:  # varias frases quase iguais so gastam contexto
            key = re.sub(r"\W+", " ", r["text"].lower())[:30]
            if key not in seen:
                seen.add(key)
                uniq.append(r)
        if not uniq:
            return ""
        lines = "\n".join(f"- {r['text']}" for r in uniq[:5])
        return ("\nComo o usuario se comunica (use para entender o que ele quer dizer e ajustar o tom; "
                "NUNCA use girias, apelidos ou palavroes nas suas respostas, nem chame o usuario por apelidos):\n"
                + lines)
