"""Guarda a chave da Groq ou do Gemini sem passar por tela nenhuma (alternativa ao campo nos Ajustes).

Uso:  python salvar_chave.py groq     (ou: gemini)
A chave e digitada escondida, fica protegida pelo Windows (DPAPI) e e testada na hora. Nunca e mostrada nem salva
em texto.
"""
import getpass
import sys

import nuvem

p = (sys.argv[1] if len(sys.argv) > 1 else "groq").lower()
if p not in nuvem.PROVIDERS:
    sys.exit(f"Use: python salvar_chave.py {' | '.join(nuvem.PROVIDERS)}")
name = nuvem.PROVIDERS[p]["name"]
key = getpass.getpass(f"Cole a chave da {name} e aperte Enter (ela nao aparece enquanto voce cola): ")
if not key.strip():
    sys.exit("Nada colado; nada mudou.")
nuvem.save_key(key, p)
print(f"Guardada (criptografada) em {nuvem._key_file(p)}")
del key
try:
    nuvem.chat([{"role": "user", "content": "Responda so: ok"}], [], 5, only=p)
    print(f"Pronto: chave da {name} salva e testada ({nuvem.status(p)['model']}).")
    print("Reinicie o Donnie para ele comecar a usar (ou ele pega sozinho na proxima pergunta).")
except Exception as e:
    print(f"Chave salva, mas o teste falhou: {nuvem.status(p)['why'] or type(e).__name__}.")
