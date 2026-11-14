"""Jogos de futebol de um time: ultimo resultado, proximo jogo, placar ao vivo e posicao na tabela.

Fonte: API publica da ESPN (site.api.espn.com), gratis e sem chave, em JSON (bem mais confiavel que ler
paginas de busca). Cobre Brasileirao A e B, Copa do Brasil, Libertadores, Sul-Americana, as ligas grandes da
Europa, Argentina, Champions e a selecao. So biblioteca padrao; tudo so leitura.

- `do_texto(frase)`: sem internet, diz se a frase e pergunta de jogo de um time conhecido (trava do cerebro).
- `responder(pergunta)`: texto pronto para o modelo repetir, ou None se nao for pergunta de jogo / nao achar o time
  (ai o web.buscar segue para a busca normal).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

log = logging.getLogger("jarvis_voz.futebol")
API = "https://site.api.espn.com/apis/site/v2/sports/soccer/"
# ligas em que o time e procurado (a ordem decide o nome da competicao quando o mesmo jogo aparece em duas)
LEAGUES = {
    "bra.1": "Brasileirão", "bra.2": "Série B", "bra.copa_do_brazil": "Copa do Brasil",
    "conmebol.libertadores": "Libertadores", "conmebol.sudamericana": "Sul-Americana",
    "eng.1": "Campeonato Inglês", "esp.1": "Campeonato Espanhol", "ita.1": "Campeonato Italiano",
    "ger.1": "Campeonato Alemão", "fra.1": "Campeonato Francês", "por.1": "Campeonato Português",
    "arg.1": "Campeonato Argentino", "uefa.champions": "Champions League",
    "fifa.worldq.conmebol": "Eliminatórias", "fifa.friendly": "amistoso", "fifa.world": "Copa do Mundo",
}
FEM = {"bra.2", "bra.copa_do_brazil", "conmebol.libertadores", "conmebol.sudamericana", "uefa.champions",
       "fifa.world"}
# selecoes: a ESPN da o nome em ingles
NAT_PT = {"Brazil": "Brasil", "Germany": "Alemanha", "France": "França", "Spain": "Espanha", "England": "Inglaterra",
          "Italy": "Itália", "Netherlands": "Holanda", "Uruguay": "Uruguai", "Paraguay": "Paraguai",
          "Ecuador": "Equador", "Colombia": "Colômbia", "Bolivia": "Bolívia", "Japan": "Japão", "Mexico": "México",
          "United States": "Estados Unidos", "Morocco": "Marrocos", "Senegal": "Senegal", "India": "Índia",
          "South Korea": "Coreia do Sul", "Croatia": "Croácia", "Belgium": "Bélgica", "Switzerland": "Suíça",
          "Norway": "Noruega", "Tunisia": "Tunísia", "Ghana": "Gana", "Cameroon": "Camarões", "Egypt": "Egito"}


def _pelo(lg: str) -> str:
    name = LEAGUES[lg]
    if lg == "fifa.friendly":
        return "em amistoso"
    return ("pelas " if lg == "fifa.worldq.conmebol" else "pela " if lg in FEM else "pelo ") + name


# apelidos e nomes em portugues -> nome do time na ESPN (normalizado)
ALIASES = {
    "mengao": "flamengo", "mengo": "flamengo", "timao": "corinthians", "curintia": "corinthians",
    "verdao": "palmeiras", "peixe": "santos", "spfc": "sao paulo", "tricolor paulista": "sao paulo",
    "galo": "atletico mg", "atletico mineiro": "atletico mg", "atletico": "atletico mg",
    "furacao": "athletico pr", "athletico paranaense": "athletico pr", "atletico paranaense": "athletico pr",
    "athletico": "athletico pr", "colorado": "internacional", "inter": "internacional",
    "tricolor gaucho": "gremio", "fogao": "botafogo", "fluzao": "fluminense", "raposa": "cruzeiro",
    "vasco": "vasco da gama", "vascao": "vasco da gama", "massa bruta": "red bull bragantino",
    "bragantino": "red bull bragantino", "coxa": "coritiba", "chape": "chapecoense", "leao da barra": "vitoria",
    "bahea": "bahia", "esquadrao": "bahia", "coelho": "america mineiro", "america mg": "america mineiro",
    "selecao": "brazil", "selecao brasileira": "brazil", "brasil": "brazil", "uruguai": "uruguay",
    "alemanha": "germany", "franca": "france", "espanha": "spain", "inglaterra": "england", "italia": "italy",
    "holanda": "netherlands", "paraguai": "paraguay", "equador": "ecuador", "peru": "peru",
    "barca": "barcelona", "bayern": "bayern munich", "bayern de munique": "bayern munich", "psg": "paris saint germain",
    "inter de milao": "internazionale", "inter milao": "internazionale", "milan": "ac milan", "boca": "boca juniors",
    "river": "river plate", "atletico de madrid": "atletico madrid", "manchester united": "manchester united",
}
# nomes que a trava do cerebro reconhece sem internet (os da ESPN entram tambem, depois da primeira busca)
STATIC_TEAMS = set(ALIASES) | {
    "flamengo", "corinthians", "palmeiras", "santos", "sao paulo", "cruzeiro", "gremio", "internacional",
    "botafogo", "fluminense", "vasco da gama", "bahia", "vitoria", "fortaleza", "ceara", "sport", "coritiba",
    "athletico pr", "atletico mg", "mirassol", "juventude", "goias", "remo", "paysandu", "chapecoense",
    "america mineiro", "cuiaba", "avai", "criciuma", "ponte preta", "guarani", "nautico", "santa cruz", "crb",
    "abc", "red bull bragantino", "real madrid", "barcelona", "liverpool", "manchester city", "chelsea", "arsenal",
    "juventus", "benfica", "boca juniors", "river plate", "argentina", "atletico madrid",
}
SPORT_RX = re.compile(r"\b(jogo|jogos|joga|jogou|jogar|jogam|partida|placar|ganhou|perdeu|empatou|venceu|vence|"
                      r"ganha|perde|vitoria|derrota|empate|resultado|rodada|campeonato|brasileirao|libertadores|copa do brasil|tabela|"
                      r"classificacao|posicao|colocacao|lugar na tabela|gols?|enfrenta|contra quem|x)\b")
# pedido de ver/abrir (stream, video) ou de canal: isso fica com o modelo / a busca normal
NOT_DATA_RX = re.compile(r"\b(abr[ea]|abrir|assist\w*|coloca|toca|canal|onde passa|transmiss\w*|ingresso\w*|"
                         r"melhores momentos|video|gols do jogo)\b")
WEEKDAYS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
# nomes de times da ESPN que sao palavras comuns em portugues ("como foram os jogos" nao e o Como da Italia)
COMMON = {"como", "real", "union", "nacional", "america", "athletic", "sporting", "racing", "club", "city", "united",
          "santa", "independiente", "universidad", "liga", "deportivo", "ponte", "nautico", "porto", "lens", "nice",
          "angers", "brest", "metz", "lorient", "paris", "rio", "vitoria"}

_lock = threading.Lock()
_teams: dict = {"at": 0.0, "by_league": {}}  # liga -> [(id, nomes normalizados, nome bonito)]


def _pt(name):
    return NAT_PT.get(name, name)


def _norm(s: str) -> str:
    import web

    return re.sub(r"[^a-z0-9]+", " ", web.norm(s)).strip()


def _json(url: str, timeout: float = 6.0):
    import web

    return json.loads(web._get(url, timeout=timeout))


def _load_teams() -> dict:
    with _lock:
        if _teams["by_league"] and time.time() - _teams["at"] < 12 * 3600:
            return _teams["by_league"]

    def one(lg):
        try:
            data = _json(API + lg + "/teams")
            out = []
            for t in data["sports"][0]["leagues"][0]["teams"]:
                t = t["team"]
                names = {_norm(t.get(k) or "") for k in ("displayName", "shortDisplayName", "name")}
                names.discard("")
                if any(n.startswith("tbd") for n in names):
                    continue
                out.append((t["id"], names, _pt(t.get("displayName") or t.get("name"))))
            return lg, out
        except Exception as e:
            log.warning("futebol: lista de times de %s falhou: %s", lg, e)
            return lg, None

    with ThreadPoolExecutor(8) as ex:
        res = dict(ex.map(one, LEAGUES))
    with _lock:
        old = _teams["by_league"]
        _teams["by_league"] = {lg: (v if v is not None else old.get(lg, [])) for lg, v in res.items()}
        if any(v for v in res.values()):
            _teams["at"] = time.time()
        return _teams["by_league"]


def _spans(text: str, names) -> list[tuple[int, int, str]]:
    """(inicio, fim, nome) de cada nome que aparece como palavra inteira, o mais longo primeiro, sem sobrepor."""
    found = []
    for n in sorted(names, key=len, reverse=True):
        for m in re.finditer(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", text):
            if not any(a < m.end() and m.start() < b for a, b, _ in found):
                found.append((m.start(), m.end(), n))
    return sorted(found)


def do_texto(frase: str):
    """Pergunta de jogo de um time conhecido? Sem internet (usa os nomes fixos + os ja baixados da ESPN)."""
    t = _norm(frase)
    if not SPORT_RX.search(t) or NOT_DATA_RX.search(t):
        return None
    names = set(STATIC_TEAMS)
    for teams in _teams["by_league"].values():
        for _, ns, _ in teams:
            names |= {n for n in ns if len(n) >= 4 and n not in COMMON}
    sp = _spans(t, names)
    return sp[0][2] if sp else None


def _find_teams(text: str) -> list[dict]:
    """Times citados na pergunta, na ordem da fala: [{id, nome, ligas}]."""
    by_league = _load_teams()
    index: dict[str, tuple] = {}
    for lg, teams in by_league.items():
        for tid, names, pretty in teams:
            for n in names:
                if len(n) >= 3:
                    index.setdefault(n, (tid, pretty))
    keys = set(index) | {a for a, target in ALIASES.items() if target in index}
    out: list[dict] = []
    spans = _spans(text, keys)
    # "como foram os jogos do Sao Paulo": "como" nao e time; "o Vitoria ganhou?" e (se for o unico citado)
    other = any(n not in COMMON for _, _, n in spans)
    spans = [x for x in spans if x[2] not in COMMON or (not other and x[2] in STATIC_TEAMS)]
    for _, _, n in spans:
        tid, pretty = index[ALIASES.get(n, n)] if n not in index else index[n]
        if any(o["id"] == tid for o in out):
            continue
        leagues = [lg for lg, teams in by_league.items() if any(x[0] == tid for x in teams)]
        out.append({"id": tid, "nome": pretty, "ligas": leagues})
    return out


def _when(dt: datetime, now: datetime) -> str:
    d = (dt.date() - now.date()).days
    hora = f"{dt.hour}h{dt.minute:02d}" if dt.minute else f"{dt.hour}h"
    rel = {0: "hoje", 1: "amanhã", -1: "ontem"}.get(d)
    base = f"{WEEKDAYS[dt.weekday()]} {dt:%d/%m}"
    return f"{rel} ({base})" if rel else base, hora


def _parse(ev: dict, lg: str) -> dict | None:
    try:
        c = ev["competitions"][0]
        dt = datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).astimezone()
        side = {}
        for x in c["competitors"]:
            sc = x.get("score")
            sc = sc.get("displayValue") if isinstance(sc, dict) else sc
            side[x.get("homeAway") or ("home" if not side else "away")] = {
                "id": x["team"]["id"], "nome": _pt(x["team"].get("displayName")), "gols": sc, "venceu": x.get("winner")}
        st = c.get("status") or ev.get("status") or {}
        return {"id": ev.get("id"), "dt": dt, "liga": lg, "casa": side["home"], "fora": side["away"],
                "estado": (st.get("type") or {}).get("state"), "fim": (st.get("type") or {}).get("completed"),
                "status": (st.get("type") or {}).get("name", ""), "relogio": st.get("displayClock"),
                "local": (c.get("venue") or {}).get("fullName")}
    except Exception:
        return None


def _schedule(team: dict) -> list[dict]:
    """Todos os jogos do time nas ligas em que ele aparece (passados e futuros)."""
    urls = []
    for lg in team["ligas"]:
        base = f"{API}{lg}/teams/{team['id']}/schedule"
        urls += [(lg, base), (lg, base + "?fixture=true")]

    def one(item):
        lg, url = item
        for tentativa in (1, 2):  # a ESPN as vezes demora no handshake: tenta de novo uma vez
            try:
                return lg, _json(url)
            except Exception as e:
                if tentativa == 2:
                    log.warning("futebol: agenda %s falhou: %s", url, e)
        return lg, {}

    with ThreadPoolExecutor(8) as ex:
        pages = list(ex.map(one, urls))
    events, seen = [], set()
    for lg, page in pages:
        for ev in page.get("events") or []:
            p = _parse(ev, lg)
            if p and p["id"] not in seen:
                seen.add(p["id"])
                events.append(p)
    events.sort(key=lambda e: e["dt"])
    return events


def _live(ev: dict) -> dict:
    """Placar do momento pelo scoreboard da liga (a agenda do time atualiza devagar)."""
    try:
        day = ev["dt"].astimezone().strftime("%Y%m%d")
        data = _json(f"{API}{ev['liga']}/scoreboard?dates={day}")
        for x in data.get("events") or []:
            if x.get("id") == ev["id"]:
                return _parse(x, ev["liga"]) or ev
    except Exception as e:
        log.warning("futebol: placar ao vivo falhou: %s", e)
    return ev


def _score_line(e: dict, team_id: str) -> str:
    h, a = e["casa"], e["fora"]
    line = f"{h['nome']} {h['gols']} x {a['gols']} {a['nome']}"
    me, other = (h, a) if h["id"] == team_id else (a, h)
    try:
        g_me, g_ot = int(me["gols"]), int(other["gols"])
    except (TypeError, ValueError):
        return line
    if g_me != g_ot:
        res = f"vitória do {me['nome']}" if g_me > g_ot else f"derrota do {me['nome']}"
    elif me.get("venceu") or other.get("venceu"):
        quem = me["nome"] if me.get("venceu") else other["nome"]
        res = f"empate no tempo normal, {quem} venceu nos pênaltis"
    else:
        res = "empate"
    return f"{line} ({res})"


def _game_line(e: dict, now: datetime) -> str:
    dia, hora = _when(e["dt"], now)
    where = f", no {e['local']}" if e.get("local") else ""
    return f"{e['casa']['nome']} x {e['fora']['nome']}, {dia} às {hora}, {_pelo(e['liga'])}{where}"


SEM_PROXIMO = "Nenhum jogo marcado encontrado na ESPN."


def responder(pergunta: str, now: datetime | None = None) -> str | None:
    t = _norm(pergunta)
    if not SPORT_RX.search(t) or NOT_DATA_RX.search(t):
        return None
    try:
        teams = _find_teams(t)
    except Exception as e:
        log.warning("futebol: %s", e)
        return None
    if not teams:
        return None
    team = teams[0]
    try:
        events = _schedule(team)
    except Exception as e:
        log.warning("futebol: %s", e)
        return None
    if not events and not re.search(r"(posicao|classificacao|tabela|lugar|colocacao|pontos)", t):
        return None
    now = now or datetime.now().astimezone()
    vs = teams[1] if len(teams) > 1 else None
    if vs:  # "Flamengo x Palmeiras": so os jogos entre os dois (se nao houver, ignora o segundo)
        both = [e for e in events if vs["id"] in (e["casa"]["id"], e["fora"]["id"])]
        events = both or events
        if not both:
            vs = None
    done = [e for e in events if e["fim"] or e["estado"] == "post"]
    done = [e for e in done if "POSTPONED" not in e["status"] and "CANCELED" not in e["status"]]
    live = [e for e in events if e["estado"] == "in" or
            (e["estado"] == "pre" and timedelta(0) <= now - e["dt"] <= timedelta(hours=3))]
    coming = [e for e in events if e["estado"] == "pre" and e["dt"] > now
              and "POSTPONED" not in e["status"] and "CANCELED" not in e["status"]]

    want_last = bool(re.search(r"\b(ultim[oa]s?|quanto foi|ganhou|perdeu|empatou|venceu|jogou|resultado|ontem|"
                               r"como foi)\b", t))
    want_next = bool(re.search(r"\b(proxim[oa]s?|quando|que horas|vai jogar|joga|jogam|enfrenta|contra quem|"
                               r"amanha|hoje|domingo|sabado|calendario|agenda)\b", t))
    want_pos = bool(re.search(r"\b(posicao|classificacao|tabela|lugar|colocacao|pontos)\b", t))
    several = bool(re.search(r"\b(proximos jogos|ultimos jogos|ultimos resultados|calendario|agenda)\b", t))
    if not (want_last or want_next or want_pos):
        want_last = want_next = True

    agora = f"agora são {now:%H:%M} de {WEEKDAYS[now.weekday()]} {now:%d/%m}"
    lines = [f"FUTEBOL ({team['nome']}{' x ' + vs['nome'] if vs else ''}; dados da ESPN, {agora}, horários locais)."]
    for e in live[:1]:
        e = _live(e)
        if e["estado"] == "in":
            clock = f", {e['relogio']}" if e.get("relogio") and e["relogio"] != "0'" else ""
            lines.append(f"AO VIVO agora: {e['casa']['nome']} {e['casa']['gols']} x {e['fora']['gols']} "
                         f"{e['fora']['nome']}{clock}, {_pelo(e['liga'])}.")
        elif e["fim"]:
            done.append(e)
    if want_last or (not coming and not live):
        for i, e in enumerate(done[-3:][::-1] if several else done[-1:]):
            dia, _ = _when(e["dt"], now)
            lines.append(("Último jogo: " if i == 0 else "Antes: ") + f"{_score_line(e, team['id'])}, {dia}, "
                         f"{_pelo(e['liga'])}.")
        if not done:
            lines.append("Nenhum jogo terminado encontrado nesta temporada.")
    if want_next or (not done):
        nxt = coming[:3] if several else coming[:1]
        for i, e in enumerate(nxt):
            lines.append(("Próximo jogo: " if i == 0 else "Depois: ") + _game_line(e, now) + ".")
        if not coming and not live:
            lines.append(SEM_PROXIMO)
    if want_pos:
        pos = _table_line(team)
        if pos:
            lines.append(pos)
    if len(lines) < 2:  # nada util (ex.: liga sem tabela): a busca normal tenta
        return None
    lines.append("Responda o que o usuário perguntou com estes dados, em poucas frases, sem inventar outros jogos.")
    return "\n".join(lines)


def _table_line(team: dict) -> str:
    """Posicao na tabela da liga principal do time (pontos, campanha e o lider)."""
    lg = team["ligas"][0]
    try:
        data = _json(f"https://site.api.espn.com/apis/v2/sports/soccer/{lg}/standings")
        groups = data.get("children") or [data]
        for g in groups:
            entries = (g.get("standings") or {}).get("entries") or []
            for x in entries:
                if x["team"]["id"] != team["id"]:
                    continue
                st = {s.get("name"): s.get("displayValue") for s in x.get("stats", [])}
                no = _pelo(lg).replace("pelo ", "no ").replace("pela ", "na ").replace("pelas ", "nas ")
                lead = entries[0] if entries and entries[0] is not x else None
                lead_s = ""
                if lead:
                    lp = {s.get("name"): s.get("displayValue") for s in lead.get("stats", [])}
                    lead_s = f" Líder: {_pt(lead['team'].get('displayName'))} com {lp.get('points')} pontos."
                return (f"Tabela: {st.get('rank')}º lugar {no}, {st.get('points')} pontos em {st.get('gamesPlayed')} "
                        f"jogos ({st.get('wins')} vitórias, {st.get('ties')} empates, {st.get('losses')} derrotas)."
                        + lead_s)
    except Exception as e:
        log.warning("futebol: tabela de %s falhou: %s", lg, e)
    return ""
