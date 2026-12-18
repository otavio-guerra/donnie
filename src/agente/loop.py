"""Loop do agente: chama o modelo, executa ferramentas, confere mentiras e promessas."""

from __future__ import annotations

from nucleo import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)
from audio import Mic, Speaker  # noqa: E402,F401


class AgenteMixin:
    """Parte da classe Assistant (metodos movidos sem alteracao)."""

    def _agent_loop(self, text: str, model: str, messages: list[dict], tools: list[dict], max_tokens: int,
                    says: list[str] | None = None, start: int = 1, turn: str = "", think: bool = False) -> str:
        """Pensa -> usa ferramentas -> le os resultados -> repete (ate 6 rodadas) -> responde.
        Se uma acao precisa do seu "sim", a conversa para ali e continua quando voce responder."""
        if not says:  # fala nova do usuario (nao e a retomada depois de um "sim"): comeca sem nada de fora
            self.actions.tainted = False
        says = says or []
        turn = turn or f"t{time.time():.3f}"
        t0 = time.monotonic()
        answer = ""
        used_tools = False
        retried_claim = False
        sp: Speaker | None = getattr(self, "_speaker", None)
        state = {"used": bool(says), "sent": any(str(s).startswith("ENVIADA") for s in says),  # retomada apos o "sim"
                 "sent_say": next((str(s) for s in says if str(s).startswith("ENVIADA")), ""),
                 "tools": {(c.get("function") or {}).get("name", "") for m in messages[start:]
                           if m.get("role") == "assistant" for c in (m.get("tool_calls") or [])}}

        prev_answer, prev_user = self._previous_exchange(messages)
        # ele tinha feito uma pergunta e o usuario respondeu algo novo (a resposta nao pode ser a mesma pergunta)
        prev_questions = [p for p in re.split(r"(?<=[.!?])\s+", prev_answer) if p.rstrip().endswith("?") and len(p) >= 20]
        user_moved_on = bool(prev_questions) and normalize(prev_user) != normalize(text)

        def repeats(s: str) -> bool:
            """A frase repete a resposta anterior mesmo depois de o usuario ter respondido algo novo?"""
            n = normalize(s)
            if not user_moved_on or len(n) < 25:
                return False
            import difflib

            return any(difflib.SequenceMatcher(None, n, normalize(p)).ratio() > 0.85 for p in prev_questions)

        def honest(s: str) -> bool:
            """A frase pode ser dita? Afirmar acao exige ferramenta; afirmar envio exige ferramenta de envio;
            e nao repete a pergunta anterior quando o usuario ja respondeu."""
            n = normalize(s)
            if SEND_RE.search(n) and not state["sent"]:
                return False
            if reply.get("mensagem") and not state["used"]:
                return False  # "responde ele que...": nada sai antes de a mensagem ir para o whatsapp
            if echoes_sent(s):
                return False
            if repeats(s):
                return False
            if tools and not state["used"] and not flags["refusal"] and REFUSAL_RE.search(n):
                return False  # "nao consigo" so sai depois de ele conferir as ferramentas
            # "tem um Brave aberto ai" -> "ta, o Brave ta aberto": repetir o estado que o usuario contou nao e
            # afirmar uma acao (so "aberto", "fechado", "pausado" ditos por ele nesta fala)
            n = " ".join(w for w in n.split() if not (ECHO_STATE_RE.fullmatch(w) and w in said_words))
            if state.get("blocked") and CLAIM_RE.search(n):
                return False  # preso na mesma ferramenta: nada de "vou verificar"
            if tools and state["used"]:
                ran = state["tools"]
                for rx, need in CLAIM_TOOL:  # fez uma acao, mas afirma outra que nao fez
                    if rx.search(n) and not ran.intersection(need):
                        return False
            return state["used"] or not tools or not CLAIM_RE.search(n)

        retried_repeat = False
        flags = {"refusal": False, "parts": False}
        said_words = set(normalize(text).split())
        from cerebro import ACTION_RE

        verbs = {m.group(0)[:4] for m in ACTION_RE.finditer(normalize(text))}
        multi = len(verbs) >= 2 and re.search(r"\b(e|depois|tambem|e depois)\b", normalize(text)) is not None
        # "responde ele dizendo que..." logo depois de ler/abrir uma conversa: contato e texto ja sabidos
        reply = wa_reply(text, messages) if any((t.get("function") or {}).get("name") == "whatsapp"
                                                for t in tools) else {}

        def echoes_sent(s: str) -> bool:
            """Depois de mandar, repetiu o texto da mensagem como se falasse com o contato ("Eu confirmo o
            churrasco, Marquinho!") sem dizer que mandou: o usuario nao entende que foi enviado."""
            m = re.search(r"“(.+?)”", state.get("sent_say") or "")
            if not m or SEND_RE.search(normalize(s)):
                return False
            toks = [w for w in normalize(m.group(1)).split() if len(w) >= 3] or normalize(m.group(1)).split()
            said = set(normalize(s).split())
            return bool(toks) and sum(w in said for w in toks) * 2 >= len(toks)

        if sp is not None:  # frase dizendo que fez algo so sai da boca dele se a acao rodou mesmo
            sp.gate = honest
        for _step in range(7):
            if flags.pop("force_now", False):  # modelo grande: a ferramenta e obvia, chama sem gastar outra chamada
                msg = {"role": "assistant", "content": "", "cloud": True}
            else:
                msg = self._chat(model, messages, tools, max_tokens, think=think,
                                 on_text=sp.feed if sp is not None else None)
            # modelo grande da nuvem: dispensa as travas de "adivinhar a ferramenta" feitas para o de 4B
            # (elas custam uma chamada a mais e o limite gratis e 8 mil tokens/min); honestidade continua valendo
            big = bool(msg.pop("cloud", False))
            if msg.get("thinking"):
                log.info("pensou (%.1fs): %s", time.monotonic() - t0, re.sub(r"\s+", " ", msg["thinking"])[:400])
            calls = (msg.get("tool_calls") or [])[:5]
            if not calls and flags.get("force") and flags["force"] not in state["tools"]:
                # avisado, ainda assim nao chamou a ferramenta de leitura obvia: o Donnie chama por ele
                log.warning("chamando %s pelo modelo (ele insistiu em nao chamar)", flags["force"])
                forced = flags.pop("force")
                calls = [{"function": {"name": forced, "arguments": force_args(forced, flags.pop("force_text", text))}}]
                msg = {"role": "assistant", "content": ""}
                if sp is not None:
                    sp.drop_held()
            if not calls and reply.get("mensagem") and not state["used"]:
                # respondeu em voz alta ("Confirmo o churrasco!") em vez de mandar: o Donnie chama o whatsapp
                # com o contato da conversa e o texto que o usuario disse (enviar continua pedindo o "sim")
                log.warning("responder a conversa %r sem chamar o whatsapp: chamando por ele (%r)",
                            reply["destino"], (msg.get("content") or "")[:80])
                calls = [{"function": {"name": "whatsapp", "arguments": dict(reply)}}]
                msg = {"role": "assistant", "content": ""}
                if sp is not None:
                    sp.drop_held()
            if not calls:
                answer = self._clean(msg.get("content"))
                if echoes_sent(answer):
                    log.warning("repetiu a mensagem enviada como resposta: %r", answer[:120])
                    answer = re.sub(r"^ENVIADA:\s*", "", state["sent_say"])
                    answer = answer[:1].upper() + answer[1:]
                    if sp is not None:
                        sp.drop_held()
                        sp.say(answer)
                    break
                rep = bool(tools) and any(repeats(s) for s in re.split(r"(?<=[.!?])\s+", answer))
                if rep and not retried_repeat:
                    # perguntou de novo a mesma coisa, mas o usuario ja respondeu: usa a resposta dele
                    retried_repeat = True
                    log.warning("resposta repetida depois de o usuario responder: %r", answer[:120])
                    if sp is not None:
                        sp.drop_held()
                    messages.append({"role": "user", "content": (
                        f"[aviso do sistema] (Sua resposta seria: \"{answer[:200]}\" e NAO foi dita.) " f"Voce repetiu a resposta anterior, mas o usuario JA respondeu: \"{text}\". "
                        "Use essa resposta: se e a informacao que faltava, chame a ferramenta de novo passando-a no "
                        "parametro certo. Se a ferramenta nao tem como receber essa informacao, diga com sinceridade, "
                        "em uma frase, que essa parte voce ainda nao consegue fazer.")})
                    think = True
                    continue
                if rep:
                    tool = self._last_tool(messages) or "conversa"
                    self.mind.report_problem("resposta_repetida", tool, (
                        f"Eu perguntei: \"{prev_answer[:200]}\". O usuario respondeu: \"{text[:200]}\". "
                        f"Mesmo assim respondi de novo: \"{answer[:200]}\" (ultima ferramenta: {tool})."))
                    answer = (f"Entendi “{text[:80]}”, mas não estou conseguindo usar essa informação aqui. "
                              "Anotei isso como um problema meu e já deixei uma correção pronta para você aprovar.")
                    if sp is not None:
                        sp.drop_held()
                        sp.say(answer)
                    break
                names = {(t.get("function") or {}).get("name") for t in tools}
                hint = next((h for h, rx in TOOL_HINTS if h in names and not state["used"]
                             and rx.search(normalize(text))), None)
                refused = not state["used"] and REFUSAL_RE.search(normalize(answer))
                if big and hint and not flags["refusal"] and forceable(hint, text):
                    # o modelo grande perguntou/recusou algo que uma ferramenta de leitura resolve: chama direto
                    flags["refusal"], flags["force"], flags["force_now"] = True, hint, True
                    log.warning("chamando %s direto (o modelo da nuvem nao chamou): %r", hint, answer[:120])
                    if sp is not None:
                        sp.drop_held()
                    continue
                if tools and not flags["refusal"] and (refused or (hint and not big)):  # grande: so se recusou
                    # disse que nao consegue, ou o pedido e claramente de uma ferramenta que ele nao usou
                    flags["refusal"] = True
                    if forceable(hint, text):
                        flags["force"] = hint
                    log.warning("conferindo ferramentas (%s): %r", hint or "recusa", answer[:120])
                    if sp is not None:
                        sp.drop_held()
                    messages.append({"role": "user", "content": (
                        f"[aviso do sistema] (Sua resposta seria: \"{answer[:200]}\" e NAO foi dita.) " +
                        (f"Esse pedido parece ser para a ferramenta {hint}"
                         f" ({self._tool_menu([t for t in tools if (t.get('function') or {}).get('name') == hint])})."
                         " Se for, chame-a agora em vez de pedir algo ao usuario. Se nao for, repita sua resposta.")
                        if hint else
                        ("Antes de dizer que nao consegue, confira suas ferramentas: "
                         + self._tool_menu(tools) + ". Se alguma faz o que o usuario pediu, mesmo que em parte, chame"
                         " agora. Se nenhuma faz, repita sua resposta."))})
                    think = True
                    continue
                if multi and not big and not flags["parts"] and state["used"] and "criar_rotina" not in state["tools"]:
                    done = {(m.get("tool_calls") or [{}])[0].get("function", {}).get("name") for m in messages
                            if m.get("role") == "assistant" and m.get("tool_calls")}
                    n_calls = sum(len(m.get("tool_calls") or []) for m in messages[start:] if m.get("role") == "assistant")
                    if n_calls < len(verbs):
                        # "abre o Spotify E aumenta o volume": fez menos acoes do que o pedido tinha
                        flags["parts"] = True
                        if sp is not None:
                            sp.drop_held()
                        messages.append({"role": "user", "content": (
                            f"[aviso do sistema] (Sua resposta seria: \"{answer[:200]}\" e NAO foi dita.) " f"O pedido tinha mais de uma parte: \"{text}\". Voce ja usou: "
                            f"{', '.join(sorted(x for x in done if x))}. Se faltou alguma parte, chame a ferramenta"
                            " dela agora. Se nao faltou nada, repita sua resposta final.")})
                        continue
                lie = bool(tools) and not honest(answer)
                if lie and not retried_claim:
                    # disse que fez algo sem chamar nenhuma ferramenta (ex.: "mensagem enviada"): corrige
                    retried_claim = True
                    log.warning("resposta afirmou uma acao sem ferramenta: %r", answer)
                    if sp is not None:
                        sp.drop_held()
                    messages.append({"role": "user", "content": (
                        f"[aviso do sistema] (Sua resposta seria: \"{answer[:200]}\" e NAO foi dita.) " "Voce disse que fez uma acao, mas nao chamou nenhuma ferramenta, entao "
                        "NADA foi feito. Suas ferramentas: " + self._tool_menu(tools) + ". Se uma delas faz o que o"
                        " usuario pediu, chame agora (se faltar uma informacao obrigatoria, pergunte). "
                        "Se nao existe ferramenta para isso, diga com sinceridade que ainda nao consegue fazer isso. "
                        "Se nao era uma acao, repita sua resposta.")})
                    think = True
                    continue
                cand, src = (hint, text) if hint and hint not in state["tools"] and forceable(hint, text) else (None, text)
                named = re.search(r"\bferramenta\s+([a-z_]+)", answer.lower())  # "chamando a ferramenta whatsapp"
                if lie and not cand and named and named.group(1) in names and named.group(1) not in state["tools"]:
                    # escreveu a chamada em vez de fazer: argumentos desta fala ou do pedido anterior ("Nao posso?")
                    cand = named.group(1)
                    src = text if forceable(cand, text) else prev_user
                    cand = cand if forceable(cand, src) else None
                if lie and cand and not flags.get("forced_once"):
                    # prometeu ("vou ver o tempo") e nao chamou, mas a ferramenta e obvia: o Donnie chama
                    flags["force"], flags["force_text"], flags["forced_once"] = cand, src, True
                    log.warning("prometeu sem chamar; chamando %s por ele", cand)
                    if sp is not None:
                        sp.drop_held()
                    continue
                if lie:  # insistiu na mentira: troca por uma frase honesta
                    log.warning("segunda resposta ainda afirmava uma acao nao feita: %r", answer)
                    real = [re.sub(r"^(ERRO|PRECISA ENTRAR|ENVIADA):\s*", "", s) for s in says if s]
                    answer = (real[-1] if real else  # o que a ferramenta disse de verdade (erro, QR code...)
                              "Não mandei nenhuma mensagem ainda. Se quiser, peça de novo e eu confirmo antes de enviar."
                              if SEND_RE.search(normalize(answer)) else "Isso eu ainda não consigo fazer por aqui.")
                    if sp is not None:
                        sp.drop_held()
                        sp.say(answer)
                break
            calls = self._as_routine(text, calls, tools, state)
            calls = self._as_list(text, calls, tools)
            calls = self._as_notif(text, calls, tools)
            calls = self._as_chat_read(text, calls, tools)
            calls = self._as_reply(reply, calls)
            state["used"] = True
            state["tools"].update((c.get("function") or {}).get("name", "") for c in calls)
            if any(re.search(r"(enviar|mensagem|send|message|mcp_)", (c.get("function") or {}).get("name", ""))
                   for c in calls):
                state["sent"] = True
            if sp is not None:
                sp.release_held()
            if not used_tools:
                used_tools = True
                self.brain.start_task(text)
            think = False  # so pensa de novo se algo der errado
            earlier = self._tool_results(messages)  # o que cada chamada (ferramenta + argumentos) ja devolveu
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            for i, call in enumerate(calls):
                fn = call.get("function") or {}
                name = fn.get("name", "")
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}
                log.info("acao: %s %s", name, args)
                dropped = []
                for key in GROUNDED.get(name, ()):
                    # so a fala de agora: a mensagem do usuario tambem leva o contexto (data e hora atuais)
                    said_time = key in ("em_minutos", "horario") and TIME_SAID_RE.search(normalize(alarm_text(text)))
                    if key in ("em_minutos", "horario") and args.get(key) and not said_time:
                        log.warning("%s=%r sem nenhum horario dito pelo usuario: ignorado", key, args[key])
                        args = {k: v for k, v in args.items() if k != key}
                    elif (key not in ("em_minutos", "horario") and args.get(key)
                          and not self._grounded(str(args[key]), messages, most=key in ("mensagem", "itens"))):
                        log.warning("%s=%r nao apareceu na conversa: ignorado (inventado?)", key, args[key])
                        dropped.append(f"{key}={str(args[key])[:80]!r}")
                        args = {k: v for k, v in args.items() if k != key}
                sig = self._call_sig(name, args)
                before = earlier.get(sig)
                if before is not None and FAIL_RE.search(normalize(before)):
                    # mesma chamada, mesmos argumentos, ja falhou: repetir nao muda nada
                    self.mind.report_problem("chamada_repetida", name, (
                        f"Pedido do usuario: \"{text[:200]}\". Chamei {name}({args}) de novo e ela ja tinha devolvido: "
                        f"\"{before[:200]}\"."))
                    result = (f"REPETIDA: voce ja chamou {name} com esses mesmos argumentos e o resultado foi: "
                              f"\"{before[:300]}\". Repetir nao muda nada. Se o usuario ja deu a informacao que faltava,"
                              " passe-a nos argumentos. Se nao ha como, diga ao usuario com sinceridade o que falta.")
                    says.append("(" + result[:60])
                    messages.append({"role": "tool", "tool_name": name, "content": result})
                    state["blocked"] = name
                    think = True
                    continue
                res = self.actions.handle(name, args)
                if res.get("confirm"):
                    # para aqui: pergunta "Posso ...?" e guarda a conversa para continuar depois do sim/nao
                    for later in calls[i + 1:]:
                        messages.append({"role": "tool", "tool_name": (later.get("function") or {}).get("name", ""),
                                         "content": "Nao executada: aguardando a confirmacao da acao anterior."})
                    self._awaiting = res["confirm"]
                    self._paused = {"eid": res["confirm"], "text": text, "model": model, "messages": messages,
                                    "tools": tools, "max_tokens": max_tokens, "tool_name": name, "says": says,
                                    "start": start, "turn": turn, "args": args}
                    answer = " ".join([*says, res["say"]])
                    if sp is not None:
                        sp.say(res["say"])  # "Posso ...?"
                    self.brain.log_action(name, args, "esperando confirmacao")
                    self.brain.end_task(answer, waiting=True)
                    self._save_turn(turn, text, messages, start, answer)
                    return answer
                result = str(res["say"])
                if name == "whatsapp" and result.startswith("ENVIADA"):
                    state["sent"] = True  # so agora "mandei a mensagem" e verdade
                    state["sent_say"] = result
                says.append(result)
                self.brain.log_action(name, args, result)
                note = (f"\n(Nao usei {', '.join(dropped)}: o usuario nao disse isso. Se faltar essa informacao, "
                        "pergunte a ele; nunca invente.)" if dropped else "")
                messages.append({"role": "tool", "tool_name": name, "content": result[:3000] + note})
                if FAIL_RE.search(normalize(result)):
                    think = True  # deu errado: pondera antes da proxima tentativa
        else:
            answer = ""
        if not answer:  # sem frase final do modelo: fala os resultados das acoes
            answer = (" ".join(s for s in says if not s.startswith(("ERRO", "(")))
                      or "Não entendi direito. Pode falar de outro jeito?")  # nunca finge que fez
        if state.get("blocked") and (CLAIM_RE.search(normalize(answer)) or repeats(answer)):
            # ficou preso na mesma ferramenta e ainda promete: fala a verdade (a correcao ja esta proposta)
            answer = (f"Entendi “{text[:80]}”, mas não estou conseguindo usar isso na ferramenta "
                      f"{state['blocked']}. Anotei como um problema meu e deixei uma correção pronta para você "
                      "aprovar em Mente, Evolução.")
            if sp is not None:
                sp.drop_held()
                sp.say(answer)
        log.info("modelo %s respondeu em %.1fs", model, time.monotonic() - t0)
        if used_tools or self.brain.waiting:
            self.brain.end_task(answer, waiting=False)
        self._save_turn(turn, text, messages, start, answer)
        return answer

    def ask_text(self, text: str, speak: bool = False, via: str = "texto") -> str:
        """Pedido digitado no app: mesmo cerebro, mesmas ferramentas; fala a resposta so se voce quiser."""
        with self._turn_lock:
            self.on_event("heard", text)
            t0 = time.monotonic()
            self._set_state(PENSANDO)
            sp = Speaker(self) if speak else None
            try:
                said = normalize(text)
                if self._awaiting and (YES_RE.search(said) or NO_RE.search(said)):
                    eid, self._awaiting = self._awaiting, None
                    answer = self.resolve_pending(eid, bool(YES_RE.search(said) and not NO_RE.search(said)))
                else:
                    self._speaker = sp
                    answer = self._ask(text)
            except Exception as e:
                log.exception("pedido digitado")
                self.events.add("erro", "Não consegui responder", f"Pedido: {text}\nMotivo: {e}")
                answer = self._brain_error(e)
            finally:
                self._speaker = None
            if sp is not None:
                sp.say_if_silent(answer)
                sp.finish()
            self.on_event("answer", answer)
            self.events.add("conversa", text, answer, meta={"model": self.settings.get("model") or self.default_model,
                                                            "secs": round(time.monotonic() - t0, 1), "via": via})
            self._set_state(self._idle_state())
            return answer

    def resolve_pending(self, eid: int, ok: bool) -> str:
        """Seu "sim"/"nao" para uma acao: executa (ou nao) e, se fazia parte de um pedido maior, continua."""
        answer = self.actions.approve(eid, ok)
        p = self._paused
        if not p or p["eid"] != int(eid):
            return answer
        self._paused = None
        result = answer if ok else "O usuario recusou esta acao; nao insista."
        p["messages"].append({"role": "tool", "tool_name": p["tool_name"], "content": str(result)[:3000]})
        self.brain.log_action(p["tool_name"], p.get("args") or {}, result)
        if not ok:
            self.brain.end_task(answer, waiting=False)
            self._save_turn(p["turn"], p["text"], p["messages"], p["start"], answer)
            return answer
        try:
            return self._agent_loop(p["text"], p["model"], p["messages"], p["tools"], p["max_tokens"],
                                    says=[*p["says"], answer], start=p["start"], turn=p["turn"])
        except Exception:
            log.exception("continuando depois da confirmacao")
            return answer
