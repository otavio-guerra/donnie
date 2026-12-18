"""Falar pelo celular: liga/desliga o servidor, QR e troca do link (ver celular.py)."""

from __future__ import annotations

import celular


class CelularApi:
    """Parte da classe Api do painel."""

    def celular_info(self) -> dict:
        srv = self._app.celular
        url = srv.url()
        return {"on": srv.running, "url": url, "qr": celular.qr_data_url(url) if url else "",
                "ligado_nos_ajustes": bool(self._app.assistant.settings.get("celular_ligado", False))}

    def set_celular(self, on: bool) -> dict:
        a, srv = self._app.assistant, self._app.celular
        if on:
            if not a.settings.get("celular_token"):
                a.update_setting("celular_token", celular.new_token())
            a.update_setting("celular_ligado", True)
            if not srv.start():
                a.update_setting("celular_ligado", False)
                return {**self.celular_info(), "erro": "Não consegui ligar: o PC está sem Wi-Fi/rede local ou a porta está ocupada."}
        else:
            a.update_setting("celular_ligado", False)
            srv.stop()
        return self.celular_info()

    def celular_novo_link(self) -> dict:
        """Troca o token: o link e o QR antigos deixam de funcionar na hora."""
        self._app.assistant.update_setting("celular_token", celular.new_token())
        return self.celular_info()
