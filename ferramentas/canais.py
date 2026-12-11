"""Canais (Twitch, Kick, YouTube) e palavras aprendidas."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class CanaisMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

    # ------------------------------------------------ canais (Twitch, Kick, YouTube)
    def _history_channels(self, host: str) -> dict[str, int]:
        """Canais desse site que voce ja visitou (historico local do Brave/Chrome/Edge; nada sai do PC)."""
        if getattr(self, "_hist_t", {}).get(host, 0) > time.time() - 300:
            return self._hist[host]
        rx = re.compile(CHANNEL_SITES[host][0], re.I)
        found: dict[str, int] = {}
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        roots = [local / "BraveSoftware/Brave-Browser/User Data", local / "Google/Chrome/User Data",
                 local / "Microsoft/Edge/User Data"]
        import tempfile

        for root in roots:
            for hist in list(root.glob("*/History"))[:6] if root.exists() else []:
                try:
                    tmp = Path(tempfile.gettempdir()) / f"jarvis_hist_{os.getpid()}.db"
                    shutil.copy2(hist, tmp)  # copia: o navegador aberto trava o original
                    c = sqlite3.connect(tmp)
                    for url, n in c.execute("SELECT url, visit_count FROM urls WHERE url LIKE ? "
                                            "ORDER BY last_visit_time DESC LIMIT 3000", (f"%{host}/%",)):
                        m = rx.search(url)
                        if m and m.group(1).lower() not in NOT_CHANNELS:
                            found[m.group(1)] = found.get(m.group(1), 0) + int(n or 1)
                    c.close()
                    tmp.unlink(missing_ok=True)
                except Exception as e:
                    log.info("historico %s: %s", hist, e)
        # paginas que o proprio Donnie abriu por palpite nao provam nada (ex.: "fobigan" ouvido errado)
        try:
            with self._db() as c:
                for (detail,) in c.execute("SELECT detail FROM jarvis_events WHERE detail LIKE ?", (f"%{host}/%",)):
                    m = rx.search(detail or "")
                    if m and m.group(1) in found:
                        found[m.group(1)] -= 1
            found = {k: v for k, v in found.items() if v > 0}
        except Exception:
            log.exception("filtrando o historico")
        self._hist ={**getattr(self, "_hist", {}), host: found}
        self._hist_t = {**getattr(self, "_hist_t", {}), host: time.time()}
        return found

    @staticmethod
    def _web_channels(host: str, name: str) -> list[str]:
        """Busca rapida na web pelo canal (so o nome ouvido vai na busca)."""
        q = urllib.parse.quote(f"{name} {host.split('.')[0]}")
        req = urllib.request.Request(f"https://html.duckduckgo.com/html/?q={q}",
                                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        try:
            with urllib.request.urlopen(req, timeout=6) as r:
                html = urllib.parse.unquote(r.read().decode("utf-8", "ignore"))
        except Exception as e:
            log.info("busca de canal falhou: %s", e)
            return []
        out = []
        for m in re.finditer(CHANNEL_SITES[host][0], html, re.I):
            h = m.group(1)
            if h.lower() not in NOT_CHANNELS and h not in out:
                out.append(h)
        return out[:10]

    def resolve_channel(self, url: str) -> tuple[str, str]:
        """O nome veio do reconhecimento de voz e pode estar errado: confere antes de abrir.
        Ordem: nomes que voce ja usou -> seu historico -> busca na web -> pagina de busca do site."""
        host = next((h for h in CHANNEL_SITES if h in url.lower()), None)
        if not host:
            return url, ""
        m = re.search(CHANNEL_SITES[host][0], url, re.I)
        if not m or m.group(1).lower() in NOT_CHANNELS:
            return url, ""
        heard = m.group(1)
        build = CHANNEL_SITES[host][1]
        vocab = list(self.settings.get("vocab") or [])
        hist = self._history_channels(host)
        exact = next((h for h in [*vocab, *hist] if h.lower() == heard.lower()), None)
        if exact:
            return build.format(exact), ""

        def best(cands):
            scored = sorted(((sounds_like(heard, c), c) for c in cands), reverse=True)
            return scored[0] if scored else (0.0, "")

        score, name = best([*vocab, *hist])
        source = "pelo seu histórico"
        if score < 0.72:
            web = self._web_channels(host, heard.replace("_", " "))
            wscore, wname = best(web)
            if wscore > score:
                score, name, source = wscore, wname, "numa busca na web"
        log.info("canal: ouvi %r -> %r (%.2f, %s)", heard, name, score, source)
        if score >= 0.72:
            self.learn_word(name)
            return build.format(name), f"(Entendi “{heard}”, mas o canal certo é {name}; achei {source}.)"
        if host == "twitch.tv":
            return (f"https://www.twitch.tv/search?term={urllib.parse.quote(heard)}",
                    f"(Não tenho certeza do nome “{heard}”, então abri a busca da Twitch. Diga o nome soletrado se não for esse.)")
        return url, f"(Não confirmei se o canal “{heard}” existe.)"

    def learn_word(self, word: str) -> None:
        """Guarda nomes proprios que deram certo: o reconhecimento de voz passa a escrever certo."""
        vocab = [w for w in (self.settings.get("vocab") or []) if w.lower() != word.lower()]
        self.a.update_setting("vocab", [word, *vocab][:200])
