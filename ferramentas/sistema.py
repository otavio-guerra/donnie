"""Fechar programas, midia (musica e volume) e janelas."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class SistemaMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

    # ------------------------------------------------ fechar programas
    def _processes(self) -> list[dict]:
        ps = ("Get-Process | Select-Object Id, ProcessName, MainWindowTitle, "
              "@{n='Desc';e={$_.Description}}, @{n='Win';e={[int64]$_.MainWindowHandle}} | ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30, creationflags=0x08000000)
        data = json.loads(r.stdout or "[]")
        return data if isinstance(data, list) else [data]

    @staticmethod
    def _alive(pid: int) -> bool:
        import ctypes

        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x00100000 | 0x1000, False, int(pid))  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: ainda rodando
        finally:
            k32.CloseHandle(h)

    def _match_processes(self, nome: str) -> list[dict]:
        q = re.sub(r"^(o |a |meu |minha )", "", _norm(nome)).replace(" ", "")
        mine = os.getpid()
        procs = [p for p in self._processes() if p.get("Id") not in (0, 4, mine)
                 and _norm(p.get("ProcessName") or "") not in PROTECTED]
        flat = lambda s: _norm(s or "").replace(" ", "")  # noqa: E731
        hit = [p for p in procs if q and (q in flat(p.get("ProcessName")) or q in flat(p.get("Desc")))]
        if not hit:
            names = list({p["ProcessName"] for p in procs if p.get("ProcessName")})
            close = difflib.get_close_matches(q, [flat(n) for n in names], n=1, cutoff=0.8)
            if close:
                hit = [p for p in procs if flat(p.get("ProcessName")) == close[0]]
        if not hit:  # pelo titulo da janela (ex.: "Planilha - Excel")
            hit = [p for p in procs if p.get("Win") and q and q in flat(p.get("MainWindowTitle"))]
        return hit

    def _do_fechar_app(self, nome: str, forcar: bool = False) -> str:
        hit = self._match_processes(nome)
        if not hit:
            return f"O {nome} não está aberto."
        label = (hit[0].get("Desc") or hit[0].get("ProcessName") or nome).strip()
        label = re.sub(r"(?i)(\.exe|\s+(client|application|app))$", "", label)
        pids = [int(p["Id"]) for p in hit]
        flag = ["/F", "/T"] if forcar else []
        args = ["taskkill", *flag]
        for pid in pids:
            args += ["/PID", str(pid)]
        subprocess.run(args, capture_output=True, timeout=20, creationflags=0x08000000)
        for _ in range(16):  # espera ate 4 s fechar com calma
            if not any(self._alive(p) for p in pids):
                break
            time.sleep(0.25)
        left = [p for p in pids if self._alive(p)]
        if left and not forcar:
            # ainda tem janela visivel: provavelmente "deseja salvar?" -> nao forca.
            # sem janela (foi para a bandeja, como o TeamSpeak): nao ha nada para salvar -> fecha a forca
            showing = {int(p["Id"]) for p in self._processes() if p.get("Win") and int(p["Id"]) in left}
            if not showing:
                kill = ["taskkill", "/F", "/T"]
                for pid in left:
                    kill += ["/PID", str(pid)]
                subprocess.run(kill, capture_output=True, timeout=20, creationflags=0x08000000)
                time.sleep(0.5)
                left = [p for p in pids if self._alive(p)]
            else:
                self.a.events.add("acao", f"Pedi para fechar o {label}", "Ele está pedindo confirmação na tela.")
                return f"Pedi para o {label} fechar, mas ele está pedindo uma confirmação na tela, talvez para salvar algo."
        if left:
            self.a.events.add("erro", f"Não consegui fechar o {label}", f"Processos ainda abertos: {left}")
            return f"Não consegui fechar o {label}; talvez precise de permissão de administrador."
        self.a.events.add("acao", f"Fechei o {label}", f"{len(pids)} processo(s).")
        return f"Fechei o {label}."

    # ------------------------------------------------ midia, janelas, copiado, tempo, energia
    @staticmethod
    def _key(vk: int, times: int = 1) -> None:
        import ctypes

        u = ctypes.windll.user32
        for _ in range(times):
            u.keybd_event(vk, 0, 0, 0)
            u.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP

    def _do_midia(self, acao: str, nivel: float | None = None) -> str:
        a = _norm(acao)
        if a not in VK and a != "volume":  # o modelo as vezes inventa o nome ("pausar_pausar", "pular")
            a = ("volume" if nivel is not None else
                 "proxima" if re.search(r"prox|pul|next|avan", a) else
                 "anterior" if re.search(r"anter|volt|prev", a) else
                 "aumentar_volume" if re.search(r"aument|sob|alto|up", a) else
                 "diminuir_volume" if re.search(r"diminu|abaix|baix|down", a) else
                 "mudo" if re.search(r"mud|mute|silen", a) else "tocar_pausar")
        acao = a
        if acao == "volume" and nivel is not None:
            n = int(max(0, min(100, float(nivel))))
            self._key(VK["diminuir_volume"], 50)  # zera (cada tecla = 2%) e sobe ate o nivel
            self._key(VK["aumentar_volume"], round(n / 2))
            return f"Volume em {n}%."
        if acao not in VK:
            return "Não sei fazer isso com a mídia."
        self._key(VK[acao], 5 if acao in ("aumentar_volume", "diminuir_volume") else 1)  # 5 toques = 10%
        return {"tocar_pausar": "Pronto.", "proxima": "Próxima.", "anterior": "Voltei uma.",
                "aumentar_volume": "Aumentei o volume.", "diminuir_volume": "Abaixei o volume.",
                "mudo": "Alternei o mudo."}[acao]

    def _do_janela(self, nome: str, acao: str = "focar") -> str:
        import ctypes
        from ctypes import wintypes

        hit = [p for p in self._match_processes(nome) if p.get("Win")]
        if not hit:
            return f"Não achei uma janela do {nome} aberta."
        hwnd = int(hit[0]["Win"])
        u = ctypes.windll.user32
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        if acao == "minimizar":
            u.ShowWindow(hwnd, 6)
        elif acao == "maximizar":
            u.ShowWindow(hwnd, 3)
            u.SetForegroundWindow(hwnd)
        else:
            u.ShowWindow(hwnd, 9)  # restaura se estava minimizada
            u.keybd_event(0x12, 0, 0, 0)  # Alt: o Windows so deixa trazer para frente apos uma tecla
            u.SetForegroundWindow(hwnd)
            u.keybd_event(0x12, 0, 2, 0)
        label = (hit[0].get("Desc") or hit[0].get("ProcessName") or nome).replace(".exe", "")
        return {"minimizar": f"Minimizei o {label}.", "maximizar": f"Maximizei o {label}."}.get(acao, f"O {label} está na frente.")
