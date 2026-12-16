"""'Bom dia, o que aconteceu?': junta o que rolou desde o ultimo resumo e conta para voce.

Fontes sao plugins (dicionario SOURCES): cada uma coleta itens desde um horario e
devolve uma lista de dicts:
    {"src": id, "kind": "feito|falhou|esperando|aviso|info", "title": ..., "detail": ..., "ts": epoch}

Tudo e lido localmente e so para leitura. Bancos de outros apps sao copiados para uma
pasta temporaria antes de abrir (nunca mexemos nos originais).
O modelo local (qwen3:8b) so escreve o resumo falado; a lista detalhada e montada sem LLM.
"""

from __future__ import annotations

import base64
import ctypes
import datetime as dt
import email.header
import glob
import imaplib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path
from xml.etree import ElementTree

log = logging.getLogger("jarvis_voz.bomdia")
HOME = Path(os.path.expanduser("~"))
OLLAMA = "http://127.0.0.1:11434"

KIND_ORDER = {"falhou": 0, "esperando": 1, "aviso": 2, "feito": 3, "info": 4}


def _item(src, kind, title, detail="", ts=0.0, **extra):
    d = {"src": src, "kind": kind, "title": (title or "").strip()[:200], "detail": (detail or "").strip()[:400], "ts": ts}
    d.update(extra)
    return d


def _short(text: str, n: int = 140) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _copy_db(src: Path) -> Path | None:
    if not src.exists():
        return None
    tmp = Path(tempfile.mkdtemp(prefix="jarvis_"))
    dst = tmp / src.name
    for ext in ("", "-wal", "-shm"):
        p = Path(str(src) + ext)
        if p.exists():
            shutil.copy2(p, Path(str(dst) + ext))
    return dst


def _iso(ts: str) -> float:
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _project(cwd: str) -> str:
    name = Path(cwd or "").name or cwd or "?"
    if "scratch-workspaces" in (cwd or ""):
        return "uma conversa sem pasta"
    if re.match(r"agent-[0-9a-f]{8}-", name):
        return "um agente do OpenBot"
    return name


def _clean_prompt(text: str) -> str:
    text = re.sub(r"\[Image[^\]]*\]", "", text or "")  # imagens coladas
    return re.sub(r"\s+", " ", text).strip() or "(imagem)"


# ---------------------------------------------------------------- agentes de IA
def collect_claude_code(since: float, settings: dict) -> list[dict]:
    out = []
    for f in glob.glob(str(HOME / ".claude" / "projects" / "*" / "*.jsonl")):
        try:
            if os.path.getmtime(f) < since:
                continue
            first, last, cwd, turns, errors, last_ts = "", "", "", 0, 0, 0.0
            with open(f, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    ts = _iso(o.get("timestamp", ""))
                    if ts and ts < since:
                        continue
                    cwd = o.get("cwd") or cwd
                    msg = o.get("message") or {}
                    content = msg.get("content")
                    if o.get("type") == "user":
                        if isinstance(content, str) and content.strip() and not content.startswith("<"):
                            turns += 1
                            first = first or content
                        elif isinstance(content, list):
                            for c in content:
                                if c.get("type") == "tool_result" and c.get("is_error"):
                                    errors += 1
                                elif c.get("type") == "text" and not c.get("text", "").startswith("<"):
                                    turns += 1
                                    first = first or c.get("text", "")
                    elif o.get("type") == "assistant" and isinstance(content, list):
                        for c in content:
                            if c.get("type") == "text" and c.get("text", "").strip():
                                last = c["text"]
                    last_ts = max(last_ts, ts)
            if not turns:
                continue
            title = f"Claude Code em {_project(cwd)}: {_short(_clean_prompt(first), 80)}"
            detail = f"{turns} pedido{'s' if turns > 1 else ''}. Por último: {_short(last, 160)}" if last else f"{turns} pedidos"
            kind = "falhou" if errors >= 3 and not last else "feito"
            if re.search(r"(hit your .*limit|usage limit|limite de uso)", last or "", re.I):
                kind = "aviso"
                title = f"Claude Code chegou ao limite de uso ({_project(cwd)})"
            out.append(_item("agentes", kind, title, detail, last_ts or os.path.getmtime(f), agent="Claude Code"))
        except Exception:
            log.exception("claude code: %s", f)
    return out


def collect_codex(since: float, settings: dict) -> list[dict]:
    out = []
    for f in glob.glob(str(HOME / ".codex" / "sessions" / "**" / "*.jsonl"), recursive=True):
        try:
            if os.path.getmtime(f) < since:
                continue
            first, last, cwd, turns = "", "", "", 0
            with open(f, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    p = o.get("payload") or {}
                    if o.get("type") == "session_meta":
                        cwd = p.get("cwd", "")
                    elif o.get("type") == "response_item" and p.get("role") in ("user", "assistant"):
                        texts = [c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict)]
                        text = " ".join(t for t in texts if t and not t.startswith("<"))
                        if not text.strip():
                            continue
                        if p["role"] == "user":
                            turns += 1
                            first = first or text
                        else:
                            last = text
            if turns:
                out.append(_item("agentes", "feito", f"Codex em {_project(cwd)}: {_short(first, 80)}",
                                 f"Por último: {_short(last, 160)}" if last else "", os.path.getmtime(f), agent="Codex"))
        except Exception:
            log.exception("codex: %s", f)
    return out


def collect_openbot(since: float, settings: dict) -> list[dict]:
    db = _copy_db(Path(os.path.expandvars(r"%APPDATA%\OpenBot\openbot.db")))
    if not db:
        return []
    out = []
    try:
        c = sqlite3.connect(db)
        c.row_factory = sqlite3.Row
        agents = {}
        for r in c.execute("select agent_id, agent_json from projection_agents"):
            try:
                a = json.loads(r["agent_json"])
                agents[r["agent_id"]] = a.get("name") or a.get("displayName") or a.get("provider") or "agente"
            except Exception:
                pass
        since_iso = dt.datetime.fromtimestamp(since, dt.timezone.utc).isoformat()
        rows = c.execute("""select t.status, t.completed_at, t.started_at, th.title, th.agent_id
                            from projection_turns t join projection_threads th on th.thread_id = t.thread_id
                            where coalesce(t.completed_at, t.started_at) >= ? order by t.started_at""", (since_iso,)).fetchall()
        by_thread: dict = {}
        for r in rows:
            key = (r["agent_id"], r["title"])
            d = by_thread.setdefault(key, {"done": 0, "failed": 0, "running": 0, "ts": 0.0})
            st = (r["status"] or "").lower()
            if st in ("completed", "complete", "done", "succeeded"):
                d["done"] += 1
            elif st in ("failed", "error", "errored", "cancelled", "interrupted"):
                d["failed"] += 1
            else:
                d["running"] += 1
            d["ts"] = max(d["ts"], _iso(r["completed_at"] or r["started_at"] or ""))
        for (agent_id, title), d in by_thread.items():
            who = agents.get(agent_id, "agente")
            if d["failed"]:
                out.append(_item("agentes", "falhou", f"OpenBot ({who}): {_short(title or 'tarefa', 80)}",
                                 f"{d['failed']} falha(s), {d['done']} concluída(s).", d["ts"], agent="OpenBot"))
            elif d["running"]:
                out.append(_item("agentes", "esperando", f"OpenBot ({who}): {_short(title or 'tarefa', 80)}",
                                 "Ainda em andamento ou esperando você.", d["ts"], agent="OpenBot"))
            else:
                out.append(_item("agentes", "feito", f"OpenBot ({who}): {_short(title or 'tarefa', 80)}",
                                 f"{d['done']} etapa(s) concluída(s).", d["ts"], agent="OpenBot"))
        for r in c.execute("select routine_name, status, error, created_at from projection_routine_runs where created_at >= ?",
                           (since_iso,)):
            kind = "falhou" if r["error"] else "feito"
            out.append(_item("agentes", kind, f"Rotina do OpenBot: {r['routine_name']}", _short(r["error"] or r["status"] or ""),
                             _iso(r["created_at"]), agent="OpenBot"))
    except Exception:
        log.exception("openbot")
    finally:
        shutil.rmtree(db.parent, ignore_errors=True)
    return out


def collect_bagidea(since: float, settings: dict) -> list[dict]:
    path = Path(r"E:\BagIdeaOffice\app\daemon\journal.jsonl")
    if not path.exists():
        path = Path(os.path.expandvars(r"%LOCALAPPDATA%\BagIdeaOffice\app\daemon\journal.jsonl"))
    if not path.exists() or path.stat().st_mtime < since:
        return []
    out, counts = [], {}
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except Exception:
                continue
            ts = float(o.get("ts", 0)) / 1000
            if ts < since or o.get("ambient") or o.get("social"):
                continue
            t = str(o.get("type", ""))
            counts[t] = counts.get(t, 0) + 1
            if re.search(r"(done|complete|finish|error|fail|proposal)", t):
                kind = "falhou" if re.search(r"(error|fail)", t) else "esperando" if "proposal" in t else "feito"
                out.append(_item("agentes", kind, f"BagIdea ({o.get('agent', 'escritório')}): {_short(o.get('text') or t, 90)}",
                                 "", ts, agent="BagIdea"))
    return out[-8:]


def collect_jarvis(since: float, settings: dict, events=None) -> list[dict]:
    if events is None:
        return []
    out = []
    evs = events.since(since)
    talks = [e for e in evs if e["kind"] == "conversa"]
    if talks:
        out.append(_item("jarvis", "info", f"Conversamos {len(talks)} vez{'es' if len(talks) > 1 else ''}",
                         f"A última: \u201c{_short(talks[-1]['title'], 80)}\u201d", talks[-1]["ts"]))
    for e in evs:
        if e["kind"] in ("reuniao", "aula"):
            out.append(_item("jarvis", "feito", e["title"], _short(e.get("detail", ""), 200), e["ts"]))
        elif e["kind"] == "erro":
            out.append(_item("jarvis", "falhou", e["title"], _short(e.get("detail", ""), 160), e["ts"]))
    pend = [p for p in events.pending() if p["kind"] == "tarefa"]
    if pend:
        out.append(_item("jarvis", "esperando", f"{len(pend)} tarefa{'s' if len(pend) > 1 else ''} de reunião em aberto",
                         "; ".join(_short(p["title"], 60) for p in pend[:4]), time.time()))
    return out


# ---------------------------------------------------------------- Windows
def _ps_json(script: str, timeout: int = 40):
    script = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + script  # acentos corretos
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, creationflags=0x08000000)
    txt = (r.stdout or "").strip()
    if not txt:
        return []
    data = json.loads(txt)
    return data if isinstance(data, list) else [data]


def collect_tasks(since: float, settings: dict) -> list[dict]:
    """Tarefas agendadas do Windows (fora as do proprio sistema) que rodaram desde 'since'."""
    since_s = dt.datetime.fromtimestamp(since).strftime("%Y-%m-%dT%H:%M:%S")
    script = (f"$s=[datetime]'{since_s}'; Get-ScheduledTask | Where-Object {{ $_.TaskPath -notlike '\\Microsoft\\*' }} | "
              "ForEach-Object { $i = $_ | Get-ScheduledTaskInfo; if ($i.LastRunTime -ge $s) { "
              "[pscustomobject]@{n=$_.TaskName; t=$i.LastRunTime.ToString('o'); r=$i.LastTaskResult} } } | ConvertTo-Json -Compress")
    out, ok_names = [], []
    for t in _ps_json(script):
        # nome limpo: sem o SID do usuario nem GUIDs que o Windows cola no fim
        name = re.sub(r"[-_ ]?(S-1-5-[\d-]+|\{?[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}\}?)$", "", t["n"]).strip() or t["n"]
        ok = int(t.get("r", 0)) in (0, 267009, 267011, 267014)  # ok, em execucao, nunca rodou, encerrada pelo usuario
        if ok:
            ok_names.append(name)
        else:
            out.append(_item("windows", "falhou", f"A tarefa agendada “{name}” falhou",
                             f"Código de saída {t['r']}.", _iso(t["t"])))
    if ok_names:  # as que deram certo viram uma linha so (sao muitas e sao rotina)
        uniq = sorted(set(ok_names))
        out.append(_item("windows", "feito", f"{len(ok_names)} tarefa{'s' if len(ok_names) > 1 else ''} agendada{'s' if len(ok_names) > 1 else ''} rodaram bem",
                         ", ".join(uniq[:5]) + ("…" if len(uniq) > 5 else ""), time.time()))
    return out


def collect_system(since: float, settings: dict) -> list[dict]:
    """Reinicios, desligamentos inesperados, atualizacoes e programas que travaram."""
    since_s = dt.datetime.fromtimestamp(since).strftime("%Y-%m-%dT%H:%M:%S")
    script = (f"$s=[datetime]'{since_s}'; $e=@(); "
              "$e += Get-WinEvent -FilterHashtable @{LogName='System'; StartTime=$s; Id=1074,6008,41,19,20} -ErrorAction SilentlyContinue; "
              "$e += Get-WinEvent -FilterHashtable @{LogName='Application'; StartTime=$s; Id=1000,1002; ProviderName='Application Error','Application Hang'} -ErrorAction SilentlyContinue; "
              "$e | Select-Object -First 60 | ForEach-Object { [pscustomobject]@{id=$_.Id; p=$_.ProviderName; t=$_.TimeCreated.ToString('o'); "
              "m=($_.Message -split \"`n\")[0]; a=$(if ($_.Properties.Count) { [string]$_.Properties[0].Value } else { '' })} } | ConvertTo-Json -Compress")
    out, crashes, updates = [], {}, []
    for e in _ps_json(script, timeout=60):
        eid, ts, msg = int(e["id"]), _iso(e["t"]), e.get("m", "")
        if eid == 1074:
            if any(i["title"] == "O PC foi reiniciado ou desligado" and abs(i["ts"] - ts) < 600 for i in out):
                continue
            out.append(_item("windows", "info", "O PC foi reiniciado ou desligado", _short(msg, 160), ts))
        elif eid in (6008, 41):
            if any(i["title"].startswith("O PC desligou sem avisar") and abs(i["ts"] - ts) < 120 for i in out):
                continue  # 41 e 6008 contam a mesma queda
            out.append(_item("windows", "aviso", "O PC desligou sem avisar (queda de energia ou travamento)",
                             time.strftime("%d/%m às %H:%M", time.localtime(ts)), ts))
        elif eid in (19, 20) and "WindowsUpdateClient" not in e.get("p", ""):
            continue  # o mesmo numero de evento e usado por outras partes do Windows (falso alarme)
        elif eid == 19:
            updates.append(_short(re.sub(r"^.*?atualiza\w+:\s*", "", msg, flags=re.I), 90))
        elif eid == 20:
            out.append(_item("windows", "falhou", "Uma atualização do Windows falhou", _short(msg, 160), ts))
        elif eid in (1000, 1002):
            app = (e.get("a") or "um programa").replace(".exe", "")
            crashes[app] = crashes.get(app, 0) + 1
    if updates:
        out.append(_item("windows", "feito", f"{len(updates)} atualização(ões) do Windows instalada(s)", "; ".join(updates[:3]), time.time()))
    for app, n in crashes.items():
        out.append(_item("windows", "aviso", f"{app} travou{'' if n == 1 else f' {n} vezes'}", "", time.time()))
    return out


def collect_downloads(since: float, settings: dict) -> list[dict]:
    folder = HOME / "Downloads"
    files = [p for p in folder.glob("*") if p.is_file() and p.stat().st_mtime >= since and not p.name.endswith((".crdownload", ".tmp", ".part"))]
    if not files:
        return []
    files.sort(key=lambda p: p.stat().st_mtime)
    names = ", ".join(p.name for p in files[-4:])
    return [_item("windows", "feito", f"{len(files)} download{'s' if len(files) > 1 else ''} concluído{'s' if len(files) > 1 else ''}",
                  names, files[-1].stat().st_mtime)]


APP_NAMES = {
    "app.openbot.desktop": "OpenBot", "Windows.Defender.SecurityCenter": "Segurança do Windows",
    "Windows.SystemToast.LowDisk": "Pouco espaço em disco", "Microsoft.SkyDrive.Desktop": "OneDrive",
    "MicrosoftWindows.Client.WebExperience_cw5n1h2txyewy!Widgets": "Widgets",
}
NOTIF_SKIP = ("Widgets", "ScreenSketch")


def _app_name(pid: str) -> str:
    if pid in APP_NAMES:
        return APP_NAMES[pid]
    m = re.match(r"([A-Za-z]+)[_.!]", pid)
    base = pid.split("!")[-1] if "!" in pid else pid.split(".")[-1]
    return (base if base and base.lower() not in ("app", "desktop") else (m.group(1) if m else pid)).replace("_", " ")


def collect_notifications(since: float, settings: dict) -> list[dict]:
    """Historico de notificacoes do Windows (qualquer app: Vynco, OpenBot, e-mail, etc.)."""
    db = _copy_db(Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db")))
    if not db:
        return []
    out, skip = [], set(settings.get("notif_exclude") or [])
    try:
        c = sqlite3.connect(db)
        ft_since = int((since + 11644473600) * 10_000_000)  # epoch -> FILETIME
        rows = c.execute("""select h.PrimaryId, n.Payload, n.ArrivalTime from Notification n
                            join NotificationHandler h on h.RecordId = n.HandlerId
                            where n.Type = 'toast' and n.ArrivalTime >= ? order by n.ArrivalTime""", (ft_since,)).fetchall()
        by_app: dict = {}
        for pid, payload, at in rows:
            name = _app_name(pid)
            if name in skip or any(s in pid for s in NOTIF_SKIP):
                continue
            try:
                xml = payload.decode("utf-8", "ignore") if isinstance(payload, bytes) else payload
                texts = [t.text for t in ElementTree.fromstring(xml).iter("text") if t.text]
            except Exception:
                texts = []
            if not texts:
                continue
            by_app.setdefault(name, []).append((at / 10_000_000 - 11644473600, " — ".join(texts[:2])))
        for name, items in by_app.items():
            warn = name in ("Segurança do Windows", "Pouco espaço em disco")
            last = items[-1]
            detail = "; ".join(_short(t, 90) for _, t in items[-3:])
            out.append(_item("avisos", "aviso" if warn else "info",
                             f"{name}: {len(items)} " + ("notificações" if len(items) > 1 else "notificação"), detail, last[0], app=name))
    except Exception:
        log.exception("notificacoes")
    finally:
        shutil.rmtree(db.parent, ignore_errors=True)
    return out


# ---------------------------------------------------------------- agenda (link ICS) e e-mail (IMAP)
def _ics_events(text: str):
    text = re.sub(r"\r?\n[ \t]", "", text)  # desdobra linhas
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, flags=re.S):
        f = {}
        for line in block.strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                name = k.split(";")[0].upper()
                if name == "EXDATE":  # pode haver varias linhas EXDATE
                    f.setdefault("_EXDATE", []).append((k, v.strip()))
                f.setdefault(name, (k, v.strip()))
        yield f


def _ics_time(kv) -> dt.datetime | None:
    if not kv:
        return None
    key, v = kv
    try:
        if len(v) == 8:  # dia inteiro
            return dt.datetime.strptime(v, "%Y%m%d")
        utc = v.endswith("Z")
        d = dt.datetime.strptime(v.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
        if utc:
            return d.replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)
        tz = re.search(r"TZID=([^;:]+)", key or "")
        if tz:  # horario de outro fuso: converte para o do PC (sem tzdata, fica como esta)
            try:
                from zoneinfo import ZoneInfo

                d = d.replace(tzinfo=ZoneInfo(tz.group(1).strip('"'))).astimezone().replace(tzinfo=None)
            except Exception:
                pass
        return d
    except Exception:
        return None


_ICS_CACHE: dict[str, tuple[float, str]] = {}
WD = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _ics_text(url: str) -> str:
    hit = _ICS_CACHE.get(url)
    if hit and time.time() - hit[0] < 300:  # 5 min: varias perguntas seguidas nao baixam de novo
        return hit[1]
    req = urllib.request.Request(url.replace("webcal://", "https://"), headers={"User-Agent": "Donnie-local"})
    with urllib.request.urlopen(req, timeout=20) as r:
        text = r.read().decode("utf-8", "ignore")
    _ICS_CACHE[url] = (time.time(), text)
    return text


def _ics_exdates(ev: dict) -> set[dt.date]:
    out = set()
    for k, v in ev.get("_EXDATE", []):
        for part in v.split(","):
            d = _ics_time((k, part.strip()))
            if d:
                out.add(d.date())
    return out


def _last_day(d: dt.date) -> int:
    return ((d.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)).day


def _rule_hits(rule: dict, start: dt.date, d: dt.date) -> bool:
    """O dia d (>= start) cai na regra RRULE? DAILY/WEEKLY/MONTHLY/YEARLY com INTERVAL, BYDAY, BYMONTHDAY, BYMONTH."""
    freq, step = rule.get("FREQ", "").upper(), max(1, int(rule.get("INTERVAL", "1") or 1))
    byday = [x.strip().upper() for x in rule.get("BYDAY", "").split(",") if x.strip()]
    months = [int(x) for x in rule.get("BYMONTH", "").split(",") if x.strip().isdigit()]
    if months and d.month not in months:
        return False
    if freq == "DAILY":
        return (d - start).days % step == 0 and (not byday or any(WD.get(b[-2:]) == d.weekday() for b in byday))
    if freq == "WEEKLY":
        weeks = ((d - dt.timedelta(days=d.weekday())) - (start - dt.timedelta(days=start.weekday()))).days // 7
        days = {WD[b[-2:]] for b in byday if b[-2:] in WD} or {start.weekday()}
        return weeks % step == 0 and d.weekday() in days
    if freq not in ("MONTHLY", "YEARLY"):
        return False
    if freq == "MONTHLY" and ((d.year - start.year) * 12 + d.month - start.month) % step:
        return False
    if freq == "YEARLY" and ((d.year - start.year) % step or (not months and d.month != start.month)):
        return False
    last = _last_day(d)
    mdays = [int(x) for x in rule.get("BYMONTHDAY", "").split(",") if x.strip().lstrip("-").isdigit()]
    if mdays:
        return any(d.day == (m if m > 0 else last + 1 + m) for m in mdays)
    if byday:  # "2MO" = segunda segunda-feira, "-1FR" = ultima sexta, "MO" = toda segunda
        for b in byday:
            if WD.get(b[-2:]) != d.weekday():
                continue
            n = b[:-2]
            if not n.lstrip("+-").isdigit():
                return True
            n = int(n)
            if (n > 0 and (d.day - 1) // 7 + 1 == n) or (n < 0 and (last - d.day) // 7 + 1 == -n):
                return True
        return False
    return d.day == start.day


def _occurs(ev: dict, start: dt.datetime, d: dt.date) -> bool:
    """Um evento que se repete (RRULE) acontece no dia d?"""
    rule = {k.upper(): v for k, v in (p.split("=", 1) for p in (ev.get("RRULE") or ("", ""))[1].split(";") if "=" in p)}
    if not rule or d < start.date() or d in _ics_exdates(ev):
        return False
    until = _ics_time(("", rule["UNTIL"])) if rule.get("UNTIL") else None
    if until and d > until.date():
        return False
    if rule.get("COUNT", "").isdigit():  # conta as ocorrencias desde o inicio (ate 10 anos)
        left, cur = int(rule["COUNT"]), start.date()
        while cur <= d and left > 0 and (cur - start.date()).days < 3660:
            if _rule_hits(rule, start.date(), cur):
                if cur == d:
                    return True
                left -= 1
            cur += dt.timedelta(days=1)
        return False
    return _rule_hits(rule, start.date(), d)


def _ics_unescape(s: str) -> str:
    return s.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").strip()


def agenda(settings: dict, first: dt.date, days: int = 1) -> tuple[list[dict], list[str]]:
    """Compromissos dos links ICS de first ate first+days-1, inclusive os que se repetem (aniversario, aula toda
    terca). Devolve (eventos ordenados [{dia, inicio, fim, titulo, dia_todo, local}], erros)."""
    urls = [u for u in (settings.get("ics_urls") or []) if u.strip()]
    wanted = [first + dt.timedelta(days=i) for i in range(max(1, days))]
    found, errors = [], []
    for url in urls:
        try:
            events = list(_ics_events(_ics_text(url)))
            moved: dict[str, set] = {}  # ocorrencias de uma serie que foram remarcadas (RECURRENCE-ID)
            for ev in events:
                rid = _ics_time(ev.get("RECURRENCE-ID"))
                if rid:
                    moved.setdefault((ev.get("UID") or ("", ""))[1], set()).add(rid.date())
            for ev in events:
                if (ev.get("STATUS") or ("", ""))[1].upper() == "CANCELLED":
                    continue
                start = _ics_time(ev.get("DTSTART"))
                if not start:
                    continue
                end = _ics_time(ev.get("DTEND")) or start
                all_day = len((ev.get("DTSTART") or ("", ""))[1]) == 8
                uid = (ev.get("UID") or ("", ""))[1]
                recurring = bool(ev.get("RRULE")) and not ev.get("RECURRENCE-ID")
                for d in wanted:
                    if recurring:
                        hit = d not in moved.get(uid, ()) and _occurs(ev, start, d)
                    else:  # evento unico; o de varios dias aparece em todos eles
                        last = (end - dt.timedelta(days=1)).date() if all_day and end > start else end.date()
                        hit = start.date() <= d <= max(start.date(), last)
                    if not hit:
                        continue
                    s = dt.datetime.combine(d, start.time())
                    found.append({"dia": d, "inicio": s, "fim": s + max(end - start, dt.timedelta(0)),
                                  "dia_todo": all_day,
                                  "titulo": _ics_unescape((ev.get("SUMMARY") or ("", ""))[1]) or "Compromisso",
                                  "local": _ics_unescape((ev.get("LOCATION") or ("", ""))[1])})
        except Exception as e:
            log.warning("agenda: %s", e)
            errors.append(f"Não consegui ler uma agenda ({type(e).__name__})")
    found.sort(key=lambda x: (x["dia"], not x["dia_todo"], x["inicio"]))
    return found, errors


def collect_calendar(since: float, settings: dict) -> list[dict]:
    if not [u for u in (settings.get("ics_urls") or []) if u.strip()]:
        return []
    found, errors = agenda(settings, dt.date.today(), 1)
    out = []
    for ev in found[:10]:
        when = "o dia todo" if ev["dia_todo"] else ev["inicio"].strftime("%H:%M")
        out.append(_item("agenda", "info", f"{when} {ev['titulo']}".strip(), "", time.time()))
    return out + [_item("agenda", "aviso", e, "", time.time()) for e in errors]


def _dpapi(data: bytes, protect: bool) -> bytes:
    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    dst = BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(dst)):
        raise OSError("DPAPI falhou")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(dst.pbData)


def protect(secret: str) -> str:
    """Criptografa com a conta do Windows (so este usuario, neste PC, consegue abrir)."""
    return base64.b64encode(_dpapi(secret.encode("utf-8"), True)).decode()


def unprotect(blob: str) -> str:
    return _dpapi(base64.b64decode(blob), False).decode("utf-8")


def _decode(h: str) -> str:
    try:
        return str(email.header.make_header(email.header.decode_header(h or "")))
    except Exception:
        return h or ""


def _unread(acc: dict, since: float) -> tuple[int, dict, list]:
    import conexoes

    box = conexoes.connect(acc)
    try:
        box.select("INBOX", readonly=True)  # so leitura: nada e marcado como lido
        day = dt.datetime.fromtimestamp(since).strftime("%d-%b-%Y")
        _, data = box.search(None, f'(UNSEEN SINCE {day})')
        ids = (data[0] or b"").split()
        senders: dict = {}
        subjects = []
        for mid in ids[-30:]:
            _, msg = box.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            raw = msg[0][1].decode("utf-8", "ignore") if msg and msg[0] else ""
            mf = re.search(r"^From:\s*(.*)$", raw, re.M | re.I)
            ms = re.search(r"^Subject:\s*(.*)$", raw, re.M | re.I)
            frm = _decode(mf.group(1)) if mf else "?"
            subj = _decode(ms.group(1)) if ms else ""
            name = re.sub(r"\s*<.*?>", "", frm).strip('" ') or frm
            senders[name] = senders.get(name, 0) + 1
            subjects.append(f"{name}: {_short(subj, 60)}")
        return len(ids), senders, subjects
    finally:
        try:
            box.logout()
        except Exception:
            pass


def collect_email(since: float, settings: dict) -> list[dict]:
    """Todas as contas conectadas (Gmail, Outlook, Proton, Yahoo, iCloud, IMAP). So leitura."""
    import conexoes

    out = []
    for acc in conexoes.accounts(settings):
        label = f"{conexoes.PROVIDERS.get(acc.get('provider'), conexoes.PROVIDERS['imap'])['name']} ({acc.get('user', '')})"
        if not (acc.get("secret") or (acc.get("oauth") or {}).get("refresh")):
            continue
        try:
            n, senders, subjects = _unread(acc, since)
            acc["last_ok"], acc["last_error"] = time.time(), ""
            if n:
                top = ", ".join(f"{s} ({c})" if c > 1 else s for s, c in sorted(senders.items(), key=lambda x: -x[1])[:4])
                out.append(_item("email", "esperando", f"{n} e-mail{'s' if n > 1 else ''} não lido{'s' if n > 1 else ''} no {label}",
                                 f"De: {top}. " + "; ".join(subjects[-3:]), time.time(), count=n))
        except Exception as e:
            log.warning("email %s: %s", acc.get("provider"), e)
            acc["last_error"] = f"{type(e).__name__}: {e}"[:200]
            out.append(_item("email", "aviso", f"Não consegui ler o {label}", f"{type(e).__name__}: {e}"[:200], time.time()))
    return out


def collect_cloud(since: float, settings: dict) -> list[dict]:
    """Arquivos alterados nas pastas sincronizadas (OneDrive, Google Drive, Dropbox, iCloud)."""
    import conexoes

    out = []
    for name, root in conexoes.cloud_folders():
        files = conexoes.changed_files(root, since)
        if files:
            files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0)
            out.append(_item("nuvem", "info", f"{len(files)} arquivo{'s' if len(files) > 1 else ''} alterado{'s' if len(files) > 1 else ''} no {name}",
                             ", ".join(p.name for p in files[-4:]), time.time()))
    return out


def collect_github(since: float, settings: dict) -> list[dict]:
    """Notificacoes nao lidas do GitHub (pelo GitHub CLI que voce ja usa; so leitura)."""
    gh = shutil.which("gh")
    if not gh:
        return []
    r = subprocess.run([gh, "api", "notifications", "--jq",
                        '[.[] | {r: .repository.full_name, t: .subject.title, k: .subject.type, why: .reason}]'],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25,
                       creationflags=0x08000000)
    if r.returncode != 0:
        return []
    items = json.loads(r.stdout or "[]")
    if not items:
        return []
    kinds = {"PullRequest": "PR", "Issue": "issue", "Release": "versão", "CheckSuite": "CI"}
    detail = "; ".join(f"{kinds.get(i['k'], i['k'])} em {i['r']}: {_short(i['t'], 50)}" for i in items[:3])
    failing = [i for i in items if i["k"] == "CheckSuite"]
    out = [_item("github", "esperando", f"{len(items)} notificaç{'ões' if len(items) > 1 else 'ão'} no GitHub", detail, time.time())]
    if failing:
        out.append(_item("github", "aviso", f"{len(failing)} aviso{'s' if len(failing) > 1 else ''} de CI no GitHub",
                         "; ".join(i["r"] for i in failing[:3]), time.time()))
    return out


# ---------------------------------------------------------------- registro de fontes
def collect_mente(since: float, settings: dict, events=None) -> list[dict]:
    if events is None:
        return []
    import mente

    return [_item("mente", i["kind"], i["title"], i["detail"], i["ts"]) for i in mente.briefing_items(events.db_path, since)]


SOURCES = {
    "jarvis": ("O próprio Donnie", "Conversas, atas e tarefas em aberto.", collect_jarvis),
    "claude_code": ("Claude Code", "O que as sessões fizeram e em quais projetos.", collect_claude_code),
    "codex": ("Codex", "Sessões do Codex CLI.", collect_codex),
    "openbot": ("OpenBot", "Tarefas e rotinas dos agentes: concluídas, falhas e em espera.", collect_openbot),
    "bagidea": ("BagIdea Office", "Trabalho feito pelo escritório de agentes.", collect_bagidea),
    "tarefas": ("Tarefas agendadas", "Rotinas do Windows e dos seus programas.", collect_tasks),
    "sistema": ("Sistema", "Reinícios, quedas, atualizações e programas que travaram.", collect_system),
    "downloads": ("Downloads", "Arquivos que terminaram de baixar.", collect_downloads),
    "notificacoes": ("Notificações", "Avisos de qualquer app no Windows, como o Vynco.", collect_notifications),
    "agenda": ("Agenda", "Seus compromissos de hoje (link ICS do Google ou Outlook).", collect_calendar),
    "email": ("E-mail", "Quantos e-mails chegaram e de quem, em todas as contas (só leitura).", collect_email),
    "nuvem": ("Nuvem", "Arquivos alterados no OneDrive, Google Drive, Dropbox e iCloud deste PC.", collect_cloud),
    "mente": ("O que o Donnie pensou", "Reflexões, pesquisas e propostas feitas enquanto você estava fora.", collect_mente),
    "github": ("GitHub", "Notificações não lidas: PRs, issues, versões e CI (pelo GitHub CLI).", collect_github),
}
SECTIONS = [  # (titulo da secao, ids das fontes)
    ("Agentes de IA", ("claude_code", "codex", "openbot", "bagidea")),
    ("Seu PC", ("tarefas", "sistema", "downloads", "nuvem")),
    ("Código", ("github",)),
    ("Avisos dos apps", ("notificacoes",)),
    ("Hoje", ("agenda", "email")),
    ("Donnie", ("jarvis", "mente")),
]


def collect(since: float, settings: dict, events=None) -> dict[str, list[dict]]:
    enabled = settings.get("briefing_sources") or {}
    results: dict[str, list[dict]] = {}
    for sid, (_, _, fn) in SOURCES.items():
        if enabled.get(sid, True) is False:
            continue
        t0 = time.monotonic()
        try:
            items = fn(since, settings, events) if sid == "jarvis" else fn(since, settings)
        except Exception as e:
            log.exception("fonte %s", sid)
            items = [_item(sid, "aviso", f"Não consegui ler {SOURCES[sid][0]}", str(e)[:160], time.time())]
        results[sid] = sorted(items, key=lambda i: (KIND_ORDER.get(i["kind"], 9), -i["ts"]))
        log.info("bom dia: %s -> %d itens em %.1fs", sid, len(items), time.monotonic() - t0)
    return results


# ---------------------------------------------------------------- metricas da noite (para o overlay)
WEATHER = {0: "céu limpo", 1: "quase limpo", 2: "parcialmente nublado", 3: "nublado", 45: "neblina", 48: "neblina",
           51: "garoa fraca", 53: "garoa", 55: "garoa forte", 61: "chuva fraca", 63: "chuva", 65: "chuva forte",
           71: "neve", 80: "pancadas de chuva", 81: "pancadas de chuva", 82: "temporal", 95: "trovoadas",
           96: "trovoadas com granizo", 99: "trovoadas com granizo"}


def power_timeline(since: float) -> dict:
    """Quando o PC dormiu, acordou, desligou e ligou desde 'since' (log do Windows, so leitura)."""
    since_s = dt.datetime.fromtimestamp(since).strftime("%Y-%m-%dT%H:%M:%S")
    script = (f"$s=[datetime]'{since_s}'; Get-WinEvent -FilterHashtable @{{LogName='System'; StartTime=$s; "
              "Id=42,1,107,12,13,6005,6006} -ErrorAction SilentlyContinue | Where-Object { "
              "$_.ProviderName -in 'Microsoft-Windows-Kernel-Power','Microsoft-Windows-Power-Troubleshooter',"
              "'Microsoft-Windows-Kernel-General','EventLog' } | Select-Object -First 80 | ForEach-Object { "
              "[pscustomobject]@{id=$_.Id; p=$_.ProviderName; t=$_.TimeCreated.ToString('o')} } | ConvertTo-Json -Compress")
    ev = []
    try:
        for e in _ps_json(script, timeout=30):
            pid, eid = e.get("p", ""), int(e["id"])
            kind = ("dormiu" if eid == 42 and "Kernel-Power" in pid else
                    "acordou" if (eid == 1 and "Troubleshooter" in pid) or (eid == 107 and "Kernel-Power" in pid) else
                    "desligou" if (eid == 13 and "Kernel-General" in pid) or eid == 6006 else
                    "ligou" if (eid == 12 and "Kernel-General" in pid) or eid == 6005 else "")
            if kind:
                ev.append((kind, _iso(e["t"])))
    except Exception:
        log.exception("linha do tempo de energia")
    ev.sort(key=lambda x: x[1])
    dedup: list[tuple[str, float]] = []
    for kind, ts in ev:  # o mesmo boot/desligamento aparece em mais de um log
        if dedup and dedup[-1][0] == kind and ts - dedup[-1][1] < 120:
            continue
        dedup.append((kind, ts))
    ev = dedup
    asleep, start = 0.0, None
    for kind, ts in ev:
        if kind in ("dormiu", "desligou"):
            start = ts
        elif kind in ("acordou", "ligou") and start:
            asleep += ts - start
            start = None
    return {"events": [{"kind": k, "ts": t} for k, t in ev[-8:]], "asleep_h": round(asleep / 3600, 1)}


def weather(settings: dict, day_index: int = 0) -> dict | None:
    """Tempo pela Open-Meteo (gratis, sem chave). day_index: 0 hoje, 1 amanha... ate 6."""
    geo = settings.get("weather_geo") or {}
    if not geo.get("lat"):
        return None
    i = max(0, min(6, int(day_index or 0)))
    url = ("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,weather_code"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code&timezone=auto"
           "&forecast_days=7").format(lat=geo["lat"], lon=geo["lon"])
    try:
        with urllib.request.urlopen(url, timeout=6) as r:
            d = json.load(r)
        cur, day = d.get("current", {}), d.get("daily", {})
        pick = lambda k: ((day.get(k) or []) + [0] * 7)[i]
        return {"city": geo.get("name", ""), "now": round(cur.get("temperature_2m", 0)),
                "sky": WEATHER.get(int(cur.get("weather_code", -1)), ""),
                "day_sky": WEATHER.get(int(pick("weather_code") or -1), ""), "date": ((day.get("time") or [""] * 7) + [""] * 7)[i],
                "max": round(pick("temperature_2m_max")), "min": round(pick("temperature_2m_min")),
                "rain": pick("precipitation_probability_max"),
                "dias": [{"data": ((day.get("time") or [""] * 7) + [""] * 7)[k], "max": round(((day.get("temperature_2m_max") or []) + [0] * 7)[k]),
                         "min": round(((day.get("temperature_2m_min") or []) + [0] * 7)[k]),
                         "rain": ((day.get("precipitation_probability_max") or []) + [0] * 7)[k]} for k in range(1, 5)]}
    except Exception as e:
        log.info("tempo indisponivel: %s", e)
        return None


def geocode(city: str) -> dict | None:
    """'Belo Horizonte, Minas Gerais' -> busca 'Belo Horizonte' e prefere o resultado do estado/pais citado."""
    import unicodedata

    parts = [p.strip() for p in re.split(r"[,\-–]| em | no | na ", city.strip()) if p.strip()]
    if not parts:
        return None
    def search(name: str) -> list:
        q = urllib.request.quote(name)
        with urllib.request.urlopen(f"https://geocoding-api.open-meteo.com/v1/search?name={q}&count=10&language=pt",
                                    timeout=8) as r:
            return json.load(r).get("results") or []

    def norm(s: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKD", (s or "").lower()) if not unicodedata.combining(c))

    def in_place(words: str, cand: dict) -> bool:
        place = norm(f"{cand.get('admin1', '')} {cand.get('country', '')} {cand.get('country_code', '')}")
        w = norm(words)
        return bool(w) and (w in place or any(x in place for x in w.split() if len(x) > 3))

    results = search(parts[0])
    words = parts[0].split()
    # pela voz vem sem virgula ("itabira minas gerais"): tenta menos palavras, mas so aceita se o resto
    # for o estado/pais de algum resultado (senao "joao molevarde" viraria uma cidade "Joao" qualquer)
    for n in range(len(words) - 1, 0, -1):
        if results:
            break
        rest = " ".join(words[n:])
        found = [c for c in search(" ".join(words[:n])) if in_place(rest, c)]
        if found:
            results = found
            parts = [" ".join(words[:n]), rest] + parts[1:]
    # nome mal ouvido ("Joao Molevarde"): a busca so acha pelo comeco do nome, entao encurta letra a letra
    # e fica com o resultado mais parecido com o que foi dito
    if not results:
        import difflib

        q = norm(parts[0])
        for cut in range(len(q) - 1, max(3, len(q) // 2) - 1, -1):
            found = search(q[:cut])
            if not found:
                continue
            score = lambda c: difflib.SequenceMatcher(None, norm(c["name"]), q).ratio()  # noqa: E731
            best = max(found, key=lambda c: (score(c), in_place(" ".join(parts[1:]), c)))
            if score(best) >= 0.72:
                results = [c for c in found if score(c) >= score(best) - 0.02]
            break
    if not results:
        return None

    hint = norm(" ".join(parts[1:]))
    res = next((c for c in results if c.get("country_code") == "BR"), results[0])  # sem estado dito: Brasil
    if hint:
        for cand in results:
            place = norm(f"{cand.get('admin1', '')} {cand.get('country', '')} {cand.get('country_code', '')}")
            if hint in place or any(w in place for w in hint.split() if len(w) > 3):
                res = cand
                break
    return {"name": f"{res['name']}, {res.get('admin1') or res.get('country', '')}".strip(", "),
            "lat": res["latitude"], "lon": res["longitude"]}


def metrics(since: float, results: dict[str, list[dict]], settings: dict) -> dict:
    """Numeros para o overlay: noite do PC, agentes, avisos, e-mail, agenda, disco e tempo."""
    def count(src, *kinds):
        return sum(1 for i in results.get(src, []) if not kinds or i["kind"] in kinds)

    agents = [i for s in ("claude_code", "codex", "openbot", "bagidea") for i in results.get(s, [])]
    notif_apps: dict[str, int] = {}
    for i in results.get("notificacoes", []):
        app = re.sub(r"^(\d+\s+)?(avisos? d[oae]\s+)?", "", i["title"]).split(":")[0].strip()[:28] or "App"
        notif_apps[app] = notif_apps.get(app, 0) + 1
    disks = []
    for letter in ("C", "E"):
        try:
            u = shutil.disk_usage(f"{letter}:\\")
            disks.append({"drive": letter, "free_gb": round(u.free / 1e9), "pct": round(100 * u.used / u.total)})
        except Exception:
            pass
    attention = [i for v in results.values() for i in v if i["kind"] in ("falhou", "esperando", "aviso")]
    attention.sort(key=lambda i: (KIND_ORDER.get(i["kind"], 9), -i["ts"]))
    email = results.get("email", [])
    return {
        "hours": round((time.time() - since) / 3600, 1),
        "power": power_timeline(since),
        "agents": {"done": sum(1 for i in agents if i["kind"] == "feito"),
                   "failed": sum(1 for i in agents if i["kind"] == "falhou"),
                   "waiting": sum(1 for i in agents if i["kind"] == "esperando")},
        "downloads": count("downloads"),
        "notifications": sorted(notif_apps.items(), key=lambda x: -x[1])[:4],
        "email": [{"title": i["title"], "detail": i["detail"]} for i in email[:3]],
        "agenda": [{"title": i["title"], "detail": i["detail"]} for i in results.get("agenda", [])[:4]],
        "system": {"warnings": count("sistema", "aviso", "falhou"), "items": count("sistema")},
        "disks": disks,
        "weather": weather(settings),
        "attention": [{"title": i["title"], "detail": i["detail"], "kind": i["kind"]} for i in attention[:6]],
    }


def build(since: float, settings: dict, model: str, events=None) -> dict:
    """Junta tudo e escreve o resumo. Devolve {spoken, sections, counts, since, until, metrics}."""
    results = collect(since, settings, events)
    sections = []
    for title, ids in SECTIONS:
        items = [i for sid in ids for i in results.get(sid, [])]
        if items:
            sections.append({"title": title, "items": items[:12]})
    allitems = [i for s in sections for i in s["items"]]
    counts = {k: sum(1 for i in allitems if i["kind"] == k) for k in KIND_ORDER}
    hours = max(1, round((time.time() - since) / 3600))
    label = {"falhou": "FALHOU", "esperando": "ESPERANDO O USUARIO", "aviso": "ATENCAO", "feito": "CONCLUIDO", "info": "INFO"}
    facts = "\n\n".join(f"{s['title']}:\n" + "\n".join(f"- {label.get(i['kind'], i['kind'])}: {i['title']}" for i in s["items"][:8])
                        for s in sections)
    has_agenda = any(s["title"] == "Hoje" for s in sections)
    hour = time.localtime().tm_hour
    greet = "Bom dia" if 5 <= hour < 12 else "Boa tarde" if hour < 18 else "Boa noite"
    spoken = ""
    if facts:
        prompt = f"""Voce e o Donnie. Escreva um resumo FALADO, em portugues do Brasil, do que aconteceu nas ultimas {hours} horas
no computador do usuario, usando SOMENTE os fatos da lista abaixo.

Regras:
- Comece com "{greet}!".
- Primeiro o que precisa de atencao (FALHOU, ESPERANDO O USUARIO, ATENCAO), citando o nome do que falhou.
- Depois, em uma frase, o que foi concluido.
- {"Por ultimo, a agenda de hoje." if has_agenda else "NAO fale de agenda, compromissos nem do que vai acontecer hoje: nao ha agenda na lista."}
- Nao diga que algo foi resolvido, corrigido ou esta tudo bem se a lista nao disser isso.
- As palavras FALHOU, ESPERANDO O USUARIO, ATENCAO, CONCLUIDO e INFO sao so marcacoes: NUNCA as escreva.
  Agrupe parecidos ("tres tarefas agendadas falharam: X, Y e Z").
- Fale como uma pessoa falando com outra, em frases corridas.
- Nao invente nada. No maximo 4 frases curtas, sem listas, sem markdown.

Exemplo do tom (com outros fatos): "Bom dia! O agente de vendas do OpenBot falhou numa tarefa e o Claude Code
chegou ao limite de uso. Fora isso, o Codex terminou a revisão do projeto Loja e duas atualizações do Windows
foram instaladas. Você tem 5 e-mails não lidos, a maioria da Ana."

Fatos:
{facts}"""
        try:
            body = json.dumps({"model": model, "prompt": prompt, "stream": False, "think": False, "keep_alive": "2h",
                               "options": {"temperature": 0.15, "num_predict": 220, "num_ctx": 12288, "num_batch": 128}}).encode()
            req = urllib.request.Request(f"{OLLAMA}/api/generate", data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as r:
                spoken = re.sub(r"<think>.*?</think>", "", json.load(r)["response"], flags=re.S).strip()
                spoken = re.sub(r"[*_#`>]", "", spoken)
        except Exception:
            log.exception("resumo falado")
    if not spoken:
        spoken = ("Tudo tranquilo por aqui: não encontrei nada novo desde o último resumo." if not facts else
                  f"Encontrei {len(allitems)} coisas desde o último resumo. Os detalhes estão no feed.")
    try:
        m = metrics(since, results, settings)
    except Exception:
        log.exception("metricas do bom dia")
        m = {}
    return {"spoken": spoken, "sections": sections, "counts": counts, "since": since, "until": time.time(),
            "metrics": m}


def to_text(b: dict) -> str:
    """Versao em texto (vai no detalhe do evento do feed)."""
    lines = [b["spoken"], ""]
    icon = {"falhou": "Falhou", "esperando": "Esperando você", "aviso": "Atenção", "feito": "Feito", "info": ""}
    for s in b["sections"]:
        lines.append(s["title"])
        for i in s["items"]:
            tag = icon.get(i["kind"], "")
            lines.append(f"  {tag + ': ' if tag else ''}{i['title']}" + (f" ({i['detail']})" if i["detail"] else ""))
        lines.append("")
    return "\n".join(lines).strip()


def user_idle_seconds() -> float:
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li))
    return (ctypes.windll.kernel32.GetTickCount() - li.dwTime) / 1000.0
