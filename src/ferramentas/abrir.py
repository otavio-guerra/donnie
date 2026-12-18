"""Abrir apps, projetos, sites e o WhatsApp; navegadores."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class AbrirMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

    # ------------------------------------------------ abrir e pesquisar
    def _index_apps(self) -> dict[str, str]:
        if self._apps is None:
            apps: dict[str, str] = {}
            roots = [Path(os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs")),
                     Path(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs")),
                     HOME / "Desktop", HOME / "OneDrive" / "Desktop", Path(os.path.expandvars(r"%PUBLIC%\Desktop"))]
            for r in roots:
                if r.exists():
                    for p in list(r.rglob("*.lnk")) + list(r.rglob("*.url")):
                        name = p.stem
                        if re.search(r"(uninstall|desinstalar|readme|help|ajuda|documentation)", name, re.I):
                            continue
                        apps.setdefault(name, str(p))
            self._apps = apps
        return self._apps

    def _known_projects(self) -> dict[str, str]:
        """Pastas onde os agentes ja trabalharam (Claude Code, Codex, Gemini): projetos reais, sem configurar nada."""
        if getattr(self, "_known_t", 0) > time.time() - 600:
            return self._known
        cwds: set[str] = set()
        files = sorted((HOME / ".claude" / "projects").glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:300]
        for f in files:
            try:
                with open(f, encoding="utf-8", errors="ignore") as fh:
                    for _, line in zip(range(30), fh):
                        m = re.search(r'"cwd":"((?:[^"\\]|\\.)*)"', line)
                        if m:
                            cwds.add(json.loads(f'"{m.group(1)}"'))
                            break
            except Exception:
                pass
        for f in (HOME / ".gemini" / "tmp").glob("*/.project_root"):
            try:
                cwds.add(f.read_text(encoding="utf-8").strip())
            except Exception:
                pass
        for f in list((HOME / ".codex" / "sessions").rglob("*.jsonl"))[:200]:
            try:
                with open(f, encoding="utf-8", errors="ignore") as fh:
                    m = re.search(r'"cwd":"((?:[^"\\]|\\.)*)"', fh.readline())
                    if m:
                        cwds.add(json.loads(f'"{m.group(1)}"'))
            except Exception:
                pass
        found = {}
        for c in cwds:
            p = Path(c)
            if (not p.is_dir() or p == HOME or "scratch-workspaces" in c or re.match(r"agent-[0-9a-f]{8}-", p.name)
                    or p.name.lower() in ("system32", "desktop", "documents", "documentos")):
                continue
            found.setdefault(p.name, str(p))
        self._known, self._known_t = found, time.time()
        return found

    def projects(self) -> dict[str, str]:
        roots = self.settings.get("project_roots") or [r"E:\Trabalho"]
        found: dict[str, str] = dict(self._known_projects())
        for root in roots:
            r = Path(root)
            if not r.exists():
                continue
            for p in r.iterdir():
                if p.is_dir() and not p.name.startswith("."):
                    found.setdefault(p.name, str(p))
                    for sub in p.iterdir() if p.is_dir() else []:  # um nivel abaixo (ex.: Port/design-system)
                        if sub.is_dir() and not sub.name.startswith((".", "_", "node_modules")):
                            found.setdefault(sub.name, str(sub))
        return found

    def _open_project(self, path: str) -> None:
        how = self.settings.get("project_open", "explorer")
        exe = shutil.which("code") if how == "vscode" else shutil.which("cursor") if how == "cursor" else None
        if exe:
            subprocess.Popen([exe, path], creationflags=0x08000000)
        else:
            os.startfile(path)

    # ------------------------------------------------ navegadores
    def _browser_key(self, text: str) -> str | None:
        low = _norm(text)
        for key in BROWSERS:  # "opera gx" antes de "opera"
            if key in low or (key == "chrome" and "google chrome" in low):
                return key
        return None

    def _browser_exe(self, key: str) -> str | None:
        bases = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        bases += [d + ":\\Program Files" for d in "DE"] + [d + ":\\Programas" for d in "DE"]
        for rel in BROWSERS[key]:
            for b in bases:
                p = Path(b) / rel
                if b and p.exists():
                    return str(p)
        exe = shutil.which(Path(BROWSERS[key][0]).name)
        if exe:
            return exe
        lnk = _best(BROWSER_NAME[key], list(self._index_apps()), cutoff=0.8)  # instalado em outro lugar: segue o atalho
        path = self._index_apps().get(lnk or "", "")
        if path.lower().endswith(".lnk"):
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                    f"(New-Object -ComObject WScript.Shell).CreateShortcut('{path}').TargetPath"],
                                   capture_output=True, text=True, timeout=10, creationflags=0x08000000)
                target = r.stdout.strip()
                if target.lower().endswith(".exe") and Path(target).exists():
                    return target
            except Exception:
                pass
        return None

    @staticmethod
    def _fix_url(url: str) -> str:
        url = url.strip().strip("\"'")
        if not re.match(r"^[a-z]+://", url, re.I):
            url = "https://" + url.lstrip("/")
        return url

    def _open_url(self, url: str, browser: str | None) -> str:
        if browser:
            exe = self._browser_exe(browser)
            if exe:
                subprocess.Popen([exe, url], creationflags=0x08000000)
                self.a.events.add("acao", f"Abri no {BROWSER_NAME[browser]}", url)
                return f"Abrindo no {BROWSER_NAME[browser]}."
            webbrowser.open(url)
            self.a.events.add("acao", f"Não achei o {BROWSER_NAME[browser]}; abri no navegador padrão", url)
            return f"Não achei o {BROWSER_NAME[browser]} instalado, então abri no navegador padrão."
        webbrowser.open(url)
        self.a.events.add("acao", "Abri um site", url)
        return "Abrindo."

    # ------------------------------------------------ navegador do Donnie (WhatsApp)
    def jarvis_browser(self):
        import navegador

        if getattr(self, "_jb", None) is None:
            exe = self._browser_exe("brave") or self._browser_exe("edge")
            if not exe:
                raise RuntimeError("não achei o Brave nem o Edge")
            self._jb = navegador.Browser(exe, self.base / "navegador")
        return self._jb

    def _do_whatsapp(self, destino: str = "", mensagem: str = "") -> str:
        import navegador

        out = navegador.whatsapp(self.jarvis_browser(), destino.strip(), (mensagem or "").strip())
        kind = "erro" if out.startswith(("ERRO", "PRECISA")) else "acao"
        self.a.events.add(kind, out.split(":", 1)[-1].strip()[:120] if kind == "acao" else "WhatsApp: " + out[:120],
                          meta={"destino": destino})
        if out.startswith("PRECISA"):
            toast("Donnie: conecte o WhatsApp", "Leia o QR code no navegador do Donnie (só uma vez).")
        return out

    def _do_abrir(self, alvo: str = "", tipo: str = "", url: str = "", navegador: str = "") -> str:
        alvo = (alvo or "").strip()
        if "whatsapp" in _norm(alvo + " " + url) and self.settings.get("jarvis_browser", True):
            return self._do_whatsapp()  # usa o navegador do Donnie e a aba que ja estiver aberta
        browser = self._browser_key(navegador) if navegador else None
        if not browser and (url or re.search(r"(?i)\b(live|canal|stream)\b", alvo)):
            browser = self._browser_key(alvo)
        if not url and tipo != "site" and FILE_REQ_RE.search(_norm(alvo)):
            return self._do_arquivos(busca=alvo, abrir=True)  # "abre o pdf que baixei hoje" e arquivo, nao app
        if not url:  # "live do fubgun" sem endereco: Twitch (ou YouTube, se ele disser)
            m = re.search(r"(?i)\b(?:live|canal|stream|twitch)\s+(?:d[oae]s?\s+)?@?([\w.-]+)", alvo)
            if m and _norm(m.group(1)) not in ("youtube", "twitch", "kick"):
                who = m.group(1)
                url = (f"https://www.youtube.com/@{who}/live" if "youtube" in _norm(alvo)
                       else f"https://kick.com/{who}" if "kick" in _norm(alvo) else f"https://www.twitch.tv/{who}")
        if url:
            url, note = self.resolve_channel(self._fix_url(url))
            if not re.match(r"https?://", url, re.I):  # file://, smb://, ms-*: o Windows entregaria ao sistema, nao ao navegador
                self.a.events.add("erro", "Recusei abrir um endereço que não é de site", url[:120])
                return "RECUSADO: so abro enderecos de site (http ou https). Diga isso ao usuario em uma frase."
            say = self._open_url(url, browser)
            return f"{say} {note}".strip()
        if browser and _norm(alvo) in (browser, _norm(BROWSER_NAME[browser]), "navegador " + browser, ""):
            exe = self._browser_exe(browser)
            if exe:
                subprocess.Popen([exe], creationflags=0x08000000)
                self.a.events.add("acao", f"Abri o {BROWSER_NAME[browser]}")
                return f"Abrindo o {BROWSER_NAME[browser]}."
        if tipo in ("projeto", "") or "projeto" in _norm(alvo):
            name = _best(re.sub(r"(?i)^projeto\s+", "", alvo), list(self.projects()), cutoff=0.75)
            if name:
                path = self.projects()[name]
                self._open_project(path)
                self.a.events.add("acao", f"Abri o projeto {name}", path, meta={"path": path})
                return f"Abrindo o projeto {name}."
            if tipo == "projeto":
                return f"Não achei um projeto chamado {alvo} nas suas pastas de trabalho."
        if tipo in ("app", ""):
            apps = self._index_apps()
            alias = APP_ALIASES.get(_norm(alvo), alvo)
            name = _best(alias, list(apps), cutoff=0.78)  # alto: "figma" nao pode virar "desigma"
            if name:
                os.startfile(apps[name])
                self.a.events.add("acao", f"Abri {name}")
                return f"Abrindo {name}."
        key = _norm(alvo).replace(" ", "")
        url = SITES.get(key) or (f"https://{alvo.strip().lower()}" if re.match(r"^[\w-]+(\.[\w-]+)+(/.*)?$", alvo.strip()) else None)
        if url:
            if browser:
                return self._open_url(url, browser)
            webbrowser.open(url)
            self.a.events.add("acao", f"Abri {alvo}", url)
            return f"Abrindo {alvo}."
        return self._do_pesquisar(alvo)
