"""Listas por voz (compras, tarefas ou qualquer outra): "poe arroz e feijao na lista", "o que tem na lista?",
"tira o detergente", "comprei o cafe", "limpa a lista de compras". So biblioteca padrao.

Cada lista e um arquivo Markdown na pasta de notas (a mesma do anotar, pode ser o Obsidian):
  compras -> "Lista de compras.md", tarefas -> "Tarefas.md" (o mesmo do anotar tipo=tarefa), outra -> "Lista de <nome>.md".
Itens: "- [ ] arroz". Na lista de tarefas, tirar marca como feito ("- [x]"); nas outras, apaga a linha.
"""

from __future__ import annotations

import difflib
import re
import time
import unicodedata
from pathlib import Path


def _fold_char(c: str) -> str:
    base = "".join(x for x in unicodedata.normalize("NFKD", c) if not unicodedata.combining(x))
    return (base[:1] or c).lower()


def fold(text: str) -> str:
    """Minusculas e sem acento, com o MESMO tamanho do texto original (os indices valem nos dois)."""
    return "".join(_fold_char(c) for c in text or "")


# "na lista", "a minha lista de compras" (lista de lembretes, conversas, reproducao... sao de outras ferramentas)
_OTHER = (r"(?!\s+(?:d[eoa]s?\s+)?(?:meus\s+|minhas\s+)?(?:lembretes?|rotinas?|conversas?|e ?mails?|arquivos?|contatos?|"
          r"musicas?|reproducao|espera|chamada|presenca|convidados do|janelas?|abas?|programas?|apps?)\b)")
LIST_CTX_RE = re.compile(r"\b(?:na|da|a|minha|nessa|essa|pra|para|uma|tua|sua|nas|das)\s+(?:minha\s+)?listas?\b" + _OTHER
                         + r"|\blistas? (?:de|do|da) (?:compras?|mercado|supermercado|feira|tarefas?|afazeres)\b"
                         + r"|\bo que (?:eu )?(?:preciso|tenho que|falta) comprar\b")
# o nome da lista no texto original (com acento): "lista do mercado", "lista de tarefas", "lista da farmácia"
_NAME_RE = re.compile(r"(?i)\blistas?\s+(?:de|do|da|dos|das)\s+([\wÀ-ú]+)")
_SAME = {"compras": "compras", "compra": "compras", "mercado": "compras", "supermercado": "compras", "feira": "compras",
         "tarefas": "tarefas", "tarefa": "tarefas", "afazeres": "tarefas", "pendencias": "tarefas"}
_CLEAR_RE = re.compile(r"\b(limpa|limpar|limpe|zera|zerar|zere|esvazia|esvaziar|esvazie|reseta|resetar)\b")
_DEL_ALL_RE = re.compile(r"\b(apaga|apagar|apague|deleta|deletar|delete|exclui|excluir|exclua)\b\s+(?:tudo|toda|a lista|"
                         r"essa lista|minha lista|a minha lista)")
_DEL_RE = re.compile(r"\b(tira|tirar|tire|remove|remover|remova|risca|riscar|risque|apaga|apagar|apague|deleta|deletar|"
                     r"exclui|excluir|exclua|(?:ja )?comprei|(?:ja )?peguei|(?:ja )?conclui|(?:ja )?terminei|(?:ja )?fiz|"
                     r"marca como (?:feito|feita|comprado|comprada|concluid[oa]))\b")
_ADD_RE = re.compile(r"\b(poe|por|bota|botar|bote|coloca|colocar|coloque|adiciona|adicionar|adicione|acrescenta|"
                     r"acrescentar|acrescente|inclui|incluir|inclua|anota|anotar|anote|mete|joga|insere|inserir|insira|"
                     r"(?:eu )?(?:tenho que|preciso|precisa|precisamos) comprar|falta|faltou|acabou|acabaram)\b")
_LIST_PHRASE = re.compile(r"(?i)[\s,]*(?:\b(?:n|d|pr|par|)a\s+|\bà\s+|\bnas\s+|\bdas\s+)?(?:\bminha\s+|\bessa\s+|\bnessa\s+)?"
                          r"\blistas?\b(?:\s+(?:de|do|da|dos|das)\s+[\wÀ-ú]+)?")
_FILLER_HEAD = re.compile(r"(?i)^\s*(?:,|ai|aí|pra mim|para mim|tambem|também|por favor|ae|lá|la|que|os itens|o item|item|"
                          r"(?:eu |a gente )?(?:preciso|precisa|precisamos|tenho que|temos que) (?:de )?comprar)\b\s*")
_FILLER_TAIL = re.compile(r"(?i)\s*(?:,|pra mim|para mim|tamb[eé]m|por favor|a[ií]|tá|ta|ok|beleza|do mercado|"
                          r"da lista)\s*[.!?]*$")
_ART = re.compile(r"(?i)^(?:o|a|os|as|um|uma|uns|umas|mais|de|do|da)\s+")
_VERB_PART = re.compile(r"^(?:(?:pode|voce pode|ja|entao|agora|so)\s+)*(?:tira|tirar|tire|risca|riscar|apaga|apagar|"
                        r"remove|remover|poe|por|bota|coloca|colocar|adiciona|adicionar|anota|anotar|inclui|incluir|"
                        r"acrescenta)\b")
_ASK_RE = re.compile(r"^\s*(?:e\s+)?(?:o que|oque|que|quais|qual|quanto|quantos|quantas|tem|como|me (?:fala|diz|le))\b")
_STAMP = re.compile(r"\s*\(\d{2}/\d{2} \d{2}:\d{2}\)\s*$")


def nome(text: str) -> str:
    """'compras' (padrao), 'tarefas' ou o nome dito ('farmácia')."""
    m = _NAME_RE.search(text or "")
    if not m:
        return "tarefas" if re.search(r"\b(tarefas?|afazeres)\b", fold(text)) else "compras"
    return _SAME.get(fold(m.group(1)), m.group(1).lower())


def separar(text: str) -> list[str]:
    """'o arroz, feijão e duas caixas de leite' -> ['arroz', 'feijão', 'duas caixas de leite']."""
    out = []
    for part in re.split(r"(?i)\s*(?:,|;|\be\s+tamb[eé]m\b|\be\b|\bmais\b)\s*", text or ""):
        p = part.strip(" .!?\"'“”")
        for _ in range(3):
            p = _FILLER_HEAD.sub("", p)
            p = _FILLER_TAIL.sub("", p).strip(" .!?")
        p = _ART.sub("", p).strip()
        if _VERB_PART.match(fold(p)):
            continue  # "ja comprei o cafe, pode tirar", "o cafe acabou, poe": o pedaco e o pedido, nao um item
        if p and fold(p) not in ("lista", "a lista", "tudo", "isso"):
            out.append(p)
    return out


def do_texto(text: str) -> dict | None:
    """Pedido de lista na fala: {acao, itens, nome} (None se a fala nao fala de uma lista)."""
    n = fold(text)
    if not LIST_CTX_RE.search(n):
        return None
    lista = nome(text)
    if _CLEAR_RE.search(n) or _DEL_ALL_RE.search(n):
        return {"acao": "limpar", "nome": lista}
    for acao, rx in (("tirar", _DEL_RE), ("adicionar", _ADD_RE)):
        m = rx.search(n)
        if not m:
            continue
        tail = text[m.end():]
        lp = _LIST_PHRASE.search(tail)
        before, after = (tail[:lp.start()], tail[lp.end():]) if lp else (tail, "")
        itens = separar(before) or separar(after)
        if acao == "adicionar" and m.group(1).startswith(("acab", "falt")) and not itens:
            itens = separar(text[:m.start()])  # "o café acabou, põe na lista"
        if not itens and _ASK_RE.search(n):
            break  # "o que eu preciso comprar?", "o que falta na lista?": e para ler a lista
        return {"acao": acao, "itens": ", ".join(itens), "nome": lista}
    return {"acao": "ver", "nome": lista}


# ------------------------------------------------------------------ arquivo da lista
def limpo(lista: str) -> str:
    """'lista de compras' / 'minha lista do mercado' (como o modelo as vezes manda) -> 'compras'/'mercado'."""
    s = re.sub(r"(?i)^\s*(?:a\s+|minha\s+)*listas?(?:\s+(?:de|do|da|dos|das))?\s*", "", (lista or "").strip())
    return s.strip(" .") or "compras"


def arquivo(pasta: Path, lista: str) -> Path:
    lista = limpo(lista)
    if _SAME.get(fold(lista), "") == "tarefas":
        return pasta / "Tarefas.md"
    if _SAME.get(fold(lista), "") == "compras":
        return pasta / "Lista de compras.md"
    safe = re.sub(r'[<>:"/\\|?*]+', "", lista).strip() or "compras"
    return pasta / f"Lista de {safe}.md"


def falado(lista: str) -> str:
    lista = limpo(lista)
    key = _SAME.get(fold(lista), "")
    return f"lista de {key}" if key else f"lista de {lista}"


def ler(f: Path) -> list[tuple[bool, str]]:
    """[(feito, texto)] na ordem do arquivo."""
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*[-*]\s*\[( |x|X)\]\s*(.+)$", line) or re.match(r"\s*[-*]\s+(?!\[)()(.+)$", line)
        if m:
            out.append((m.group(1).lower() == "x", _STAMP.sub("", m.group(2)).strip()))
    return out


def _gravar(f: Path, itens: list[tuple[bool, str, str]], titulo: str) -> None:
    """itens: (feito, texto, carimbo) -> arquivo LF em UTF-8."""
    lines = [f"# {titulo}", ""] + [f"- [{'x' if d else ' '}] {t}{(' (' + s + ')') if s else ''}" for d, t, s in itens]
    f.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def _bruto(f: Path) -> list[tuple[bool, str, str]]:
    """Itens com o carimbo de data (para regravar sem perder nada) e o titulo do arquivo."""
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*[-*]\s*\[( |x|X)\]\s*(.+)$", line) or re.match(r"\s*[-*]\s+(?!\[)()(.+)$", line)
        if m:
            s = _STAMP.search(m.group(2))
            out.append((m.group(1).lower() == "x", _STAMP.sub("", m.group(2)).strip(), s.group(0).strip(" ()") if s else ""))
    return out


def achar(item: str, pendentes: list[str]) -> str | None:
    q = _ART.sub("", fold(item)).strip()
    if not q:
        return None
    by = {fold(p): p for p in pendentes}
    if q in by:
        return by[q]
    hits = [p for p in pendentes if q in fold(p) or (len(fold(p)) >= 3 and fold(p) in q)]
    if hits:
        return min(hits, key=len)
    m = difflib.get_close_matches(q, list(by), n=1, cutoff=0.7)
    return by[m[0]] if m else None


def _juntar(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " e " + xs[-1]


def executar(pasta: Path, acao: str, itens: str | list = "", lista: str = "compras") -> tuple[str, list[str]]:
    """Faz a acao e devolve (texto para o modelo, itens mudados)."""
    pasta.mkdir(parents=True, exist_ok=True)
    f = arquivo(pasta, lista)
    titulo = "Tarefas" if f.name == "Tarefas.md" else f.stem
    dito = falado(lista)
    tarefas = f.name == "Tarefas.md"
    if isinstance(itens, (list, tuple)):
        itens = ", ".join(str(x) for x in itens)
    pedidos = separar(str(itens or ""))
    todos = _bruto(f)
    pend = [t for d, t, _ in todos if not d]
    acao = fold(acao or "ver").strip()
    acao = {"add": "adicionar", "colocar": "adicionar", "por": "adicionar", "remover": "tirar", "apagar": "tirar",
            "riscar": "tirar", "ler": "ver", "mostrar": "ver", "listar": "ver", "zerar": "limpar"}.get(acao, acao)
    if acao == "adicionar":
        if not pedidos:
            return (f"FALTA itens: pergunte ao usuario o que colocar na {dito} e chame lista de novo com acao=adicionar"
                    " e itens=<o que ele disser>."), []
        novos, ja = [], []
        tem = {fold(t) for t in pend}
        for p in pedidos:
            (ja if fold(p) in tem else novos).append(p)
            tem.add(fold(p))
        stamp = time.strftime("%d/%m %H:%M") if tarefas else ""
        todos += [(False, p, stamp) for p in novos]
        if novos:
            _gravar(f, todos, titulo)
        total = len(pend) + len(novos)
        partes = []
        if novos:
            partes.append(f"Coloquei {_juntar(novos)} na {dito}")
        if ja:
            partes.append(f"{_juntar(ja)} já estava{'m' if len(ja) > 1 else ''} na lista")
        return (". ".join(partes) + f". Agora a lista tem {total} ite{'ns' if total != 1 else 'm'}."
                " Diga isso ao usuario em uma frase."), novos
    if acao == "tirar":
        if not pedidos:
            return (f"FALTA itens: pergunte ao usuario o que tirar da {dito} e chame lista de novo com acao=tirar e"
                    " itens=<o que ele disser>."), []
        tirados, faltou = [], []
        for p in pedidos:
            hit = achar(p, [t for t in pend if t not in tirados])
            (tirados.append(hit) if hit else faltou.append(p))
        if tirados:
            if tarefas:
                todos = [(d or t in tirados, t, s) for d, t, s in todos]
            else:
                todos = [(d, t, s) for d, t, s in todos if d or t not in tirados]
            _gravar(f, todos, titulo)
        resto = [t for t in pend if t not in tirados]
        partes = []
        if tirados:
            partes.append(f"{'Marquei como feito' if tarefas else 'Tirei'} {_juntar(tirados)}"
                          f"{'' if tarefas else ' da ' + dito}")
        if faltou:
            partes.append(f"Não achei {_juntar(faltou)} na {dito}")
        sobra = f"Ainda falta{'m' if len(resto) > 1 else ''}: {_juntar(resto)}" if resto else "A lista ficou vazia"
        return ". ".join(partes) + f". {sobra}. Diga isso ao usuario em uma ou duas frases.", tirados
    if acao == "limpar":
        if not pend:
            return f"A {dito} já estava vazia. Diga isso ao usuario.", []
        todos = [(True, t, s) for d, t, s in todos] if tarefas else []
        _gravar(f, todos, titulo)
        return (f"Limpei a {dito}: {'marquei como feitos' if tarefas else 'tirei'} {len(pend)}"
                f" ite{'ns' if len(pend) != 1 else 'm'}. Diga isso ao usuario."), pend
    # ver
    if not pend:
        return f"A {dito} está vazia. Diga isso ao usuario e pergunte se quer colocar algo.", []
    return (f"{dito.upper()} ({len(pend)} ite{'ns' if len(pend) != 1 else 'm'}): {_juntar(pend)}. Diga os itens ao"
            " usuario, sem inventar outros."), []
