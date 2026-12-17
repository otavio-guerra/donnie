"""Erros explicados: troca a excecao tecnica por "o que aconteceu + o que fazer", em uma frase falavel."""
from __future__ import annotations

import socket
import urllib.error


def _root(e: BaseException) -> BaseException:
    r = getattr(e, "reason", None)  # URLError embrulha o erro de verdade
    return r if isinstance(r, BaseException) else e


def motivo(e: BaseException) -> str:
    """Causa em portugues simples, para ferramentas (a IA usa isso para explicar)."""
    r = _root(e)
    if isinstance(r, ConnectionRefusedError):
        return "o servico que eu uso para isso esta desligado"
    if isinstance(r, (TimeoutError, socket.timeout)):
        return "demorou demais para responder (internet lenta ou site fora do ar)"
    if isinstance(r, socket.gaierror) or isinstance(e, urllib.error.URLError) and not isinstance(e, urllib.error.HTTPError):
        return "estou sem internet ou o site nao foi encontrado"
    if isinstance(e, urllib.error.HTTPError):
        return {401: "o acesso foi recusado (login ou chave)", 403: "o site bloqueou o acesso",
                404: "o endereco nao existe mais", 429: "o servico pediu para esperar (limite de uso)"}.get(
            e.code, f"o site respondeu com erro {e.code}")
    if isinstance(e, FileNotFoundError):
        return f"nao achei o arquivo ou programa ({getattr(e, 'filename', '') or 'caminho'})"
    if isinstance(e, PermissionError):
        return "o Windows nao deixou (sem permissao ou arquivo em uso)"
    if isinstance(e, OSError) and getattr(e, "winerror", None) == 1223:
        return "a acao foi cancelada no Windows"
    return f"deu um erro inesperado ({type(e).__name__})"


def cerebro(e: BaseException, groq: dict | None = None, model: str = "") -> str:
    """Frase falada quando a IA inteira falhou (sem isso o Donnie so ficava vermelho e calado)."""
    r = _root(e)
    groq = groq or {}
    if isinstance(r, ConnectionRefusedError):
        if not groq.get("key"):
            return ("Não consigo pensar agora: o modelo do PC, o Ollama, está desligado e a Groq ainda não tem chave."
                    " Abra o Ollama ou cole a chave da Groq nos Ajustes.")
        if groq.get("why"):
            return (f"Não consigo pensar agora: o Ollama está desligado e a Groq está pausada ({groq['why']})."
                    " Abra o Ollama ou espere a Groq voltar.")
        return "Não consigo pensar agora: o Ollama, o modelo do PC, está desligado. Abra o Ollama ou ligue a Groq."
    if isinstance(r, (TimeoutError, socket.timeout)):
        return "O modelo demorou demais para responder. Tenta de novo; se continuar, usa a Groq nos Ajustes."
    if isinstance(e, urllib.error.HTTPError) and e.code == 404:
        return f"O modelo {model or 'escolhido'} não está instalado no Ollama. Troque o modelo nos Ajustes."
    return f"Meu cérebro deu um erro ({motivo(e)}). Deixei os detalhes no Feed."


if __name__ == "__main__":  # autoteste: python erros.py
    refused = urllib.error.URLError(ConnectionRefusedError(10061, "recusou"))
    assert "chave da Groq nos Ajustes" in cerebro(refused, {"key": False})
    assert "pausada (limite do plano gratuito)" in cerebro(refused, {"key": True, "why": "limite do plano gratuito"})
    assert "demorou" in cerebro(TimeoutError())
    assert "qwen" in cerebro(urllib.error.HTTPError("u", 404, "nf", {}, None), model="qwen3:4b")
    assert "sem internet" in motivo(urllib.error.URLError(socket.gaierror(11001, "x")))
    assert "nao achei" in motivo(FileNotFoundError(2, "x", "spotify.exe"))
    assert "inesperado (KeyError)" in motivo(KeyError("x"))
    print("ok: erros explicados")
