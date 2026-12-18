"""Bom dia, e-mail, contas e sincronizacao"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

import jarvis_voz as jv
import painel_busca
import painel_clip
import painel_pc as pc
import painel_prateleira
import painel_tarefas

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


class BriefingApi:
    """Bom dia, e-mail, contas e sincronizacao"""

    def briefing_now(self) -> None:
        self._app.assistant.briefing("pedido")

    def briefing_sources(self) -> list[dict]:
        import bomdia

        on = self._app.assistant.settings.get("briefing_sources") or {}
        return [{"id": k, "nome": v[0], "desc": v[1], "enabled": on.get(k, True) is not False}
                for k, v in bomdia.SOURCES.items()]

    def set_ics(self, urls: str) -> int:
        lst = [u.strip() for u in re.split(r"[\s,;]+", urls or "") if u.strip().startswith(("http", "webcal"))]
        self._app.assistant.update_setting("ics_urls", lst)
        return len(lst)

    def set_imap(self, host: str, user: str, password: str = "", port: int = 993) -> dict:
        """A senha (de app) fica criptografada com a conta do Windows; nunca vai para o log."""
        import bomdia

        cfg = dict(self._app.assistant.settings.get("imap") or {})
        cfg.update({"host": (host or "").strip(), "user": (user or "").strip(), "port": int(port or 993)})
        if password:
            cfg["secret"] = bomdia.protect(password)
        if not cfg["host"]:
            cfg = {}
        self._app.assistant.update_setting("imap", cfg)
        return self.test_imap() if cfg else {"ok": True, "msg": "E-mail desligado."}

    def test_imap(self) -> dict:
        import imaplib

        import bomdia

        cfg = self._app.assistant.settings.get("imap") or {}
        if not cfg.get("secret"):
            return {"ok": False, "msg": "Falta a senha de app."}
        try:
            box = imaplib.IMAP4_SSL(cfg["host"], int(cfg.get("port") or 993), timeout=20)
            box.login(cfg["user"], bomdia.unprotect(cfg["secret"]))
            box.logout()
            return {"ok": True, "msg": "Conectado. Só leitura: nada é marcado como lido."}
        except Exception as e:
            return {"ok": False, "msg": f"Não conectou: {type(e).__name__}. Confira o servidor e a senha de app."}

    def email_info(self) -> dict:
        cfg = self._app.assistant.settings.get("imap") or {}
        return {"host": cfg.get("host", ""), "user": cfg.get("user", ""), "has_secret": bool(cfg.get("secret")),
                "ics": "\n".join(self._app.assistant.settings.get("ics_urls") or [])}

    def latest_briefing(self) -> dict:
        items = self._app.assistant.events.list(limit=1, kind="briefing")
        return items[0] if items else {}

    def _save_accounts(self, accs: list[dict]) -> None:
        self._app.assistant.update_setting("email_accounts", [a for a in accs if not a.get("legacy")])

    def providers(self) -> list[dict]:
        import conexoes

        return [{"id": k, **{x: v[x] for x in ("name", "color", "help", "link", "auth", "host", "port")}}
                for k, v in conexoes.PROVIDERS.items()]

    def email_accounts(self) -> list[dict]:
        import conexoes

        return [conexoes.public(a) for a in conexoes.accounts(self._app.assistant.settings)]

    def add_email(self, provider: str, user: str, password: str = "", host: str = "", port: int = 0,
                  client_id: str = "") -> dict:
        import conexoes

        if not (user or "").strip():
            return {"ok": False, "msg": "Falta o e-mail."}
        acc = conexoes.make_account(provider, user, password, host, port, "", client_id)
        accs = list(self._app.assistant.settings.get("email_accounts") or [])
        accs.append(acc)
        if acc["auth"] == "oauth":
            if not client_id:
                return {"ok": False, "msg": "Falta o ID do aplicativo (cliente) da Azure."}
            self._save_accounts(accs)
            return {"ok": True, "id": acc["id"], "oauth": True, "msg": "Conta criada. Agora faça o login da Microsoft."}
        if not password:
            return {"ok": False, "msg": "Falta a senha de app."}
        res = conexoes.test(acc)
        if res["ok"]:
            self._save_accounts(accs)
        return {**res, "id": acc["id"]}

    def remove_email(self, aid: str) -> None:
        s = self._app.assistant.settings
        if aid == "legacy":
            self._app.assistant.update_setting("imap", {})
            return
        self._save_accounts([a for a in (s.get("email_accounts") or []) if a["id"] != aid])

    def test_email(self, aid: str) -> dict:
        import conexoes

        accs = conexoes.accounts(self._app.assistant.settings)
        acc = next((a for a in accs if a["id"] == aid), None)
        if not acc:
            return {"ok": False, "msg": "Conta não encontrada."}
        res = conexoes.test(acc)
        self._save_accounts(accs)
        return res

    def ms_login_start(self, aid: str) -> dict:
        """Login da Microsoft por codigo: voce entra em microsoft.com/devicelogin e digita o codigo."""
        import conexoes

        accs = list(self._app.assistant.settings.get("email_accounts") or [])
        acc = next((a for a in accs if a["id"] == aid), None)
        if not acc or not (acc.get("oauth") or {}).get("client_id"):
            return {"ok": False, "msg": "Conta sem ID do aplicativo."}
        cid = acc["oauth"]["client_id"]
        r = conexoes.ms_device_start(cid)
        if "device_code" not in r:
            return {"ok": False, "msg": r.get("error_description") or r.get("error") or "A Microsoft recusou o pedido."}
        flows = self.__dict__.setdefault("_ms_flows", {})
        flows[aid] = {"state": "esperando", "msg": ""}

        def poll() -> None:
            end = time.time() + int(r.get("expires_in", 900))
            while time.time() < end:
                time.sleep(int(r.get("interval", 5)))
                tok = conexoes.ms_device_poll(cid, r["device_code"])
                if "access_token" in tok:
                    cur = list(self._app.assistant.settings.get("email_accounts") or [])
                    a = next((x for x in cur if x["id"] == aid), None)
                    if a:
                        conexoes.store_ms_tokens(a, tok)
                        res = conexoes.test(a)
                        self._save_accounts(cur)
                        flows[aid] = {"state": "ok" if res["ok"] else "erro", "msg": res["msg"]}
                    return
                if tok.get("error") not in ("authorization_pending", "slow_down"):
                    flows[aid] = {"state": "erro", "msg": tok.get("error_description", tok.get("error", ""))[:200]}
                    return
            flows[aid] = {"state": "erro", "msg": "O código expirou. Tente de novo."}

        threading.Thread(target=poll, name="login-microsoft", daemon=True).start()
        return {"ok": True, "code": r["user_code"], "url": r.get("verification_uri", "https://microsoft.com/devicelogin")}

    def ms_login_status(self, aid: str) -> dict:
        return self.__dict__.get("_ms_flows", {}).get(aid, {"state": "nenhum", "msg": ""})

    def sync_info(self) -> dict:
        import shutil as _sh

        import conexoes

        s = self._app.assistant.settings
        gh_ok = False
        if _sh.which("gh"):
            try:
                import subprocess as _sp

                gh_ok = _sp.run([_sh.which("gh"), "auth", "status"], capture_output=True, timeout=10,
                                creationflags=0x08000000).returncode == 0
            except Exception:
                pass
        return {"clouds": [{"name": n, "path": str(p)} for n, p in conexoes.cloud_folders()],
                "github": gh_ok, "ics": "\n".join(s.get("ics_urls") or []),
                "weather_city": s.get("weather_city", ""), "weather_name": (s.get("weather_geo") or {}).get("name", "")}

    def overlay_data(self) -> dict:
        return getattr(self._app, "overlay_payload", None) or {}

    def close_overlay(self) -> None:
        threading.Thread(target=self._app.close_overlay, daemon=True).start()

    def show_last_briefing(self) -> bool:
        """Abre o overlay com o ultimo resumo (sem montar de novo)."""
        b = getattr(self._app.assistant, "last_brief", None)
        if not b:
            ev = self._app.assistant.events.list(limit=1, kind="briefing")
            if not ev:
                return False
            m = ev[0].get("meta") or {}
            b = {"spoken": m.get("spoken", ""), "sections": m.get("sections", []), "metrics": m.get("metrics", {})}
        threading.Thread(target=self._app._brief_overlay, args=({**b, "at_screen": True},), daemon=True).start()
        return True

    def briefing_app(self) -> None:
        self._app.assistant.briefing("app")
