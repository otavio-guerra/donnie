"""Modo Jogo: Path of Exile 2. Responde por voz, sem internet, com os dados do projeto Guia do Exilado
(MIT, github.com/zahduk/guia-do-exilado): bonus permanentes da campanha e guias curtos em portugues.
Os dados ficam em jogo/poe2/; so leitura. Creditos em dados/poe2/LEIA-ME.md."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

DADOS = Path(__file__).resolve().parent.parent / "jogo" / "poe2"
ESTADO = Path(__file__).resolve().parent.parent / "dados" / "poe2_estado.json"  # onde voce esta (pessoal, fora do git)
NUM = {"um": 1, "uma": 1, "dois": 2, "tres": 3, "quatro": 4, "1": 1, "2": 2, "3": 3, "4": 4}
CAT = {"resistencia": "resist", "resistencias": "resist", "espirito": "spirit", "spirit": "spirit",
       "vida": "vitals", "passivo": "passive", "passivos": "passive", "pontos passivos": "passive"}
GUIAS = {"breach": "farm-breach", "delirium": "farm-delirium", "abyss": "farm-abyss", "abismo": "farm-abyss",
         "expedition": "farm-expedition", "expedicao": "farm-expedition", "boss rush": "farm-boss-rush-lineages",
         "craft": "craft-basico", "resistencias": "defesas-resistencias", "defesas": "defesas-resistencias",
         "filtro": "filtro-de-itens", "regex": "regex-no-poe2", "endgame": "endgame-primeiros-passos",
         "divines": "divines-comeco-da-liga", "equipamentos": "equipamentos-campanha"}
ATO = re.compile(r"(?:quais |me (?:diz|fala) )?(?:os )?(?:bonus|buffs?|recompensas?) (?:da |de |na )?campanha(?: (?:do|no|de))? (?:ato )?(\w+)")
ONDE = re.compile(r"onde (?:eu )?(?:pego|ganho|consigo|acho) (?:a |o |as |os |mais )?(resistencias?|espirito|spirit|vida|pontos passivos|passivos?)")
MARCA = re.compile(r"\b(poe2?|exile|exilado|exiled|path of|waystones?|atlas|ascendancy|ascendencia)\b")
ESPECIFICAS = {"breach", "delirium", "abyss", "abismo", "expedition", "expedicao", "boss rush"}
ESTOU = re.compile(r"(?:estou|to|tou|cheguei|cheguei|entrei) (?:no|em|num|pro) ato (\w+)")
PROX = re.compile(r"(?:proximo ato|passei (?:de|do) ato|fui pro proximo ato|terminei o ato)")
AQUI = re.compile(r"(?:(?:quais|o que|me (?:diz|fala)) )?(?:os )?(?:bonus|buffs?|recompensas?|o que pego)(?: do| no| deste| desse)? (?:ato atual|aqui|neste ato|nesse ato)")
GUIA = re.compile(r"(?:guia|dica|dicas|como farmar|como fazer|como funciona|resumo)(?: de| do| da| sobre| no| na)? (.{3,24})")


def _limpa(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`#]", "", t)).strip()


@lru_cache(maxsize=1)
def _bonus() -> list:
    try:
        return json.loads((DADOS / "bonus-campanha.json").read_text(encoding="utf-8")).get("bonuses", [])
    except Exception:
        return []


def _guia(chave: str) -> dict | None:
    try:
        return json.loads((DADOS / "guias" / f"{chave}.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def _item(b: dict) -> str:
    return f"{b['title']} em {b['where']}"


def ato_atual() -> int:
    try:
        return int(json.loads(ESTADO.read_text(encoding="utf-8")).get("ato", 0))
    except Exception:
        return 0


def _anota(ato: int) -> None:
    try:
        ESTADO.parent.mkdir(exist_ok=True)
        ESTADO.write_text(json.dumps({"ato": ato}), encoding="utf-8")
    except Exception:
        pass


def _do_ato(ato: int) -> str | None:
    achou = [b for b in _bonus() if b.get("act") == ato]
    return f"Ato {ato}: " + "; ".join(_item(b) for b in achou[:8]) + "." if achou else None


def responder(t: str) -> str | None:
    """t ja vem normalizado (minusculo, sem acento). Devolve o texto para falar, ou None."""
    if m := ESTOU.fullmatch(t):
        ato = NUM.get(m.group(1))
        if not ato or not _do_ato(ato):
            return "Só tenho dados dos atos 1 a 4."
        _anota(ato)
        return "Anotado, você está no ato %d. %s" % (ato, _do_ato(ato))
    if PROX.fullmatch(t):
        ato = ato_atual() + 1
        if not _do_ato(ato):
            return "Não tenho dados de um ato depois desse."
        _anota(ato)
        return "Ato %d. %s" % (ato, _do_ato(ato))
    if AQUI.fullmatch(t):
        return _do_ato(ato_atual()) or "Diga em que ato você está, por exemplo: estou no ato 2."
    if m := ATO.fullmatch(t):
        ato = NUM.get(m.group(1))
        achou = [b for b in _bonus() if b.get("act") == ato] if ato else []
        if not achou:
            return None
        return f"Ato {ato}: " + "; ".join(_item(b) for b in achou[:8]) + "."
    if m := ONDE.fullmatch(t):
        cat = CAT.get(m.group(1))
        achou = [b for b in _bonus() if b.get("cat") == cat]
        if not achou:
            return None
        return f"{len(achou)} no total: " + "; ".join(f"{_item(b)} (ato {b['act']})" for b in achou[:6]) + "."
    if m := GUIA.fullmatch(t):
        chave = next((v for k, v in GUIAS.items() if k in m.group(1)), None)
        g = _guia(chave) if chave else None
        if not g:
            return None
        txt = next((_limpa(b["text"]) for b in g.get("about", []) if b.get("t") == "p" and b.get("text")), "")
        return _limpa(f"{g['title']}. {g.get('desc', '')} {txt}")[:420]
    return None


def _texto(b: dict) -> str:
    """Texto falavel de um bloco do guia: paragrafos, avisos, titulos e linhas de tabela (codigo de regex fica fora)."""
    if b.get("t") in ("p", "callout", "h"):
        return _limpa(b.get("text") or b.get("title") or "")
    if b.get("t") == "table":
        return " ".join(_limpa(" - ".join(r)) + "." for r in b.get("rows", []))
    return ""


def contexto(pergunta: str, limite: int = 3500) -> str:
    """Trechos dos guias que casam com a pergunta, para a IA responder com base neles (vazio se nada casa)."""
    p = pergunta.lower()
    jogo = bool(MARCA.search(p))  # "regex" ou "craft" soltos podem ser outra coisa: so com cara de PoE
    achou = [v for k, v in GUIAS.items() if k in p and (jogo or k in ESPECIFICAS)]
    out = []
    for chave in dict.fromkeys(achou):
        if g := _guia(chave):
            blocos = g.get("about", []) + [b for c in g.get("chapters", []) for b in c.get("blocks", [])]
            corpo = " ".join(filter(None, (_texto(b) for b in blocos)))
            out.append(f"[{g['title']}] {_limpa(g.get('desc', ''))} {corpo}")
    return "\n".join(out)[:limite]


if __name__ == "__main__":
    assert responder("bonus da campanha ato 1") and "Clearfell" in responder("bonus da campanha ato 1")
    assert responder("onde pego resistencia") and responder("bonus da campanha ato 9") is None
    assert "Breach" in responder("guia de breach") and responder("guia de culinaria") is None
    assert contexto("como farmo delirium e breach") and contexto("oi") == "" and contexto("regex pra email") == ""
    assert contexto("regex do poe2 pra waystone")
    ESTADO = Path(__import__("tempfile").gettempdir()) / "poe2_teste.json"
    assert "ato 2" in responder("estou no ato 2") and "Spires" in responder("bonus do ato atual")
    assert responder("proximo ato").startswith("Ato 3") and responder("estou no ato 9").startswith("Só")
    ESTADO.unlink()
    print("ok:", len(_bonus()), "bonus,", len(list((DADOS / "guias").glob("*.json"))), "guias")
