"""Cerebro na nuvem (Groq, plano gratuito) com volta automatica ao modelo local.

- A chave fica protegida pelo Windows (DPAPI, so este usuario neste PC consegue abrir) em <dados>/groq.chave.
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
import time
import urllib.error
import urllib.request
from typing import Callable

import oj_compat

log = logging.getLogger("jarvis_voz.nuvem")
API = "https://api.groq.com/openai/v1"
# em ordem de preferencia; usa o primeiro que a conta tiver (a lista da Groq muda com o tempo)
PREFERRED = ["openai/gpt-oss-120b", "moonshotai/kimi-k2-instruct-0905", "moonshotai/kimi-k2-instruct",
             "llama-3.3-70b-versatile", "qwen/qwen3-32b", "openai/gpt-oss-20b", "llama-3.1-8b-instant"]
PRIVATE_TOOLS = {"ler_whatsapp", "ler_email", "ler_tela", "ler_copiado", "whatsapp", "arquivos"}

_state = {"until": 0.0, "why": "", "model": "", "models_t": 0.0}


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


def _key_file():
    return oj_compat.data_dir() / "groq.chave"


def save_key(key: str) -> bool:
    key = (key or "").strip()
    if not key:
        _key_file().unlink(missing_ok=True)
        return False
    _key_file().parent.mkdir(parents=True, exist_ok=True)
    _key_file().write_bytes(_dpapi(key.encode(), True))
    _state.update(until=0.0, why="", model="", models_t=0.0)
    return True


def _load_key() -> str:
    try:
        return _dpapi(_key_file().read_bytes(), False).decode()
    except Exception:
        return ""


def has_key() -> bool:
    return _key_file().exists()


# ------------------------------------------------ estado
def available() -> bool:
    return has_key() and time.time() >= _state["until"]


def status() -> dict:
    wait = max(0, int(_state["until"] - time.time()))
    return {"key": has_key(), "model": _state["model"], "paused_s": wait, "why": _state["why"] if wait else ""}


def _pause(seconds: float, why: str) -> None:
    _state["until"] = time.time() + seconds
    _state["why"] = why
    log.warning("nuvem pausada por %ds: %s", seconds, why)


def private(messages: list[dict]) -> bool:
    """A conversa tem conteudo pessoal (WhatsApp, e-mail, tela, arquivos)?"""
    return any(m.get("role") == "tool" and m.get("tool_name") in PRIVATE_TOOLS for m in messages)


# ------------------------------------------------ chamada
def _req(path: str, payload: dict | None, key: str, timeout: float):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(f"{API}{path}", data=data, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "donnie"})
    return urllib.request.urlopen(req, timeout=timeout)


def _model(key: str) -> str:
    if _state["model"] and time.time() - _state["models_t"] < 6 * 3600:
        return _state["model"]
    with _req("/models", None, key, 10) as r:
        ids = {m.get("id") for m in json.load(r).get("data", [])}
    _state["model"] = next((m for m in PREFERRED if m in ids), "")
    _state["models_t"] = time.time()
    if not _state["model"]:
        raise RuntimeError("nenhum modelo conhecido na conta Groq")
    log.info("nuvem: usando %s", _state["model"])
    return _state["model"]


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
         on_text: Callable[[str], None] | None = None, test: bool = False) -> dict:
    """Mesma resposta da Ollama ({"role", "content", "tool_calls"}). Levanta erro se nao der (quem chama usa o local)."""
    key = _load_key()
    if not key:
        raise RuntimeError("sem chave da Groq")
    try:
        model = _model(key)
    except urllib.error.HTTPError as e:
        _pause(3600 if e.code in (401, 403) else 120, "chave recusada" if e.code in (401, 403) else f"Groq respondeu {e.code}")
        raise
    except Exception as e:
        _pause(60, f"sem internet ou Groq lenta ({type(e).__name__})")
        raise
    payload = {"model": model, "messages": _to_openai(messages), "temperature": 0 if test else 0.5,
               "max_tokens": max(max_tokens, 400 if tools else 0, 1400 if think else 0),
               "stream": on_text is not None}
    if tools:
        payload["tools"] = tools
    if test:
        payload["seed"] = 7
    if "gpt-oss" in model:
        payload["reasoning_effort"] = "medium" if think else "low"
    t0 = time.monotonic()
    try:
        r = _req("/chat/completions", payload, key, 30)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            wait = float(e.headers.get("retry-after") or 60)
            _pause(min(max(wait, 30), 3600), "limite do plano gratuito")
        elif e.code in (401, 403):
            _pause(3600, "chave recusada")
        elif e.code >= 500:
            _pause(120, f"Groq fora do ar ({e.code})")
        raise
    except Exception as e:
        _pause(60, f"sem internet ou Groq lenta ({type(e).__name__})")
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
                    cur = calls.setdefault(c.get("index", 0), {"id": "", "function": {"name": "", "arguments": ""}})
                    cur["id"] = c.get("id") or cur["id"]
                    f = c.get("function") or {}
                    cur["function"]["name"] += f.get("name") or ""
                    cur["function"]["arguments"] += f.get("arguments") or ""
                if d.get("content"):
                    content.append(d["content"])
                    if not calls:
                        on_text(d["content"])
    tool_calls = []
    for _, c in sorted(calls.items()):
        f = c.get("function") or {}
        try:
            args = json.loads(f.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        tool_calls.append({"id": c.get("id"), "function": {"name": f.get("name", ""), "arguments": args}})
    log.info("nuvem: %s respondeu em %.1fs (%d ferramentas)", model, time.monotonic() - t0, len(tool_calls))
    return {"role": "assistant", "content": "".join(content), "thinking": "", "tool_calls": tool_calls}
