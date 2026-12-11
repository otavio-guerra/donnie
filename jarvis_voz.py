"""Donnie por voz, sempre ouvindo (motor).

Fica escutando o microfone. Quando ouve "Donnie" ("oi Donnie", "bom dia
Donnie", "fala Donnie, tudo bem?"), responde com o modelo local do Ollama e
fala a resposta com a voz configurada no OpenJarvis (ElevenLabs). Depois de
responder, escuta mais alguns segundos para continuar a conversa sem repetir
"Donnie".

O painel visual (jarvis_painel.py) usa a classe Assistant daqui. Rodando este
arquivo direto, o Donnie funciona sem janela.

Ligar:   Iniciar_Jarvis.vbs  (abre o painel; tambem roda ao entrar no Windows)
Parar:   Parar_Jarvis.cmd    (cria o arquivo PARAR; o assistente encerra sozinho)
Ajustes: ajustes.json        (salvo pelo painel)
Log:     jarvis_voz.log
"""

from __future__ import annotations

from nucleo import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)
from partes.modos import ModosMixin  # noqa: E402
from partes.bomdia import BomDiaMixin  # noqa: E402
from agente.conversa import ConversaMixin  # noqa: E402
from agente.travas import TravasMixin  # noqa: E402
from agente.loop import AgenteMixin  # noqa: E402
from partes.voz import VozMixin  # noqa: E402
from audio import Mic, Speaker  # noqa: E402,F401


# ---------------------------------------------------------------- assistente
class Assistant(ModosMixin, BomDiaMixin, ConversaMixin, TravasMixin, AgenteMixin, VozMixin):
    """Motor de voz. Chama on_event(tipo, dados) a cada mudanca de estado."""

    def __init__(self, on_event: Callable[[str, object], None] | None = None) -> None:
        self.on_event = on_event or (lambda kind, data: None)
        self.settings = load_settings()
        # o aprendizado so comeca ligado se o usuario pediu inicio automatico
        self.settings["learning"] = bool(self.settings.get("learning_autostart"))
        self._reload_mic = False
        self._reload_whisper = False
        self.last_stt_ts = 0.0
        self.whisper_name = ""
        self.tts = None  # definido no setup (o painel pode perguntar antes)
        self.voice_id = ""
        # --- modos
        self.mode = "normal"
        self.mode_auto = False  # True quando entrou sozinho (ex.: jogo em tela cheia)
        self.recording = None  # gravacao de reuniao/aula em andamento
        self.pc_audio = None
        self.finalizing = ""  # texto de progresso enquanto gera a ata
        self._stt_lock = threading.Lock()
        self.settings["_mode_no_learning"] = False
        self.default_model = "qwen3:4b-instruct-2507-q4_K_M"
        from voz_aprendizado import Learner

        from eventos import EventLog

        db = __import__("oj_compat").data_dir() / "memory.db"
        self.events = EventLog(db)
        self.learner = Learner(
            db, self.settings, model_fn=lambda: self.default_model,
            busy_fn=lambda: self.state not in (AGUARDANDO, PAUSADO),
            on_consolidated=self._on_consolidated)
        from acoes import Actions

        self.actions = Actions(self, db, db.parent)
        self._awaiting = None  # acao esperando "sim" ou "nao"
        self._paused: dict | None = None  # conversa com ferramentas parada esperando essa confirmacao
        self._turn_lock = threading.RLock()  # voz e texto (app) nunca respondem ao mesmo tempo
        from mcp_cliente import MCPHub

        self.mcp = MCPHub(self.settings)  # Desigma e outros servidores MCP, ligados so quando citados
        self.level = 0.0
        self.state = INICIANDO
        from cerebro import Brain

        self.brain = Brain(db.parent / "memoria_trabalho.json")  # conversa + acoes + tarefa em andamento
        from mente import Mind

        self.mind = Mind(self, db, db.parent)  # memoria longa, reflexao, curiosidade, propostas
        from evolucao import Evolution

        self.evolution = Evolution(self, self.mind)  # propostas viram codigo so com a sua aprovacao
        from revisao import Reviews

        self.reviews = Reviews(db, db.parent)  # mudancas dos agentes: copia separada + sua revisao
        t = self.brain.task
        if t and str(t.get("question", "")).startswith("Posso"):
            # o "Posso ...?" de antes de reiniciar/travar nao vale mais: nada foi feito
            t["log"] = (t.get("log") or []) + ["(o Donnie reiniciou antes da confirmacao: NADA foi feito)"]
            t["question"], t["done"] = "", True
            self.brain.save()
        self.force_listen = threading.Event()
        self._stop = threading.Event()
        self._speaking = False
        # o som pausa enquanto ele fala ou ouve (para o "para" ser entendido)
        self.alarm = alarme.Alarm(on_end=self._alarm_ended,
                                  hold=lambda: self.state in (FALANDO, OUVINDO) or self.force_listen.is_set())

    # -- alarme (toca ate mandar parar)
    def start_alarm(self, label: str) -> None:
        if not self.alarm.ring(label):
            return
        self.events.add("acao", f"{label} tocando", "Diga “para” ou “soneca”, ou toque em Parar no painel.",
                        pending=True, source="alarme")
        self.on_event("alarm", label)
        h, m = time.localtime().tm_hour, time.localtime().tm_min
        why = re.search(r"\((.+)\)$", label)
        hora_dita = f"{h} e {m}" if m else f"{h} {'hora' if h == 1 else 'horas'}"
        self.say_async(f"Alarme! São {hora_dita}." + (f" {why.group(1).capitalize()}." if why else ""))

    def _alarm_ended(self, label: str, reason: str) -> None:
        self.events.resolve_kind("acao", "alarme")
        self.on_event("alarm", None)
        if reason == "sem_resposta":
            self.events.add("acao", f"{label}: ninguém desligou", f"Toquei {alarme.RING_MAX_S // 60} minutos e parei sozinho.",
                            pending=True, source="lembrete")

    def alarm_command(self, text: str) -> bool:
        """Enquanto o alarme toca: 'para', 'ja acordei', 'soneca', 'mais 10 minutos' (com ou sem o nome)."""
        if not self.alarm.ringing:
            return False
        cmd = alarme.command(normalize(strip_wake(text, self.wake_re)))
        if not cmd:
            return False
        if cmd[0] == "soneca":
            self.snooze_alarm(cmd[1])
        else:
            self.stop_alarm()
        return True

    def stop_alarm(self) -> None:
        if self.alarm.stop("parado"):
            log.info("alarme desligado")
            self.say_async("Alarme desligado.")

    def snooze_alarm(self, minutes: int = alarme.SNOOZE_DEFAULT) -> None:
        label = self.alarm.stop("soneca")
        if label:
            self.actions.snooze(label, int(minutes))
            log.info("soneca de %s min", minutes)
            self.say_async(f"Soneca de {int(minutes)} minuto{'s' if int(minutes) != 1 else ''}.")

    # -- controle vindo do painel
    def update_setting(self, key: str, value) -> None:
        self.settings[key] = value
        saved = dict(self.settings)
        saved["learning"] = False  # nunca religa sozinho na proxima vez sem autostart
        save_settings(saved)
        if key == "muted":
            self._set_state(PAUSADO if value else AGUARDANDO)
        elif key == "mic_device":
            self._reload_mic = True
        elif key in ("whisper_model", "whisper_threads", "stt_engine"):
            self._reload_whisper = True
        elif key == "learning":
            log.info("aprendizado passivo %s pelo usuario", "LIGADO" if value else "desligado")
        self._log_setting(key, value)

    def stop(self) -> None:
        rec, self.recording = self.recording, None
        if rec and rec.segments:  # desligando no meio de uma gravacao: salva a transcricao na hora
            try:
                import modos

                base = __import__("oj_compat").data_dir()
                path, _ = modos.save(rec, {"titulo": f"{rec.kind} interrompida",
                                           "resumo": "O Donnie foi desligado durante a gravação. "
                                                     "A transcrição completa está no arquivo ao lado."}, base)
                self.events.add("modo", "Gravação salva ao desligar",
                                "A ata não foi gerada, mas a transcrição está guardada.", pending=True,
                                meta={"path": str(path)})
            except Exception:
                log.exception("salvar gravacao ao desligar")
        self._stop.set()
        self.learner.stop()
        self.interrupt_speech()
        try:
            self.mcp.stop_all()
        except Exception:
            pass

    # -- identidade
    @property
    def name(self) -> str:
        return (self.settings.get("wake_word") or "Donnie").strip()

    @property
    def wake_re(self) -> re.Pattern:
        key = (self.name, tuple(self.settings.get("wake_extras") or []))
        if getattr(self, "_wake_key", None) != key:
            self._wake_key, self._wake_rx = key, build_wake_re(*key[:1], list(key[1]))
        return self._wake_rx

    def _fix_wake(self, text: str) -> str:
        """Nome escrito parecido pelo reconhecimento ("Jervis", "Járvis", "Djarvis") vira o nome certo.
        So nas 4 primeiras palavras (onde a gente chama) e com som bem parecido, para nao pegar conversa."""
        if self.wake_re.search(normalize(text)):
            return text
        import difflib

        target = normalize(self.name)
        words = text.split()
        for i, w in enumerate(words[:4]):
            n = normalize(w)
            if len(n) >= 4 and difflib.SequenceMatcher(None, n, target).ratio() >= 0.72:
                log.info("nome reconhecido por aproximacao: %r", n)
                words[i] = re.sub(r"[\w-]+", self.name, w, count=1)
                return " ".join(words)
        return text

    # -- sons e registro
    def sound(self, event: str) -> None:
        import sons

        if self.opt("sounds", True) is False and event not in ("modo_on", "modo_off", "feito"):
            return
        sons.play(self.settings.get("sound_pack", "vidro"), event,
                  float(self.settings.get("sound_volume", 0.55)))

    def _on_consolidated(self, added: int, reinforced: int, secs: float) -> None:
        detail = f"{added} novos e {reinforced} reforçados, em {secs:.0f} s."
        self.events.add("aprendizado", "Analisei como você fala", detail)
        if added:
            self.events.resolve_kind("aprendizado", "revisao")
            self.events.add("aprendizado", f"Revise {added} {'coisa nova' if added == 1 else 'coisas novas'} que aprendi",
                            "Abra Memória para conferir, editar ou apagar.", source="revisao", pending=True)

    def _log_setting(self, key: str, value) -> None:
        labels = {
            "muted": ("Microfone pausado" if value else "Microfone ligado", ""),
            "mic_device": ("Microfone trocado", str(value) or "Padrão do Windows"),
            "whisper_model": ("Reconhecimento trocado", "Preciso" if value == "small" else "Rápido"),
            "model": ("Modelo de resposta trocado", str(value) or "Padrão do Donnie"),
            "learning": ("Aprendizado ligado" if value else "Aprendizado desligado", ""),
        }
        if key in labels:
            title, detail = labels[key]
            self.events.add("sistema", title, detail)

    def should_stop(self) -> bool:
        return self._stop.is_set() or STOP_FILE.exists()

    def listen_now(self) -> None:
        """Botao 'Falar agora': o proximo som vira pedido, sem precisar dizer Donnie."""
        self.force_listen.set()
        self._warm_model()
        if self.settings.get("beep", True):
            self.sound("ativou")
        self._set_state(OUVINDO)

    def interrupt_speech(self) -> None:
        self._interrupt = True
        if self._speaking:
            try:
                sd.stop()
            except Exception:
                pass

    def clear_history(self) -> None:
        self.brain.clear()
        self.on_event("info", "Conversa reiniciada")

    # -- internos
    def _set_state(self, state: str) -> None:
        self.state = state
        self.on_event("state", state)

    def _idle_state(self) -> str:
        return PAUSADO if self.settings["muted"] else AGUARDANDO

    def run(self) -> None:
        if STOP_FILE.exists():
            STOP_FILE.unlink()
        self._set_state(INICIANDO)
        try:
            self.setup()
        except Exception as e:
            log.exception("falha ao iniciar")
            self.on_event("info", f"Falha ao iniciar: {e}")
            self.events.add("erro", "O Donnie não conseguiu ligar", str(e))
            self._set_state(ERRO)
            return
        log.info("pronto: diga 'Donnie'")
        self._warm_model()  # ja carrega o modelo na placa: a 1a resposta nao espera ~18 s
        self.on_event("info", f"Pronto. Diga \"{self.name}\".")
        prev = self.events.list(limit=1, kind="sistema")
        if not (prev and prev[0]["title"] == "Donnie ligado" and time.time() - prev[0]["ts"] < 1800):
            self.events.add("sistema", "Donnie ligado",  # religou em menos de 30 min: nao repete no feed
                            f"Modelo {self.settings.get('model') or self.default_model}, "
                            f"reconhecimento {'preciso' if self.whisper_name == 'small' else 'rápido'}.")
        if self.settings.get("sound_ready", False):
            self.sound("pronto")
        self._set_state(self._idle_state())
        threading.Thread(target=self.learner.run, name="aprendizado", daemon=True).start()
        threading.Thread(target=self._watch_fullscreen, name="vigia-jogo", daemon=True).start()
        threading.Thread(target=self._watch_briefing, name="vigia-bom-dia", daemon=True).start()
        threading.Thread(target=self.actions.run_reminders, name="lembretes", daemon=True).start()
        threading.Thread(target=self.mind.run, name="mente", daemon=True).start()
        if self.settings.get("hotkey", True):
            import modos

            modos.Hotkey(self.listen_now)  # Ctrl+Alt+J: aperte para falar

        while not self.should_stop():
            try:
                self._apply_reloads()
            except Exception as e:
                log.exception("falha ao recarregar")
                self.on_event("info", f"Falha ao trocar: {e}")
                self._set_state(ERRO)
                time.sleep(2)
                continue
            forced = self.force_listen.is_set()

            def started() -> None:
                if self.force_listen.is_set():
                    self._set_state(OUVINDO)

            audio = self.mic.next_utterance(
                timeout=8.0 if forced else 0.5, on_start=started,
                max_s=None if forced or self.recording is not None else 8.0
            )
            # o botao pode ter sido apertado enquanto ja estava ouvindo
            forced = forced or self.force_listen.is_set()
            if audio is None:
                if forced:
                    self.force_listen.clear()
                    self._set_state(self._idle_state())
                continue
            if forced:
                self.force_listen.clear()
                self._set_state(ENTENDENDO)
                self._converse(self._log_heard(self._transcribe(audio)))
                self._set_state(self._idle_state())
                continue

            # modo Jogo: nao transcreve nada (CPU livre); so o atalho Ctrl+Alt+J faz ele ouvir
            if self.mode == "jogo" and self.opt("wake", False) is False and not self.alarm.ringing:
                continue
            rec = self.recording
            if rec is not None and not self.opt("capture_mic", True):
                continue  # aula so com audio do PC: o microfone fica de fora
            text = self._transcribe(audio, fast=rec is None)  # ata de reuniao/aula usa sempre o preciso
            if not text:
                continue
            text = self._fix_wake(text)  # "Jervis", "Járvis", "Charvis"... viram "Donnie"
            # alarme tocando: "para" / "soneca" valem sem o nome (frases curtas, para nao pegar a TV)
            if self.alarm.ringing and len(normalize(text).split()) <= 8 and self.alarm_command(text):
                continue
            if (rec is None and getattr(self, "parakeet", None) is not None and getattr(self, "whisper_fast", None)
                    and len(audio) < 3.5 * SAMPLE_RATE and not self.wake_re.search(normalize(text))):
                # a Parakeet detecta o idioma sozinha e um "Donnie" curto vira "J'ai" (frances):
                # confere com o Whisper leve, forcado em portugues e esperando o nome
                alt = self._fix_wake(self._whisper_text(audio, fast=True))
                if self.wake_re.search(normalize(alt)):
                    log.info("nome confirmado pelo whisper: %r -> %r", text[:30], alt[:30])
                    text = alt
            if rec is not None:
                rec.add("Você", text)
                self.on_event("rec_line", text)
                if not (self.opt("respond", False) and self.wake_re.search(normalize(text))):
                    continue  # em reuniao/aula ele so anota (a menos que a opcao responder esteja ligada)
            if self.mode == "jogo" and not self.wake_re.search(normalize(text)):
                continue
            if not self.wake_re.search(normalize(text)):
                if len(audio) < 4 * SAMPLE_RATE:  # diagnostico: so o comeco de falas curtas (onde a gente chama)
                    log.info("sem o nome: %r", " ".join(normalize(text).split()[:3]))
                self.learner.ingest(text, "ambiente")  # fala do dia a dia (so se o aprendizado estiver ligado)
                self.on_event("ambient", None)
                continue
            log.info("ouvi: %s", text)
            if self.settings.get("beep", True):
                self.sound("ativou")
            self._warm_model()  # carrega o modelo e o comeco do prompt enquanto voce ainda fala
            if len(strip_wake(text, self.wake_re)) < 2:
                self.on_event("heard", text)
                if self.settings.get("wake_reply", False):
                    self._set_state(FALANDO)
                    try:
                        self._say("Oi! Pode falar.")
                    except Exception:
                        log.exception("falha na voz")
                    self.mic.flush()
                self._set_state(OUVINDO)  # ja ouvindo: o som e a luz avisam, sem esperar uma frase falada
                audio = self.mic.next_utterance(timeout=float(self.settings["followup_s"]) or 8.0)
                if audio is not None:
                    self._set_state(ENTENDENDO)
                    self._converse(self._log_heard(self._transcribe(audio)))
            else:
                self._set_state(ENTENDENDO)
                if rec is None and getattr(self, "whisper_fast", None) and getattr(self, "parakeet", None) is None:
                    text = self._transcribe(audio) or text  # pedido junto com o nome: ouve de novo com o preciso
                self._converse(text)
            self._set_state(self._idle_state())

        log.info("encerrado")
        self.on_event("stopped", None)


def acquire_single_instance() -> socket.socket | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        return s
    except OSError:
        return None


if __name__ == "__main__":
    lock = acquire_single_instance()
    if lock is None:
        log.info("ja existe um Donnie ouvindo; saindo")
        sys.exit(0)
    Assistant(lambda kind, data: log.info("%s: %s", kind, data)).run()
