"""Olhos do Donnie: le o texto de janelas abertas pela acessibilidade do Windows (UI Automation).

Nao tira print nem usa OCR: pede a cada programa o texto que ele ja expoe para leitores de tela.
Funciona no seu proprio navegador (o WhatsApp Web que voce ja deixa aberto no Brave/Chrome/Edge),
sem login extra e sem controlar o navegador por depuracao.
"""

from __future__ import annotations

import logging
import re
import threading
import time

log = logging.getLogger("jarvis_voz.tela")
_lock = threading.Lock()
_ua = None
BROWSERS = ("Brave", "Google Chrome", "Microsoft Edge", "Chromium", "Opera", "Vivaldi")


def _uia():
    """Carrega o UI Automation do .NET (vem com o Windows) uma vez so."""
    global _ua
    if _ua is None:
        import clr  # pythonnet, o mesmo que o pywebview ja usa

        for n in ("UIAutomationClient", "UIAutomationTypes"):
            clr.AddReference(n + ", Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35")
        from System.Windows.Automation import (AutomationElement, Condition, ControlType, PropertyCondition,
                                               SelectionItemPattern, TreeScope)

        _ua = dict(AE=AutomationElement, Condition=Condition, CT=ControlType, PC=PropertyCondition,
                   Sel=SelectionItemPattern, Scope=TreeScope)
    return _ua


def _ct(u, kind):
    return u["PC"](u["AE"].ControlTypeProperty, kind)


def _windows(u):
    return list(u["AE"].RootElement.FindAll(u["Scope"].Children, u["Condition"].TrueCondition))


def _find_tab(u, words: tuple[str, ...]):
    """(janela, aba) da primeira aba de navegador cujo titulo tem uma das palavras."""
    for w in _windows(u):
        try:
            if w.Current.ClassName != "Chrome_WidgetWin_1" or not any(b in w.Current.Name for b in BROWSERS):
                continue
            for t in w.FindAll(u["Scope"].Descendants, _ct(u, u["CT"].TabItem)):
                if any(x in t.Current.Name.lower() for x in words):
                    return w, t
        except Exception:
            continue
    return None, None


def _selected_tab(u, win):
    for t in win.FindAll(u["Scope"].Descendants, _ct(u, u["CT"].TabItem)):
        try:
            if t.GetCurrentPattern(u["Sel"].Pattern).Current.IsSelected:
                return t
        except Exception:
            pass
    return None


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def ler_whatsapp(maximo: int = 12) -> str:
    """Conversas mais recentes do WhatsApp Web aberto no seu navegador (nome, hora e previa).

    Troca para a aba do WhatsApp por um instante (o navegador so expoe a aba visivel) e volta para a
    aba em que voce estava. Nao abre nenhuma conversa, entao nada e marcado como lido.
    """
    with _lock:
        u = _uia()
        win, tab = _find_tab(u, ("whatsapp",))
        if tab is None:
            return ("NAO ACHEI: nenhuma aba do WhatsApp aberta no navegador. Diga ao usuario para abrir o "
                    "WhatsApp Web no navegador dele (ou chame abrir com alvo WhatsApp) e tentar de novo.")
        title = _clean(tab.Current.Name)
        prev = _selected_tab(u, win)
        try:
            tab.GetCurrentPattern(u["Sel"].Pattern).Select()
            grid = None
            for _ in range(12):  # a pagina monta a lista em ate ~2 s ao virar a aba visivel
                time.sleep(0.25)
                doc = win.FindFirst(u["Scope"].Descendants, _ct(u, u["CT"].Document))
                grid = doc and doc.FindFirst(u["Scope"].Descendants, _ct(u, u["CT"].DataGrid))
                if grid is not None:
                    title = _clean(doc.Current.Name) or title  # "(19) WhatsApp": total de nao lidas
                    break
            if grid is None:
                return ("ERRO: abri a aba do WhatsApp, mas a lista de conversas nao apareceu "
                        "(pode estar carregando ou pedindo o QR code).")
            rows = list(grid.FindAll(u["Scope"].Children, u["Condition"].TrueCondition))[:maximo]
            lines = []
            for r in rows:
                full = _clean(r.Current.Name)
                head = r.FindFirst(u["Scope"].Children, u["Condition"].TrueCondition)
                head = _clean(head.Current.Name) if head is not None else ""
                rest = full[len(head):].strip() if head and full.startswith(head) else full
                rest = re.sub(r"\s*\b(fixada|silenciada)$", "", rest).strip()
                muted = " (silenciada)" if "silenciada" in full[-14:] else ""
                lines.append(f"- {head or full[:40]}{muted}: {rest[:180]}")
        finally:
            if prev is not None and prev is not tab:
                try:
                    prev.GetCurrentPattern(u["Sel"].Pattern).Select()
                except Exception:
                    pass
    m = re.match(r"\((\d+)\)", title)
    unread = f"{m.group(1)} mensagens nao lidas no total. " if m else "Nenhuma mensagem nao lida. "
    return ("WHATSAPP (conversas mais recentes, de cima para baixo; nada foi aberto nem marcado como lido). "
            + unread + "Responda ao usuario resumindo o que parece importante ou pedir resposta, sem ler tudo:\n"
            + "\n".join(lines))


def ler_tela(janela: str = "") -> str:
    """Texto visivel de uma janela aberta (pelo nome) ou da janela da frente."""
    import ctypes

    with _lock:
        u = _uia()
        target = None
        if janela:
            want = janela.lower()
            for w in _windows(u):
                try:
                    if want in w.Current.Name.lower():
                        target = w
                        break
                except Exception:
                    pass
            if target is None:  # pode ser uma aba de navegador
                win, tab = _find_tab(u, (want,))
                if tab is not None:
                    tab.GetCurrentPattern(u["Sel"].Pattern).Select()
                    time.sleep(1.0)
                    target = win
        else:
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            from System import IntPtr

            target = u["AE"].FromHandle(IntPtr(hwnd)) if hwnd else None
        if target is None:
            return f"NAO ACHEI: nenhuma janela aberta com '{janela}' no nome."
        name = _clean(target.Current.Name)
        doc = target.FindFirst(u["Scope"].Descendants, _ct(u, u["CT"].Document))
        base = doc or target
        seen, parts, total = set(), [], 0
        for kind in (u["CT"].Text, u["CT"].Edit, u["CT"].ListItem, u["CT"].DataItem, u["CT"].Hyperlink):
            for e in base.FindAll(u["Scope"].Descendants, _ct(u, kind)):
                s = _clean(e.Current.Name)
                if len(s) < 2 or s in seen:
                    continue
                seen.add(s)
                parts.append(s)
                total += len(s)
                if total > 3500:
                    break
            if total > 3500:
                break
    if not parts:
        return f"A janela '{name}' nao expoe texto para leitura (pode ser jogo, video ou app sem acessibilidade)."
    return f"TEXTO DA JANELA '{name}' (use para responder o pedido):\n" + "\n".join(parts)[:3600]
