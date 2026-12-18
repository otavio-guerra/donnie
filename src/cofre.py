"""Cofre do Obsidian para a aba Memoria: le as notas (so leitura), monta o mapa de links e abre a nota."""
from __future__ import annotations

import os
import re
import string
import unicodedata
from pathlib import Path
from urllib.parse import quote

SKIP_DIRS = {"98 - Templates", "00 - Inbox IA", ".obsidian", ".trash", ".git"}
LINK = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
MAX_NODES = 160


def find_vault(configured: str = "") -> Path | None:
    """A pasta configurada ou a primeira com .obsidian na raiz dos discos, em Documentos ou na home."""
    if configured and Path(configured).is_dir():
        return Path(configured)
    roots = [Path(f"{d}:/") for d in string.ascii_uppercase if Path(f"{d}:/").exists()]
    roots += [Path.home() / "Documents", Path.home()]
    for root in roots:
        try:
            for child in root.iterdir():
                if child.is_dir() and (child / ".obsidian").is_dir():
                    return child
        except OSError:  # disco sem permissao: ignora
            continue
    return None


def _files(vault: Path):
    for dirpath, dirs, names in os.walk(vault):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for n in names:
            if n.endswith(".md"):
                yield Path(dirpath) / n


def _body(path: Path, limit: int = 20000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""
    if text.startswith("---"):  # tira o frontmatter
        end = text.find("\n---", 3)
        text = text[end + 4:] if end > 0 else text
    return text.strip()


def graph(configured: str = "") -> dict:
    vault = find_vault(configured)
    if not vault:
        return {"ok": False, "why": "Não achei seu cofre do Obsidian."}
    notes = []
    for f in _files(vault):
        rel = f.relative_to(vault)
        notes.append({"id": rel.as_posix(), "title": f.stem, "group": rel.parts[0] if len(rel.parts) > 1 else "Raiz", "text": _body(f)})
    by_title = {n["title"].lower(): i for i, n in enumerate(notes)}
    edges = set()
    for i, n in enumerate(notes):
        for t in LINK.findall(n["text"]):
            j = by_title.get(t.strip().lower())
            if j is not None and j != i:
                edges.add((min(i, j), max(i, j)))
    deg = [0] * len(notes)
    for a, b in edges:
        deg[a] += 1
        deg[b] += 1
    keep = sorted(range(len(notes)), key=lambda i: -deg[i])[:MAX_NODES]
    idx = {old: new for new, old in enumerate(sorted(keep))}
    out_nodes = [{"id": notes[o]["id"], "title": notes[o]["title"], "group": notes[o]["group"], "deg": deg[o]} for o in sorted(keep)]
    out_edges = [[idx[a], idx[b]] for a, b in edges if a in idx and b in idx]
    hub = next((i for i, n in enumerate(out_nodes) if n["title"].lower() in ("otavio", "otávio")), max(range(len(out_nodes)), key=lambda i: out_nodes[i]["deg"], default=0) if out_nodes else 0)
    return {"ok": True, "vault": vault.name, "total": len(notes), "nodes": out_nodes, "edges": out_edges, "hub": hub}


def _fold(s: str) -> str:
    """minusculas e sem acento: 'preferências' casa com 'preferencias'."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(s).lower()) if not unicodedata.combining(c))


def search(query: str, configured: str = "", limit: int = 8) -> list:
    """Busca no texto das notas (so leitura): devolve titulo, pasta e o trecho em volta do achado."""
    q = " ".join(_fold(query).split())
    vault = find_vault(configured)
    if len(q) < 3 or not vault:
        return []
    words = q.split()
    hits = []
    for f in _files(vault):
        body = _body(f)
        low, stem = _fold(body), _fold(f.stem)
        if not all(w in low or w in stem for w in words):
            continue
        i = low.find(words[0])
        a = max(0, i - 50) if i >= 0 else 0
        snip = " ".join(body[a:a + 160].split())
        score = (3 if words[0] in stem else 0) + low.count(words[0])
        rel = f.relative_to(vault)
        hits.append((score, {"id": rel.as_posix(), "title": f.stem, "group": rel.parts[0] if len(rel.parts) > 1 else "Raiz", "snip": snip}))
    hits.sort(key=lambda h: -h[0])
    return [h[1] for h in hits[:limit]]


def _resolve(vault: Path, rel: str) -> Path | None:
    p = (vault / rel).resolve()
    try:
        p.relative_to(vault.resolve())
    except ValueError:  # tentativa de sair do cofre
        return None
    return p if p.suffix == ".md" and p.is_file() else None


def note(rel: str, configured: str = "") -> dict:
    vault = find_vault(configured)
    p = vault and _resolve(vault, rel)
    if not p:
        return {"ok": False}
    text = _body(p, 6000)
    return {"ok": True, "title": p.stem, "text": text[:1400] + ("…" if len(text) > 1400 else "")}


def titles(vault: Path) -> list[str]:
    """Titulos das notas oficiais (sem Inbox nem templates), os mais longos primeiro: servem de alvo para [[links]]."""
    names = {f.stem for f in _files(vault) if len(f.stem) >= 4 and not re.match(r"\d{4}-\d{2}-\d{2}$", f.stem)}
    return sorted(names, key=len, reverse=True)


def link_notes(text: str, vault: Path, limit: int = 5) -> tuple[str, list[str]]:
    """Troca a primeira mencao de cada nota existente por [[Nota]] (ignora o que ja e link). Devolve (texto, ligadas)."""
    done: list[str] = []
    for name in titles(vault):
        if len(done) >= limit:
            break
        rx = re.compile(r"(?<![\[\w])" + re.escape(name) + r"(?![\w\]])", re.I)
        m = rx.search(text)
        if m and not any(name.lower() in d.lower() or d.lower() in name.lower() for d in done):
            text = text[:m.start()] + f"[[{name}]]" + text[m.end():] if m.group(0) == name else (
                text[:m.start()] + f"[[{name}|{m.group(0)}]]" + text[m.end():])
            done.append(name)
    return text, done


def inbox_voice_note(text: str, configured: str = "") -> list[str] | None:
    """Anota na Inbox IA do cofre (uma nota por dia), ligada as notas que o texto menciona. Nunca toca nas notas oficiais.
    Devolve as notas ligadas, ou None se nao ha cofre."""
    import time

    vault = find_vault(configured)
    if not vault:
        return None
    linked, done = link_notes(text, vault)
    pend = vault / "00 - Inbox IA" / "Pendentes"
    pend.mkdir(parents=True, exist_ok=True)
    day = time.strftime("%Y-%m-%d")
    f = pend / f"{day} Donnie - notas por voz.md"
    head = ""
    if not f.exists():
        head = (f"---\ntype: proposta\nstatus: pendente\ndata: {day}\norigem: Donnie, nota por voz\ntags: [inbox, proposta]\n---\n"
                f"# Notas por voz do Donnie ({day})\n\nO que o Otavio pediu para anotar. Mova o que valer para a nota certa.\n\n")
    with f.open("a", encoding="utf-8") as fh:
        fh.write(head + f"- {time.strftime('%H:%M')} {' '.join(linked.split())}\n")
    return done


def open_in_obsidian(rel: str, configured: str = "") -> bool:
    vault = find_vault(configured)
    p = vault and _resolve(vault, rel)
    if not p:
        return False
    try:
        os.startfile(f"obsidian://open?vault={quote(vault.name)}&file={quote(rel[:-3])}")  # type: ignore[attr-defined]
    except OSError:
        os.startfile(str(p))  # type: ignore[attr-defined]
    return True


if __name__ == "__main__":
    g = graph()
    assert g["ok"] and g["nodes"] and g["edges"], g.get("why")
    assert note("../../Windows/win.ini")["ok"] is False and note("..\\x.md")["ok"] is False
    n = g["nodes"][g["hub"]]
    assert note(n["id"])["ok"]
    r = search(n["title"])
    assert r and all(k in r[0] for k in ("id", "title", "snip")) and search("ab") == []
    assert search("preferencias") and len(search("PREFERÊNCIAS")) == len(search("preferencias"))
    print(f"ok: {len(g['nodes'])} notas, {len(g['edges'])} ligacoes, hub={n['title']}")
