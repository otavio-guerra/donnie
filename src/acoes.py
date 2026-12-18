"""Acoes reais do Donnie. O modelo local escolhe a ferramenta (tool calling do Ollama) e
este modulo executa, com niveis de permissao e registro de tudo no Feed.

Ferramentas:
  criar_lembrete     lembrete/timer ("as 15h", "daqui a 10 minutos")
  listar_lembretes   o que esta agendado
  cancelar_lembrete  cancela pelo texto
  anotar             nota ou tarefa (Markdown; pode ser a pasta do seu Obsidian)
  abrir              app (atalhos do Menu Iniciar), site ou pasta de projeto
  pesquisar          busca no navegador
  delegar            pede uma tarefa ao Claude Code ou ao Codex (so leitura por padrao)

Permissoes por categoria (ajustes.json, actions_perm): auto | perguntar | bloquear.
"""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)
import erros  # noqa: E402
from ferramentas.lembretes import LembretesMixin  # noqa: E402
from ferramentas.notas import NotasMixin  # noqa: E402
from ferramentas.abrir import AbrirMixin  # noqa: E402
from ferramentas.canais import CanaisMixin  # noqa: E402
from ferramentas.sistema import SistemaMixin  # noqa: E402
from ferramentas.leitura import LeituraMixin  # noqa: E402
from ferramentas.pc import PcMixin  # noqa: E402
from ferramentas.internet import InternetMixin  # noqa: E402
from ferramentas.delegar import DelegarMixin  # noqa: E402


class Actions(LembretesMixin, NotasMixin, AbrirMixin, CanaisMixin, SistemaMixin, LeituraMixin, PcMixin, InternetMixin, DelegarMixin):
    def __init__(self, assistant, db_path: Path, base_dir: Path) -> None:
        self.a = assistant
        self.db_path = db_path
        self.base = base_dir
        self._apps: dict[str, str] | None = None
        self._lock = threading.Lock()
        self.tainted = False  # nesta conversa o Donnie leu algo de fora (e-mail, WhatsApp, tela, internet)
        with self._db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS jarvis_reminders (
                id INTEGER PRIMARY KEY, due REAL NOT NULL, text TEXT NOT NULL, created REAL,
                fired INTEGER DEFAULT 0, cancelled INTEGER DEFAULT 0)""")
            c.execute("""CREATE TABLE IF NOT EXISTS jarvis_routines (
                id INTEGER PRIMARY KEY, pedido TEXT NOT NULL, hh INTEGER NOT NULL, mm INTEGER NOT NULL,
                dias TEXT NOT NULL, created REAL, last_run REAL DEFAULT 0, cancelled INTEGER DEFAULT 0)""")
            for table in ("jarvis_reminders", "jarvis_routines"):  # 'alarme' toca ate mandar parar
                if "kind" not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN kind TEXT DEFAULT 'lembrete'")

    @contextmanager
    def _db(self):
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    @property
    def settings(self) -> dict:
        return self.a.settings

    def perm(self, name: str) -> str:
        cat = CATEGORY.get(name, name)
        return (self.settings.get("actions_perm") or {}).get(cat, DEFAULT_PERM.get(cat, "perguntar"))

    # ------------------------------------------------ entrada principal
    def handle(self, name: str, args: dict, source: str = "voz") -> dict:
        """Devolve {"say": texto, "confirm": id_pendente|None}."""
        mcp = self.mcp_target(name)
        if name not in CATEGORY and not mcp:
            return {"say": f"A ferramenta {name} não existe. Use só as ferramentas da lista."}
        sending = name == "whatsapp" and bool(str((args or {}).get("mensagem") or "").strip())
        tier = self.perm("mcp" if mcp else "mensagem" if sending else name)  # enviar sempre pede o seu "sim"
        if tier == "bloquear":
            return {"say": f"A ação {CATEGORY_LABEL[CATEGORY.get(name, 'mcp')].lower()} está desligada nos ajustes."}
        if mcp and mcp[0] in self.a.mcp.approved:
            tier = "auto"  # voce ja liberou este servidor nesta sessao
        if name == "energia" and (args or {}).get("acao") in ("bloquear", "cancelar") and tier == "perguntar":
            tier = "auto"  # bloquear a tela ou cancelar um desligamento nao perde nada
        if self.tainted and tier == "auto" and self._risky(name, args, mcp):
            tier = "perguntar"  # texto de fora nao manda no PC: acao de risco depois de ler algo de fora pede o seu "sim"
            log.warning("acao %s depois de ler conteudo de fora: pedindo confirmacao", name)
        if tier == "perguntar" and name not in ("listar_lembretes",):
            desc = self.describe(name, args)
            eid = self.a.events.add("acao", f"Posso {desc}?", "Responda “sim” ou aprove aqui.", pending=True,
                                    source="aprovacao", meta={"action": name, "args": args})
            return {"say": f"Posso {desc}?", "confirm": eid}
        return {"say": self.execute(name, args, source)}

    @staticmethod
    def _risky(name: str, args: dict, mcp) -> bool:
        a = args or {}
        if mcp or name in ("executar_comando", "fechar_app", "delegar"):
            return True
        if name == "energia":
            return a.get("acao") not in ("bloquear", "cancelar")
        return name == "abrir" and bool(a.get("url") or a.get("navegador"))

    def mcp_target(self, name: str) -> tuple[str, str] | None:
        hub = getattr(self.a, "mcp", None)
        return hub.resolve(name) if hub and name.startswith("mcp_") else None

    def describe(self, name: str, args: dict) -> str:
        mcp = self.mcp_target(name)
        if mcp:
            return f"usar o {mcp[0]} ({mcp[1].replace('_', ' ')})"
        if name == "whatsapp":
            if args.get("mensagem"):
                return f"mandar “{args['mensagem']}” para {args.get('destino', '')} no WhatsApp"
            return f"abrir a conversa {args.get('destino', '')} no WhatsApp"
        if name == "fechar_app":
            return f"fechar o {args.get('nome', 'programa')}"
        if name == "energia":
            em = f" daqui a {args['em_minutos']:g} minutos" if isinstance(args.get("em_minutos"), (int, float)) and args["em_minutos"] else ""
            return {"bloquear": "bloquear a tela", "suspender": "suspender o PC", "reiniciar": "reiniciar o PC" + em,
                    "desligar": "desligar o PC" + em, "cancelar": "cancelar o desligamento"}.get(args.get("acao"),
                                                                                             "mexer na energia do PC")
        if name == "executar_comando":
            return f"rodar o comando “{args.get('comando', '')[:120]}”"
        if name == "abrir" and (args.get("url") or args.get("navegador")):
            nav = f" no {args['navegador']}" if args.get("navegador") else ""
            return f"abrir {args.get('url') or args.get('alvo', '')}{nav}"
        if name == "delegar":
            proj = f" no projeto {args['projeto']}" if args.get("projeto") else ""
            return f"pedir para o {AGENT_NAME.get(args.get('agente'), 'agente')} {_task(args.get('tarefa', 'fazer a tarefa'))}{proj}"
        if name == "abrir":
            return f"abrir {args.get('alvo', '')}"
        if name == "arquivos":
            return f"{'abrir' if args.get('abrir') else 'procurar'} o arquivo {args.get('busca') or args.get('tipo') or ''}".strip()
        if name == "pesquisar":
            return f"pesquisar {args.get('consulta', '')}"
        if name == "consultar_notas":
            return f"procurar \u201c{args.get('busca', '')}\u201d nas suas notas"
        if name == "anotar":
            return f"anotar \u201c{args.get('texto', '')}\u201d"
        if name == "lista":
            import listas

            dito = listas.falado(args.get("nome") or "compras")
            return {"adicionar": f"colocar \u201c{args.get('itens', '')}\u201d na {dito}",
                    "tirar": f"tirar \u201c{args.get('itens', '')}\u201d da {dito}",
                    "limpar": f"limpar a {dito}"}.get(args.get("acao"), f"ler a {dito}")
        if name == "criar_lembrete":
            return f"criar o lembrete \u201c{args.get('texto', '')}\u201d"
        if name == "criar_alarme":
            return f"criar um alarme {args.get('horario') or ''}".strip()
        if name == "cancelar_lembrete":
            return f"cancelar o lembrete \u201c{args.get('texto', '')}\u201d"
        if name == "criar_rotina":
            return f"criar a rotina \u201c{args.get('pedido', '')}\u201d"
        return name

    def approve(self, eid: int, ok: bool) -> str:
        ev = self.a.events.get(int(eid))
        self.a.events.resolve(int(eid))
        meta = ev.get("meta") or {}
        if not ok or not meta.get("action"):
            self.a.events.add("acao", "Ação cancelada", ev.get("title", "")[6:].rstrip("?"))
            return "Tudo bem, não vou fazer."
        mcp = self.mcp_target(meta["action"])
        if mcp:
            self.a.mcp.approved.add(mcp[0])  # um "sim" libera o servidor ate o Donnie fechar
        return self.execute(meta["action"], meta.get("args") or {}, "aprovado")

    def execute(self, name: str, args: dict, source: str = "voz") -> str:
        if name in OUTSIDE_READS:
            self.tainted = True
        out = self._execute(name, args, source)
        self._audit(name, args, source, out)
        return out

    def _audit(self, name: str, args: dict, source: str, out: str) -> None:
        """Uma linha por acao em acoes.jsonl, ao lado do banco (so no seu PC): quando, o que, de onde veio e o que devolveu."""
        try:
            path = self.db_path.parent / "acoes.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 1_000_000:  # guarda so a ultima parte
                path.replace(path.with_suffix(".antigo.jsonl"))
            row = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "acao": name, "args": json.dumps(args or {}, ensure_ascii=False)[:300],
                   "origem": source, "fora": self.tainted, "resultado": str(out)[:160]}
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            log.exception("registro da acao")

    def _execute(self, name: str, args: dict, source: str = "voz") -> str:
        mcp = self.mcp_target(name)
        if mcp:
            try:
                out = self.a.mcp.server(mcp[0]).call(mcp[1], args or {})
            except Exception as e:
                log.exception("mcp %s", name)
                self.a.events.add("erro", f"O {mcp[0]} falhou em {mcp[1]}", str(e)[:300])
                return f"ERRO: o {mcp[0]} falhou: {erros.motivo(e)}. Explique ao usuario em uma frase."
            self.a.events.add("acao", f"{mcp[0]}: {mcp[1].replace('_', ' ')}", out[:300],
                              meta={"mcp": mcp[0], "args": args})
            return out
        try:
            import inspect

            fn = getattr(self, "_do_" + name)
            accepted = inspect.signature(fn).parameters
            given = {k: v for k, v in (args or {}).items() if v not in (None, "")}
            dropped = {k: v for k, v in given.items() if k not in accepted}
            missing = [p.name for p in accepted.values()
                       if p.default is inspect.Parameter.empty and p.name not in given and p.name != "self"]
            if dropped:
                # o modelo quis passar algo que a ferramenta nao recebe: sinal de ferramenta incompleta
                self._report("parametro_inexistente", name,
                             f"O modelo chamou {name} com {dropped}, mas {name} nao tem parametro para isso "
                             f"(aceita: {', '.join(accepted) or 'nada'}). A informacao foi perdida.")
            if missing:
                return (f"FALTA {', '.join(missing)}: pergunte ao usuario em uma frase e, quando ele responder,"
                        f" chame {name} de novo passando {missing[0]}=<a resposta dele>.")
            say = fn(**{k: v for k, v in given.items() if k in accepted})
        except Exception as e:
            log.exception("acao %s", name)
            self.a.events.add("erro", f"Não consegui {self.describe(name, args)}", str(e))
            self._report("excecao", name, f"{name}({args}) levantou {type(e).__name__}: {e}")
            return (f"ERRO: nao consegui {self.describe(name, args)}: {erros.motivo(e)}. Explique ao usuario em"
                    " uma frase o que aconteceu e o que ele pode fazer; nao repita a mesma chamada.")
        return say

    def _report(self, kind: str, tool: str, evidence: str) -> None:
        mind = getattr(self.a, "mind", None)
        if mind is not None:
            try:
                mind.report_problem(kind, tool, evidence)
            except Exception:
                log.exception("autodiagnostico")
