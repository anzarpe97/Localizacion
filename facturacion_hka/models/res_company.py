import json
import logging
import threading
import time

import requests

from odoo import _, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

_HKA_SESSION = requests.Session()
_HKA_TOKEN_CACHE = {}
_HKA_TOKEN_LOCK = threading.Lock()
_HKA_TOKEN_TTL_SECONDS = 1200


class ResCompany(models.Model):
    _inherit = "res.company"

    hka_api_url = fields.Char(
        string="HKA API URL",
        default="https://factura.thefactoryhka.com.ve",
        help="URL base de la API HKA (sin slash final).",
    )
    hka_api_user = fields.Char(string="HKA Usuario")
    hka_api_password = fields.Char(string="HKA Clave")
    hka_serie = fields.Char(string="Serie HKA", default="A")
    hka_timeout = fields.Integer(string="Timeout HKA (s)", default=30)

    def hka_get_token(self, force_refresh=False):
        self.ensure_one()
        if not self.hka_api_url or not self.hka_api_user or not self.hka_api_password:
            raise UserError(_("Configura URL, usuario y clave de HKA en Ajustes."))

        cache_key = (self.id, self.hka_api_url.rstrip("/"), self.hka_api_user)
        now = time.monotonic()
        if not force_refresh:
            with _HKA_TOKEN_LOCK:
                cached = _HKA_TOKEN_CACHE.get(cache_key)
                if cached and cached[1] > now:
                    return cached[0]

        endpoint = "%s/api/Autenticacion" % self.hka_api_url.rstrip("/")
        payload = {
            "usuario": self.hka_api_user,
            "clave": self.hka_api_password,
        }
        try:
            response = _HKA_SESSION.post(
                endpoint,
                json=payload,
                timeout=self.hka_timeout or 30,
            )
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as exc:
            _logger.exception("Error de comunicacion con HKA autenticacion")
            raise UserError(_("Error de conexion con HKA (Autenticacion): %s") % exc) from exc
        except ValueError as exc:
            _logger.exception("Respuesta no JSON en HKA autenticacion")
            raise UserError(_("La respuesta de autenticacion no es JSON valido.")) from exc

        token = data.get("token")
        if not token:
            raise UserError(
                _("No se obtuvo token de HKA. Respuesta: %s") % json.dumps(data, ensure_ascii=False)
            )
        with _HKA_TOKEN_LOCK:
            _HKA_TOKEN_CACHE[cache_key] = (token, time.monotonic() + _HKA_TOKEN_TTL_SECONDS)
        return token

    def hka_request(self, method, path, payload=None, params=None, timeout=None):
        """Envía petición HTTP (GET/POST/DELETE) a HKA reutilizando sesión y token cacheado, reintentando 1 vez en 401."""
        self.ensure_one()
        endpoint = "%s/%s" % (self.hka_api_url.rstrip("/"), path.lstrip("/"))
        req_timeout = timeout or self.hka_timeout or 30
        http_method = (method or "POST").upper()

        token = self.hka_get_token()
        headers = {
            "Authorization": "Bearer %s" % token,
            "Content-Type": "application/json",
        }
        req_kwargs = {"headers": headers, "timeout": req_timeout}
        if params:
            req_kwargs["params"] = params
        if payload is not None:
            req_kwargs["json"] = payload

        response = _HKA_SESSION.request(http_method, endpoint, **req_kwargs)
        if response.status_code == 401:
            token = self.hka_get_token(force_refresh=True)
            headers["Authorization"] = "Bearer %s" % token
            response = _HKA_SESSION.request(http_method, endpoint, **req_kwargs)
        return response

    def hka_post(self, path, payload, timeout=None):
        """Envía POST a HKA reutilizando sesión HTTPS y token cacheado, reintentando 1 vez si expira (401)."""
        return self.hka_request("POST", path, payload=payload, timeout=timeout)

    def hka_call_endpoint(self, method, path, payload=None, params=None, timeout=None, log_call=True):
        """Ejecuta un endpoint HKA, valida respuesta JSON y registra historial en hka.api.log."""
        self.ensure_one()
        try:
            response = self.hka_request(method, path, payload=payload, params=params, timeout=timeout)
        except requests.RequestException as exc:
            if log_call and "hka.api.log" in self.env:
                self.env["hka.api.log"].sudo().create({
                    "company_id": self.id,
                    "http_method": (method or "POST").upper(),
                    "endpoint": path,
                    "request_json": json.dumps(payload or params or {}, indent=2, ensure_ascii=False),
                    "response_json": str(exc),
                    "status_code": 0,
                    "success": False,
                })
            raise UserError(_("Error de conexión con HKA (%s): %s") % (path, exc)) from exc

        try:
            data = response.json() if response.text else {}
        except ValueError:
            data = {"raw": response.text}

        ok = 200 <= response.status_code < 300
        if log_call and "hka.api.log" in self.env:
            self.env["hka.api.log"].sudo().create({
                "company_id": self.id,
                "http_method": (method or "POST").upper(),
                "endpoint": path,
                "request_json": json.dumps(payload if payload is not None else (params or {}), indent=2, ensure_ascii=False),
                "response_json": json.dumps(data, indent=2, ensure_ascii=False) if isinstance(data, (dict, list)) else str(data),
                "status_code": response.status_code,
                "success": ok,
            })

        if not ok:
            msg = data.get("mensaje") if isinstance(data, dict) else response.text
            raise UserError(_("HKA devolvió HTTP %s en %s:\n%s") % (response.status_code, path, msg or response.text))
        return data


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    hka_api_url = fields.Char(related="company_id.hka_api_url", readonly=False)
    hka_api_user = fields.Char(related="company_id.hka_api_user", readonly=False)
    hka_api_password = fields.Char(related="company_id.hka_api_password", readonly=False)
    hka_serie = fields.Char(related="company_id.hka_serie", readonly=False)
    hka_timeout = fields.Integer(related="company_id.hka_timeout", readonly=False)
