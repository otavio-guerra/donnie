"""Confere as notas com [[links]] e a consulta ao Segundo Cerebro num cofre falso (nao toca no seu).
Uso: python testes/memoria_links.py"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import cofre  # noqa: E402
from acoes import Actions  # noqa: E402

v = Path(tempfile.mkdtemp(prefix="donnie-cofre-"))
(v / ".obsidian").mkdir()
(v / "03 - Projetos").mkdir()
(v / "03 - Projetos" / "Vynco.md").write_text("# Vynco\nApp de Windows em beta, publica posts pela agenda.", encoding="utf-8")
(v / "03 - Projetos" / "Donnie.md").write_text("# Donnie\nAssistente de voz local.", encoding="utf-8")
(v / "2026-12-17.md").write_text("diario", encoding="utf-8")

txt, ligadas = cofre.link_notes("falar com a Ana sobre o vynco e o Donnie amanha; vynco de novo", v)
assert txt == "falar com a Ana sobre o [[Vynco|vynco]] e o [[Donnie]] amanha; vynco de novo", txt
assert sorted(ligadas) == ["Donnie", "Vynco"], ligadas
assert cofre.link_notes("ja tem [[Vynco]] aqui", v)[0] == "ja tem [[Vynco]] aqui", "nao liga de novo o que ja e link"

assert cofre.inbox_voice_note("revisar o Vynco hoje", str(v)) == ["Vynco"]
cofre.inbox_voice_note("outra nota", str(v))
f = next((v / "00 - Inbox IA" / "Pendentes").glob("* Donnie - notas por voz.md"))
corpo = f.read_text(encoding="utf-8")
assert corpo.startswith("---\ntype: proposta") and corpo.count("# Notas por voz") == 1 and "[[Vynco]]" in corpo and corpo.count("\n- ") == 2, corpo
assert not any((v / "03 - Projetos").glob("*voz*")), "nota oficial intocada"


class Fake:
    settings = {"vault": str(v)}
    mcp = None

    class events:
        @staticmethod
        def add(*a, **k):
            return 1


tmp = Path(tempfile.mkdtemp())
ac = Actions(Fake(), tmp / "x.db", tmp)
out = ac._do_consultar_notas("vynco beta")
assert "Vynco" in out and "beta" in out and "so leitura" in out, out
assert ac._do_consultar_notas("assunto que nao existe zzz").startswith("NAO ACHEI")
ac._do_anotar("ligar para o Donnie", "nota")
assert "Caixa de entrada" in " ".join(p.name for p in ac.notes_dir().iterdir()), "nota local continua salva"
print("ok: notas com links e consulta ao Segundo Cerebro")
