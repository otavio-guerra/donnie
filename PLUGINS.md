# Estender o Donnie

Três pontos de extensão, cada um num arquivo só. Nenhum precisa mexer no resto do app.

## 1. Uma ação nova (`acoes_base.py` + `ferramentas/`)

O modelo escolhe a ferramenta sozinho (tool calling do Ollama).

1. Descreva a ferramenta em `TOOLS` (`acoes_base.py`):

```python
{"type": "function", "function": {
    "name": "tocar_musica", "description": "Toca uma música ou playlist no Spotify.",
    "parameters": {"type": "object", "properties": {"busca": {"type": "string"}}, "required": ["busca"]}}}
```

2. Diga a categoria de permissão em `CATEGORY` (e, se for nova, em `CATEGORY_LABEL` e `DEFAULT_PERM`):

```python
CATEGORY["tocar_musica"] = "abrir"
```

3. Implemente `_do_<nome>` no arquivo do grupo em `ferramentas/` (por exemplo `ferramentas/sistema.py`, que já
   cuida de mídia; um grupo novo vira um arquivo novo com uma classe `XMixin`, incluída na lista de bases de
   `Actions` em `acoes.py`). Os argumentos chegam como parâmetros e o texto devolvido é o que ele fala:

```python
def _do_tocar_musica(self, busca: str) -> str:
    webbrowser.open("https://open.spotify.com/search/" + urllib.parse.quote(busca))
    self.a.events.add("acao", f"Toquei {busca}")
    return f"Tocando {busca}."
```

Dica: descrições curtas e objetivas ajudam modelos pequenos a acertar.

## 2. Uma fonte do "Bom dia" (`bomdia.py`)

Uma fonte é uma função `(since: float, settings: dict) -> list[dict]` que devolve itens criados com `_item`:

```python
def collect_github(since, settings):
    out = []
    # ... leia algo local ou uma API ...
    out.append(_item("agentes", "feito", "3 PRs revisados no repo loja", "", time.time()))
    return out
```

`kind` pode ser `falhou`, `esperando`, `aviso`, `feito` ou `info` (nessa ordem de prioridade no resumo).

Registre em `SOURCES` (id, nome, descrição, função) e coloque o id numa seção de `SECTIONS`. Ela aparece sozinha em Ajustes, em "Fontes", com interruptor.

Regras: só leitura; se for ler o banco de outro app, copie antes com `_copy_db`; não guarde dados pessoais.

## 3. Um modo novo (`modos.py` e `painel.html`)

1. Em `modos.py`, adicione o modo em `MODES` (nome e descrição) e as opções padrão em `DEFAULT_OPTS`. As opções que o motor já entende:

| Opção | Efeito |
|---|---|
| `sounds` | toca sons |
| `learning` | aprende o jeito de falar |
| `followup` | segundos ouvindo depois de responder |
| `length` | `curta`, `media` ou `longa` |
| `respond` | responde ao nome durante uma gravação |
| `capture_mic`, `capture_pc` | o que gravar (modos de gravação) |
| `wake` | no modo Jogo, continua ouvindo o nome |

2. Se o modo grava (como Reunião e Aula), inclua o id em `RECORDING_MODES` e escreva os prompts em `NOTE_PROMPT` e `FINAL_PROMPT`.
3. Em `painel.html`, dê cor e ícone em `MODE_LOOK`, liste as opções editáveis em `MODE_OPTS` e uma dica em `MODE_HINT`.

## Eventos (o Feed)

Qualquer parte do app pode registrar algo no Feed:

```python
self.events.add("acao", "Título curto", "detalhe", pending=False, source="meu-plugin", meta={"path": "..."})
```

Com `pending=True` o item vai para Pendências. Com `meta={"path": ...}` aparece o botão Abrir.
