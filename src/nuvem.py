"""Cerebro na nuvem (Groq e Gemini, planos gratuitos) com volta automatica ao modelo local.

- Ordem: Groq -> Gemini -> modelo do PC. Cada um so entra se tiver chave e nao estiver pausado.
- A chave fica protegida pelo Windows (DPAPI, so este usuario neste PC consegue abrir) em <dados>/<nome>.chave.
  Nunca vai para log, ajustes.json nem para o painel (o painel so sabe se existe).
- Fala o formato da Ollama para fora: recebe as mesmas mensagens e devolve {"role", "content", "tool_calls"}.
- Limite do plano gratuito (429) ou falha: pausa a nuvem por um tempo e o Donnie usa o modelo local.
- Privacidade: com "cloud_private" desligado, conversa que tem conteudo de WhatsApp, e-mail ou tela fica no local.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Callable

import oj_compat

log = logging.getLogger("jarvis_voz.nuvem")
# provedores em ordem; "preferred" = modelos em ordem de preferencia (usa o primeiro que a conta tiver)
PROVIDERS = {
    "groq": {"name": "Groq", "api": "https://api.groq.com/openai/v1",
             "preferred": ["openai/gpt-oss-120b", "moonshotai/kimi-k2-instruct-0905", "moonshotai/kimi-k2-instruct",
                           "llama-3.3-70b-versatile", "qwen/qwen3-32b", "openai/gpt-oss-20b", "llama-3.1-8b-instant"],
             "any": ""},
    "gemini": {"name": "Gemini", "api": "https://generativelanguage.googleapis.com/v1beta/openai",
               "preferred": ["gemini-3-flash", "gemini-3-flash-preview", "gemini-2.5-flash", "gemini-flash-latest",
                             "gemini-2.0-flash"],
               "any": "flash"},  # lista nova sem nenhum conhecido: qualquer "flash" serve
}
PRIVATE_TOOLS = {"ler_whatsapp", "ler_email", "ler_tela", "ler_copiado", "whatsapp", "arquivos"}

_states = {p: {"until": 0.0, "why": "", "model": "", "models_t": 0.0} for p in PROVIDERS}
_state = _states["groq"]  # compatibilidade: o que existia antes era so a Groq


# ------------------------------------------------ chave protegida (DPAPI)
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt = ctypes.windll.crypt32
    src = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI falhou")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _key_file(p: str = "groq"):
    return oj_compat.data_dir() / f"{p}.chave"


def save_key(key: str, p: str = "groq") -> bool:
    key = (key or "").strip()
    if not key:
        _key_file(p).unlink(missing_ok=True)
        return False
    _key_file(p).parent.mkdir(parents=True, exist_ok=True)
    _key_file(p).write_bytes(_dpapi(key.encode(), True))
    _states[p].update(until=0.0, why="", model="", models_t=0.0)
    return True


def _load_key(p: str = "groq") -> str:
    try:
        return _dpapi(_key_file(p).read_bytes(), False).decode()
    except Exception:
        return ""


def has_key(p: str | None = None) -> bool:
    return any(_key_file(q).exists() for q in ([p] if p else PROVIDERS))


# ------------------------------------------------ estado
def _ok(p: str) -> bool:
    # na bateria de testes a pausa nao vale: ela espera o limite (sem isso o teste cairia no modelo do PC)
    return _key_file(p).exists() and (time.time() >= _states[p]["until"] or bool(os.environ.get("DONNIE_TESTE")))


def available() -> bool:
    """Algum provedor da nuvem pronto para usar agora."""
    return any(_ok(p) for p in PROVIDERS)


def status(p: str = "groq") -> dict:
    st = _states[p]
    wait = max(0, int(st["until"] - time.time()))
    return {"key": has_key(p), "model": st["model"], "paused_s": wait, "why": st["why"] if wait else ""}


def _pause(seconds: float, why: str, p: str = "groq") -> None:
    _states[p]["until"] = time.time() + seconds
    _states[p]["why"] = why
    log.warning("%s pausada por %ds: %s", PROVIDERS[p]["name"], seconds, why)


def private(messages: list[dict]) -> bool:
    """A conversa tem conteudo pessoal (WhatsApp, e-mail, tela, arquivos)?"""
    return any(m.get("role") == "tool" and m.get("tool_name") in PRIVATE_TOOLS for m in messages)


# ------------------------------------------------ chamada
def _req(path: str, payload: dict | None, key: str, timeout: float, p: str = "groq"):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(f"{PROVIDERS[p]['api']}{path}", data=data, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "donnie"})
    return urllib.request.urlopen(req, timeout=timeout)


def _model(key: str, p: str = "groq") -> str:
    st, cfg = _states[p], PROVIDERS[p]
    if st["model"] and time.time() - st["models_t"] < 6 * 3600:
        return st["model"]
    with _req("/models", None, key, 10, p) as r:
        ids = {str(m.get("id", "")).removeprefix("models/") for m in json.load(r).get("data", [])}
    st["model"] = next((m for m in cfg["preferred"] if m in ids), "") or next(
        (m for m in sorted(ids, reverse=True) if cfg["any"] and cfg["any"] in m
         and not any(x in m for x in ("lite", "image", "tts", "live", "audio", "thinking"))), "")
    st["models_t"] = time.time()
    if not st["model"]:
        raise RuntimeError(f"nenhum modelo conhecido na conta {cfg['name']}")
    log.info("nuvem: %s usando %s", cfg["name"], st["model"])
    return st["model"]


def _short(text: str, limit: int) -> str:
    """Primeira frase: as descricoes longas foram escritas para o modelo de 4B; o grande entende com menos."""
    text = " ".join(str(text or "").split())
    cut = text.find(". ")
    text = text[:cut + 1] if 0 < cut < limit else text
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def compact_tools(tools: list[dict]) -> list[dict]:
    """Mesmas ferramentas com descricoes curtas: ~2/3 menos tokens (o plano gratis da Groq e 8 mil por minuto)."""
    out = []
    for t in tools:
        f = dict(t.get("function") or {})
        f["description"] = _short(f.get("description", ""), 200)
        params = dict(f.get("parameters") or {})
        props = {}
        for k, v in (params.get("properties") or {}).items():
            v = dict(v)
            if "description" in v:
                v["description"] = _short(v["description"], 90)
            props[k] = v
        params["properties"] = props
        f["parameters"] = params
        out.append({**t, "function": f})
    return out


def _to_openai(messages: list[dict]) -> list[dict]:
    """Ollama -> OpenAI: chamadas ganham id e argumentos em texto; resultados apontam para a chamada."""
    out, pending = [], []
    for i, m in enumerate(messages):
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            calls = []
            for j, c in enumerate(m["tool_calls"]):
                f = c.get("function") or {}
                cid = c.get("id") or f"c{i}_{j}"
                args = f.get("arguments")
                calls.append({"id": cid, "type": "function", "function": {
                    "name": f.get("name", ""), "arguments": args if isinstance(args, str) else json.dumps(args or {})}})
                pending.append((cid, f.get("name", "")))
            out.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        elif role == "tool":
            name = m.get("tool_name", "")
            k = next((n for n, (_, pn) in enumerate(pending) if pn == name), 0 if pending else None)
            if k is None:  # resultado sem chamada (ex.: aprovacao depois): vira texto
                out.append({"role": "user", "content": f"[resultado de {name}] {m.get('content', '')}"})
                continue
            cid, _ = pending.pop(k)
            out.append({"role": "tool", "tool_call_id": cid, "content": str(m.get("content", ""))})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def chat(messages: list[dict], tools: list[dict], max_tokens: int, think: bool = False,
         on_text: Callable[[str], None] | None = None, test: bool = False, only: str | None = None) -> dict:
    """Mesma resposta da Ollama ({"role", "content", "tool_calls"}): tenta Groq, depois Gemini.
    Levanta o ultimo erro se nenhum der (quem chama usa o modelo do PC). only: testar um provedor so."""
    err: Exception = RuntimeError("sem chave da nuvem")
    for p in ([only] if only else PROVIDERS):
        if not only and not _ok(p):
            continue
        sent = []
        try:  # se ja comecou a falar e caiu no meio, nao tenta o proximo (repetiria a frase)
            return _chat(p, messages, tools, max_tokens, think,
                         (lambda t: (sent.append(t), on_text(t))) if on_text else None, test)
        except urllib.error.HTTPError as e:
            err = e
            if e.code == 400 and not sent:  # a Groq as vezes gera uma chamada de ferramenta torta: tenta de novo 1x
                try:
                    return _chat(p, messages, tools, max_tokens, think, on_text, test)
                except Exception as again:
                    e = err = again
            if test and getattr(e, "code", 0) == 429 and not sent:  # bateria de testes: espera o limite em vez de cair no local
                for _ in range(6):
                    time.sleep(min(float(e.headers.get("retry-after") or 20), 60) + 2)  # noqa
                    _states[p]["until"] = 0.0
                    try:
                        return _chat(p, messages, tools, max_tokens, think, on_text, test)
                    except urllib.error.HTTPError as again:
                        if again.code != 429:
                            raise
                        e = err = again
            if sent:
                raise
            log.warning("%s falhou (%s); tentando o proximo", PROVIDERS[p]["name"], e)
        except Exception as e:
            err = e
            if sent:
                raise
            log.warning("%s falhou (%s); tentando o proximo", PROVIDERS[p]["name"], e)
    raise err


def _chat(p: str, messages: list[dict], tools: list[dict], max_tokens: int, think: bool,
          on_text: Callable[[str], None] | None, test: bool) -> dict:
    name = PROVIDERS[p]["name"]
    key = _load_key(p)
    if not key:
        raise RuntimeError(f"sem chave da {name}")
    try:
        model = _model(key, p)
    except urllib.error.HTTPError as e:
        _pause(3600 if e.code in (401, 403) else 120,
               "chave recusada" if e.code in (401, 403) else f"{name} respondeu {e.code}", p)
        raise
    except Exception as e:
        _pause(60, f"sem internet ou {name} lenta ({type(e).__name__})", p)
        raise
    payload = {"model": model, "messages": _to_openai(messages), "temperature": 0 if test else 0.5,
               "max_tokens": max(max_tokens, 400 if tools else 0, 1400 if think else 0),
               "stream": on_text is not None}
    if tools:
        payload["tools"] = compact_tools(tools)
    if test and p == "groq":
        payload["seed"] = 7
    if "gpt-oss" in model:  # o raciocinio conta no limite: sem folga, a resposta curta sai vazia
        payload["reasoning_effort"] = "medium" if think else "low"
        payload["max_tokens"] += 2048 if think else 1024
    t0 = time.monotonic()
    try:
        r = _req("/chat/completions", payload, key, 30, p)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            wait = float(e.headers.get("retry-after") or 60)
            _pause(min(max(wait, 30), 3600), "limite do plano gratuito", p)
        elif e.code in (401, 403):
            _pause(3600, "chave recusada", p)
        elif e.code >= 500:
            _pause(120, f"{name} fora do ar ({e.code})", p)
        elif e.code == 400:  # pedido mal formado: o motivo vem no corpo (sem a chave, so a mensagem de erro)
            try:
                log.warning("%s recusou o pedido: %s", name, e.read()[:400].decode("utf-8", "replace"))
            except Exception:
                pass
        raise
    except Exception as e:
        _pause(60, f"sem internet ou {name} lenta ({type(e).__name__})", p)
        raise
    content, calls = [], {}
    with r:
        if on_text is None:
            msg = json.load(r)["choices"][0]["message"]
            content = [msg.get("content") or ""]
            for n, c in enumerate(msg.get("tool_calls") or []):
                calls[n] = c
        else:
            for line in r:
                line = line.decode("utf-8", "replace").strip()
                if not line.startswith("data:") or line == "data: [DONE]":
                    continue
                d = (json.loads(line[5:]).get("choices") or [{}])[0].get("delta") or {}
                for c in d.get("tool_calls") or []:
                    cur = calls.setdefault(c.get("index", len(calls)) if c.get("index") is not None or not c.get("id") else c["id"], {"id": "", "function": {"name": "", "arguments": ""}})
                    cur["id"] = c.get("id") or cur["id"]
                    f = c.get("function") or {}
                    cur["function"]["name"] += f.get("name") or ""
                    cur["function"]["arguments"] += f.get("arguments") or ""
                if d.get("content"):
                    content.append(d["content"])
                    if not calls:
                        on_text(d["content"])
    tool_calls = []
    for c in calls.values():
        f = c.get("function") or {}
        try:
            args = json.loads(f.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        tool_calls.append({"id": c.get("id"), "function": {"name": f.get("name", ""), "arguments": args}})
    log.info("nuvem: %s respondeu em %.1fs (%d ferramentas)", model, time.monotonic() - t0, len(tool_calls))
    return {"role": "assistant", "content": "".join(content), "thinking": "", "tool_calls": tool_calls, "cloud": True}
