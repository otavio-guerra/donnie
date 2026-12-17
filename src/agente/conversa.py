"""Prompt, chamada ao modelo e utilitarios da conversa (historico, resultados de ferramentas)."""

from __future__ import annotations

from nucleo import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)
import comandos
import erros
import nuvem
import poe2


class ConversaMixin:
    """Parte da classe Assistant (metodos movidos sem alteracao)."""

    def _prompt(self, text: str, with_mcp: bool = True) -> tuple[str, list[dict], int, str]:
        """Prompt de sistema + ferramentas. Fica igual entre pedidos (a hora vai na mensagem do usuario),
        entao o Ollama reaproveita o que ja processou e responde bem mais rapido."""
        style, max_tokens = LENGTHS.get(self.opt("length", self.settings["length"]), LENGTHS["curta"])
        system = (
            f"Voce e {self.name}, assistente pessoal por voz do usuario, falando portugues do Brasil. "
            "Suas respostas serao lidas em voz alta: seja natural e simpatico, "
            f"responda com {style}, sem listas, sem markdown, sem emojis. "
            "A data e a hora atuais vem entre colchetes no inicio da mensagem do usuario."
        )
        try:
            system += self.learner.profile_prompt()
        except Exception:
            log.exception("perfil de comunicacao")
        try:
            system += self.mind.identity_prompt()
        except Exception:
            log.exception("identidade")
        model = self.settings["model"] or self.default_model
        use_tools = self.settings.get("actions_enabled", True) and self.recording is None
        tools: list[dict] = []
        if use_tools:
            import acoes

            tools = list(acoes.TOOLS)
            servers = self.mcp.relevant(text) if with_mcp else []  # Desigma etc. so quando voce cita o nome
            tools += self.mcp.tools_for(servers)
            system += (
                "\nComo agir:"
                "\n1. O pedido vem de reconhecimento de voz: nomes proprios podem vir escritos errado. Pense em como"
                " a palavra soa e use a conversa anterior e a tarefa em andamento para entender o que ele quis dizer."
                "\n2. Para acoes (lembrete, anotar, abrir app/site/projeto, fechar programa, pesquisar, pedir algo ao"
                " Claude Code ou ao Codex) use as ferramentas. Voce so faz algo chamando a ferramenta: nunca"
                " responda 'feito' ou 'vou fazer' sem chama-la. Tempo/clima/previsao: ferramenta tempo (voce nao"
                " sabe o tempo de cabeca). Bloquear/suspender/desligar o PC: ferramenta energia. Musica e volume:"
                " midia. Pedido com varias partes: uma ferramenta por parte,"
                " na ordem. Live ou canal de alguem sem plataforma dita: Twitch, https://www.twitch.tv/<nome>."
                " Se ele falar de algo que copiou ('isso que eu copiei', 'o que ta no ctrl c'), chame ler_copiado"
                " antes de responder: voce nao enxerga a area de transferencia sem essa ferramenta."
                "\n3. Leia o resultado de cada ferramenta. So diga que fez algo se o resultado confirmar. Se o"
                " resultado corrigiu um nome, use o nome corrigido. Se deu erro, tente outro caminho uma vez ou"
                " explique em uma frase o que aconteceu. Se o resultado disser FALTA, pergunte isso ao usuario;"
                " quando ele responder, chame a MESMA ferramenta de novo passando a resposta no parametro indicado."
                " Nunca chame a mesma ferramenta com os mesmos argumentos depois de ela falhar."
                "\n4. Se faltar uma informacao essencial ou houver duas interpretacoes fortes, pergunte em uma frase"
                " curta em vez de chutar."
                "\n5. Se houver uma tarefa em andamento ou esperando resposta, a fala do usuario provavelmente continua"
                " essa tarefa: siga de onde parou, sem cumprimentar de novo e sem recomecar."
                "\n6. Nao cumprimente se a ultima conversa foi ha poucos minutos. Para conversa, responda em texto."
                "\n7. Mensagem no WhatsApp (abrir conversa/grupo, mandar texto): use a ferramenta whatsapp com o"
                " destino exatamente como o usuario falou; se ele ja abriu o WhatsApp antes, a ferramenta usa a mesma"
                " aba. So diga que enviou se o resultado comecar com ENVIADA. E-mail, Discord e outros apps voce NAO"
                " consegue usar: no maximo abrir; diga isso com sinceridade em vez de responder outra coisa."
                "\n8. Nao termine com perguntas genericas como 'precisa de mais alguma coisa?'. So pergunte quando"
                " realmente precisar de uma informacao para continuar.")
            if servers:
                system += (f" Ferramentas mcp_ sao do {', '.join(servers)}: para criar algo, use varias chamadas em"
                           " sequencia (ex.: criar o documento, depois os elementos) e leia o resultado de cada uma.")
        return system, tools, max_tokens, model

    def _ask(self, text: str) -> str:
        quick = self._exact(text)
        if quick is not None:
            return quick
        t = self.brain.task
        recent = bool(t and time.time() - t["ts"] < 10 * 60)
        task_text = (t["goal"] + " " if recent else "") + text  # "deixa azul" ainda e sobre o Desigma
        system, tools, max_tokens, model = self._prompt(task_text)  # MCP citado na tarefa continua disponivel
        history = self.brain.messages()
        try:
            memories = self.mind.recall(text)  # o que ele lembra de outros dias sobre isso
        except Exception:
            log.exception("lembrar")
            memories = ""
        try:  # pergunta de Path of Exile 2: a IA responde com base nos guias do projeto Guia do Exilado
            guias = poe2.contexto(text)
        except Exception:
            log.exception("guias poe2")
            guias = ""
        if guias:
            guias = f"[Guias de Path of Exile 2, patch 0.5.5, podem estar defasados; use so o que ajudar: {guias}]\n"
        messages = [{"role": "system", "content": system}, *history,
                    {"role": "user", "content": self.brain.context() + memories + guias + text}]
        think = bool(tools) and self.settings.get("think", "auto") != "nunca" and (
            self.settings.get("think") == "sempre" or self.brain.needs_thought(text))
        turn = f"t{time.time():.3f}"
        answer = self._agent_loop(text, model, messages, tools, max_tokens, start=1 + len(history), turn=turn,
                                  think=think)
        try:
            self.mind.record_conversation(text, answer)
        except Exception:
            log.exception("memoria longa")
        return answer

    def _brain_error(self, e: BaseException) -> str:
        """O que falar quando a IA inteira falhou: causa e o que fazer, nunca o nome tecnico do erro."""
        return erros.cerebro(e, nuvem.status(), self.settings.get("model") or self.default_model)

    def _exact(self, text: str) -> str | None:
        """Comando exato (hora, volume, musica, timer, bloquear): executa sem IA. None = segue para a IA."""
        hit = comandos.match(text, self.wake_re)
        if not hit:
            return None
        name, args = hit
        if not name:
            answer = args
            msgs = [{"role": "user", "content": text}]
        else:
            if not self.settings.get("actions_enabled", True):
                return None
            res = self.actions.handle(name, args, "voz")
            if res.get("confirm"):  # pede "sim" (permissao nos ajustes): a IA cuida da conversa da aprovacao
                return None
            answer = res["say"]
            self.brain.log_action(name, args, answer)
            # no historico como se a IA tivesse chamado: "aumenta mais um pouco" depois continua funcionando
            msgs = [{"role": "user", "content": text},
                    {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]},
                    {"role": "tool", "tool_name": name, "content": answer}]
        self.brain.add_turn(f"t{time.time():.3f}", [*msgs, {"role": "assistant", "content": answer}])
        log.info("comando exato: %s %s -> %s", name or "resposta", args if name else "", answer)
        return answer

    def _warm_model(self) -> None:
        """Ao ouvir o nome: em segundo plano, deixa o modelo carregado e o prompt fixo ja processado."""
        if time.monotonic() - getattr(self, "_warm_t", 0.0) < 20:
            return
        self._warm_t = time.monotonic()

        def run() -> None:
            try:
                system, tools, _, model = self._prompt("", with_mcp=False)
                self._chat(model, [{"role": "system", "content": system}, *self.brain.messages(),
                                   {"role": "user", "content": self.brain.context() + "oi"}], tools, 1)
            except Exception as e:
                log.info("aquecimento do modelo falhou: %s", e)

        threading.Thread(target=run, name="aquecer-modelo", daemon=True).start()

    def _chat(self, model: str, messages: list[dict], tools: list[dict], max_tokens: int,
              think: bool = False, on_text: Callable[[str], None] | None = None) -> dict:
        """on_text: recebe o texto conforme o modelo escreve (para comecar a falar antes de ele terminar)."""
        cloud = self._use_cloud(messages)
        if cloud and max_tokens <= 1:  # aquecer: com a nuvem o modelo local nem precisa ocupar a RAM
            return {"role": "assistant", "content": ""}
        if cloud:
            try:
                return nuvem.chat(messages, tools, max_tokens, think, on_text, test=bool(os.environ.get("DONNIE_TESTE")))
            except Exception as e:
                log.warning("nuvem falhou (%s): usando o modelo local", e)
                if not getattr(self, "_cloud_warned", False):  # avisa uma vez por pausa, sem incomodar a cada frase
                    self._cloud_warned = True
                    self.events.add("erro", "Usando o modelo local", f"A Groq não respondeu: {nuvem.status()['why'] or e}."
                                    " Volto para ela sozinho quando passar.")
        ctx = 12288  # um tamanho so em todo o Donnie: trocar o tamanho recarrega o modelo (~17 s)
        predict = max_tokens if max_tokens <= 1 else max(max_tokens, 400 if tools else 0)
        if think:
            predict = 1400  # o raciocinio tambem conta tokens
        payload = {"model": model, "messages": messages, "stream": on_text is not None, "think": think,
                   "keep_alive": "2h", "options": {"temperature": 0.5, "num_ctx": ctx, "num_predict": predict,
                               "num_batch": NUM_BATCH}}
        if os.environ.get("DONNIE_TESTE"):  # bateria de testes: sempre a mesma resposta para o mesmo pedido
            payload["options"].update({"temperature": 0, "seed": 7})
        if tools:
            payload["tools"] = tools
        req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        if think and model in getattr(self, "_no_think", set()):  # ja sabemos que esse modelo nao pensa
            payload["think"] = False
            req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            r = urllib.request.urlopen(req, timeout=180)
        except urllib.error.HTTPError as e:
            if not (think and e.code == 400):
                raise
            # modelo sem modo de pensar (ex.: instruct): lembra e tenta de novo sem
            self.__dict__.setdefault("_no_think", set()).add(model)
            payload["think"] = False
            r = urllib.request.urlopen(urllib.request.Request(
                f"{OLLAMA}/api/chat", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"}), timeout=180)
        with r:
            if on_text is None:
                data = json.load(r)
            else:
                content, thinking, calls, data = [], [], [], {}
                for line in r:
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    m = chunk.get("message") or {}
                    if m.get("thinking"):
                        thinking.append(m["thinking"])
                    if m.get("tool_calls"):
                        calls.extend(m["tool_calls"])
                    if m.get("content"):
                        content.append(m["content"])
                        if not calls:
                            on_text(m["content"])
                    if chunk.get("done"):
                        data = chunk
                data["message"] = {"role": "assistant", "content": "".join(content),
                                   "thinking": "".join(thinking), "tool_calls": calls}
        ns = 1e9
        log.info("ollama: prompt %s tok em %.1fs, gerou %s tok em %.1fs (carregar %.1fs)",
                 data.get("prompt_eval_count"), (data.get("prompt_eval_duration") or 0) / ns,
                 data.get("eval_count"), (data.get("eval_duration") or 0) / ns, (data.get("load_duration") or 0) / ns)
        return data["message"]

    def _use_cloud(self, messages: list[dict]) -> bool:
        """Groq quando escolhida (ou 'auto' com chave), fora de pausa e respeitando a privacidade."""
        brain = self.settings.get("brain", "auto")
        if brain == "local" or not nuvem.available():
            return False
        if nuvem.private(messages) and not self.settings.get("cloud_private"):
            return False
        self._cloud_warned = False
        return True

    @staticmethod
    def _clean(answer: str) -> str:
        answer = re.sub(r"<think>.*?</think>", "", answer or "", flags=re.S)
        answer = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", answer)  # emojis viram ruido na voz
        answer = re.sub(r"[*_#`>]", "", answer).strip().lstrip(".,;: ")
        # pergunta generica no fim ("Quer que eu faça algo mais?") so atrapalha na voz
        cut = re.sub(r"\s*(Quer|Deseja|Precisa)( que eu faça| de)? (algo|mais alguma coisa)[^?]*\?\s*$|"
                     r"\s*(Posso|Como posso) (te )?(ajudar|suportar)[^?]*\?\s*$", "", answer, flags=re.I).strip()
        return cut or answer

    @staticmethod
    def _grounded(value: str, messages: list[dict], most: bool = False) -> bool:
        """O valor (cidade, contato, projeto) apareceu no que o usuario disse ou nas memorias dele?
        most=True (texto de mensagem): a maior parte das palavras precisa ter sido dita, nao so uma."""
        import difflib

        said = " ".join(normalize(str(m.get("content", ""))) for m in messages
                        if m.get("role") == "user" and not str(m.get("content", "")).startswith("[aviso"))
        words = set(said.split())
        toks = [w for w in normalize(value).split() if len(w) >= 3] or normalize(value).split()
        if most:
            toks = [w for w in toks if w not in ("que", "pra", "para", "com", "uma", "por", "seu", "sua")] or toks
        hits = [bool(w in words or w in said or difflib.get_close_matches(w, words, n=1, cutoff=0.8)) for w in toks]
        return sum(hits) * 2 >= len(hits) if most else any(hits)

    @staticmethod
    def _tool_menu(tools: list[dict]) -> str:
        out = []
        for t in tools:
            f = t.get("function") or {}
            out.append(f"{f.get('name')} ({re.sub(r'\s+', ' ', f.get('description', ''))[:90]})")
        return "; ".join(out)

    @staticmethod
    def _call_sig(name: str, args: dict) -> str:
        clean = {k: normalize(str(v)) for k, v in (args or {}).items() if v not in (None, "")}
        return name + json.dumps(clean, sort_keys=True)

    def _tool_results(self, messages: list[dict]) -> dict[str, str]:
        """Chamada (ferramenta + argumentos) -> o que ela devolveu, nesta conversa e nas recentes."""
        out: dict[str, str] = {}
        queue: list[str] = []
        for m in messages:
            if m.get("role") == "assistant" and m.get("tool_calls"):
                queue = []
                for c in m["tool_calls"]:
                    fn = c.get("function") or {}
                    a = fn.get("arguments") or {}
                    if isinstance(a, str):
                        try:
                            a = json.loads(a)
                        except Exception:
                            a = {}
                    queue.append(self._call_sig(fn.get("name", ""), a))
            elif m.get("role") == "tool" and queue:
                out[queue.pop(0)] = str(m.get("content", ""))
        return out

    @staticmethod
    def _previous_exchange(messages: list[dict]) -> tuple[str, str]:
        """(ultima resposta do Donnie, pedido do usuario que veio antes dela), sem contar o pedido atual."""
        answer = ""
        for i in range(len(messages) - 2, 0, -1):
            m = messages[i]
            if not answer and m.get("role") == "assistant" and (m.get("content") or "").strip() and not m.get("tool_calls"):
                answer = m["content"]
            elif answer and m.get("role") == "user" and not str(m.get("content", "")).startswith("[aviso"):
                return answer, str(m.get("content", ""))
        return answer, ""

    @staticmethod
    def _last_tool(messages: list[dict]) -> str:
        for m in reversed(messages):
            if m.get("role") == "assistant" and m.get("tool_calls"):
                return ((m["tool_calls"][-1].get("function") or {}).get("name")) or ""
        return ""

    def _save_turn(self, turn: str, text: str, messages: list[dict], start: int, answer: str) -> None:
        msgs = [dict(m) for m in messages[start:]]
        if msgs and msgs[0].get("role") == "user":
            msgs[0]["content"] = text  # sem a linha de contexto (hora velha confundiria depois)
        self.brain.add_turn(turn, [*msgs, {"role": "assistant", "content": answer}])
