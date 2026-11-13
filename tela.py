"""Olhos do Donnie: le o texto de janelas abertas pela acessibilidade do Windows (UI Automation).

Nao tira print nem usa OCR: pede a cada programa o texto que ele ja expoe para leitores de tela.
Funciona no seu proprio navegador (o WhatsApp Web e o Gmail que voce ja deixa abertos no Brave/Chrome/Edge),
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


# abas de e-mail, na ordem de preferencia (o titulo da aba do Gmail termina em "- Gmail")
MAIL_TABS = ("gmail", "outlook", "caixa de entrada", "inbox", "yahoo mail", "e-mail", "email")
# toda linha da lista de e-mails tem data ou hora ("15:40", "13 de nov.", "12/11", "ontem", "qui")
_DATEISH = re.compile(r"\b\d{1,2}:\d{2}\b|\b\d{1,2} de [a-zç]{3}|\b\d{1,2}/\d{1,2}\b|"
                      r"\b\d{1,2} (jan|fev|feb|mar|abr|apr|mai|may|jun|jul|ago|aug|set|sep|out|oct|nov|dez|dec)|"
                      r"\b(ontem|yesterday|seg|ter|qua|qui|sex|s[aá]b|dom|mon|tue|wed|thu|fri|sat|sun)\b", re.I)
_UNREAD = re.compile(r"\b(n[aã]o lid[ao]s?|unread)\b,?", re.I)
# rotulos de acessibilidade que nao interessam ao usuario
_MAIL_NOISE = re.compile(r"\b(n[aã]o est[aá] com estrela|com estrela|not starred|starred|selecionar|select|"
                         r"n[aã]o est[aá] marcad[ao] como importante|marcad[ao] como importante|"
                         r"importante (porque|devido)[^,.]*|important because[^,.]*|com anexo|has attachment|"
                         r"anexos?:)\b,?", re.I)
_EMAIL_ADDR = re.compile(r"<?[\w.+-]+@[\w-]+(\.[\w-]+)+>?")
_TAB_MEM = re.compile(r"\s*-?\s*(uso de mem[oó]ria|memory usage)\b.*$", re.I)


def _texts(u, base, limit: int = 3500) -> list[str]:
    """Textos visiveis (sem repetir) de um elemento e dos filhos, ate ~limit caracteres."""
    seen, parts, total = set(), [], 0
    for kind in (u["CT"].Text, u["CT"].Edit, u["CT"].ListItem, u["CT"].DataItem, u["CT"].Hyperlink):
        for e in base.FindAll(u["Scope"].Descendants, _ct(u, kind)):
            s = _clean(e.Current.Name)
            if len(s) < 2 or s in seen:
                continue
            seen.add(s)
            parts.append(s)
            total += len(s)
            if total > limit:
                return parts
    return parts


def _mail_rows(u, doc) -> list[str]:
    """Linhas da lista de e-mails (Gmail: linhas da tabela; Outlook: itens da lista), mais recentes primeiro."""
    for kind in (u["CT"].DataItem, u["CT"].ListItem):
        out = []
        for r in doc.FindAll(u["Scope"].Descendants, _ct(u, kind)):
            s = _clean(r.Current.Name)
            if len(s) < 12:  # linha sem nome proprio: junta os textos das celulas
                s = _clean(" ".join(_clean(t.Current.Name) for t in r.FindAll(u["Scope"].Descendants,
                                                                                _ct(u, u["CT"].Text))))
            if len(s) >= 15 and _DATEISH.search(s):
                out.append(s)
                if len(out) >= 40:
                    break
        if out:
            return out
    return []


def _mail_unread(u, doc, title: str) -> int | None:
    """Total de nao lidas: menu 'Caixa de entrada 12 nao lidas' ou titulo 'Caixa de entrada (12)'."""
    rx = re.compile(r"(caixa de entrada|inbox|entrada)\D{0,20}?(\d[\d.,]*)\D{0,25}(n[aã]o lid|unread)", re.I)
    for kind in (u["CT"].Hyperlink, u["CT"].TreeItem):
        try:
            for e in doc.FindAll(u["Scope"].Descendants, _ct(u, kind)):
                m = rx.search(_clean(e.Current.Name))
                if m:
                    return int(re.sub(r"\D", "", m.group(2)))
        except Exception:
            pass
    m = re.search(r"\((\d[\d.,]*)\)", title)
    return int(re.sub(r"\D", "", m.group(1))) if m else None


def ler_email(maximo: int = 10) -> str:
    """E-mails mais recentes da caixa de entrada (Gmail/Outlook) aberta no navegador: remetente, assunto e previa.

    Igual ao ler_whatsapp: troca para a aba por um instante (o navegador so expoe a aba visivel), le a lista e
    volta para a aba em que voce estava. Nao abre nenhum e-mail, entao nada e marcado como lido.
    """
    with _lock:
        u = _uia()
        win = tab = None
        for w in MAIL_TABS:
            win, tab = _find_tab(u, (w,))
            if tab is not None:
                break
        if tab is None:
            return ("NAO ACHEI: nenhuma aba de e-mail (Gmail ou Outlook) aberta no navegador. Diga ao usuario para"
                    " abrir o Gmail no navegador dele (ou chame abrir com alvo Gmail) e pedir de novo. Nao invente"
                    " e-mails.")
        title = _TAB_MEM.sub("", _clean(tab.Current.Name))
        prev = _selected_tab(u, win)
        rows, text, unread, doc = [], [], None, None
        try:
            tab.GetCurrentPattern(u["Sel"].Pattern).Select()
            for _ in range(12):  # a pagina monta a lista em ate ~3 s ao virar a aba visivel
                time.sleep(0.25)
                doc = win.FindFirst(u["Scope"].Descendants, _ct(u, u["CT"].Document))
                if doc is not None:
                    rows = _mail_rows(u, doc)
                    if rows:
                        break
            if doc is not None:
                title = _clean(doc.Current.Name) or title
                unread = _mail_unread(u, doc, title)
                if not rows:  # um e-mail aberto (ou outra pasta sem lista): le o texto da pagina
                    text = _texts(u, doc, 2500)
        finally:
            if prev is not None and prev is not tab:
                try:
                    prev.GetCurrentPattern(u["Sel"].Pattern).Select()
                except Exception:
                    pass
    low = title.lower()
    service = "Gmail" if "gmail" in low else "Outlook" if "outlook" in low else "e-mail"
    total = (f"{unread} e-mails nao lidos na caixa de entrada. " if unread else
             "Nenhum e-mail nao lido na caixa de entrada. " if unread == 0 else "")
    if rows:
        lines, marked = [], False
        for s in rows[:maximo]:
            new = bool(_UNREAD.search(s))
            marked |= new
            s = _clean(_EMAIL_ADDR.sub("", _MAIL_NOISE.sub("", _UNREAD.sub("", s)))).strip(" ,;-")
            lines.append(("- (NAO LIDO) " if new else "- ") + s[:200])
        return (f"EMAIL ({service}, caixa de entrada, mais recentes primeiro; nada foi aberto nem marcado como"
                " lido). " + total + ("" if marked or not unread else
                                     "A lista nao diz quais sao os nao lidos; os de cima sao os mais novos. ")
                + "Responda ao usuario dizendo quem mandou e o assunto dos que parecem importantes ou pedem resposta"
                " (contas, bancos, trabalho, pessoas), sem ler tudo e sem dizer enderecos de e-mail:\n"
                + "\n".join(lines))
    if text:
        body = _EMAIL_ADDR.sub("", "\n".join(text))[:2500]
        return (f"EMAIL ({service}): a aba esta com um e-mail aberto, nao com a caixa de entrada. " + total
                + "Resuma esse e-mail ao usuario (quem mandou e o que pede). Se ele queria a lista, diga para voltar"
                " a aba para a caixa de entrada e pedir de novo. Texto visivel:\n" + body)
    return (f"ERRO: abri a aba do {service}, mas a lista de e-mails nao apareceu (pode estar carregando ou pedindo"
            " login). Diga isso ao usuario.")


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
        parts = _texts(u, doc or target)
    if not parts:
        return f"A janela '{name}' nao expoe texto para leitura (pode ser jogo, video ou app sem acessibilidade)."
    return f"TEXTO DA JANELA '{name}' (use para responder o pedido):\n" + "\n".join(parts)[:3600]
