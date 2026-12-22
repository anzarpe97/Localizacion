import json
import logging
import re
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

import requests

from odoo import _, fields, models
from odoo.exceptions import UserError


_logger = logging.getLogger(__name__)


class AccountWhIva(models.Model):
    _inherit = "account.wh.iva"

    hka_state = fields.Selection(
        [
            ("draft", "No enviado"),
            ("sent", "Enviado"),
            ("error", "Con error"),
        ],
        string="Estado HKA",
        default="draft",
        copy=False,
        tracking=True,
    )
    hka_transaction_id = fields.Char(string="Transaccion HKA", copy=False)
    hka_document_number = fields.Char(string="Numero documento HKA", copy=False)
    hka_control_number = fields.Char(string="Numero control HKA", copy=False)
    hka_last_message = fields.Char(string="Mensaje HKA", copy=False)
    hka_request_json = fields.Text(string="Payload enviado", copy=False)
    hka_response_json = fields.Text(string="Respuesta HKA", copy=False)
    hka_pdf_file = fields.Binary(string="PDF HKA", attachment=True, copy=False)
    hka_pdf_filename = fields.Char(string="Nombre PDF HKA", copy=False)

    def _hka_format_amount(self, value):
        return "%.2f" % (value or 0.0)

    def _hka_format_date(self, value):
        date_value = fields.Date.to_date(value) if value else fields.Date.context_today(self)
        return date_value.strftime("%d/%m/%Y")

    def _hka_get_document_number(self):
        self.ensure_one()
        number = re.sub(r"\D", "", self.number or "")
        if not number:
            number = str(self.id)
        
        while len(number) > 7 and number.startswith("0"):
            number = number[1:]
            
        return number[:19]

    def _hka_get_document_type_code(self):
        self.ensure_one()
        # Para retenciones IVA, el tipoDocumento es "03" según la documentación
        return "03"

    def _hka_prepare_retention_payload(self):
        self.ensure_one()
        
        if not self.number:
            raise UserError(_("El comprobante de retención debe tener un número asignado."))
        
        if not self.date_ret:
            raise UserError(_("El comprobante de retención debe tener una fecha de retención."))

        partner = self.partner_id.commercial_partner_id
        vat = (partner.vat or "").replace("-", "").replace(" ", "")
        if vat:
            id_number = vat[1:] if len(vat) > 1 else vat
        else:
            id_number = str(partner.id)

        # Calcular totales
        total_base_imponible = self.amount_base_ret or 0.0
        total_iva = self.total_tax_ret or 0.0
        total_retenido = total_iva  # Para IVA, el total retenido es el IVA retenido

        # Generar número de comprobante de retención
        numero_comp_retencion = "ODOO%s%s" % (self.id, datetime.now().strftime("%Y%m%d%H%M%S"))

        payload = {
            "serie": self.company_id.hka_serie or "",
            "tipoDocumento": self._hka_get_document_type_code(),
            "numeroDocumento": self._hka_get_document_number(),
            "numeroControl": self.number or "",
            "totalRetencion": {
                "totalBaseImponible": self._hka_format_amount(total_base_imponible),
                "numeroCompRetencion": numero_comp_retencion,
                "fechaEmisionCR": self._hka_format_date(self.date_ret),
                "totalIVA": self._hka_format_amount(total_iva),
                "totalRetenido": self._hka_format_amount(total_retenido),
            }
        }

        _logger.info(
            "HKA Retención IVA payload debug: wh_id=%s number=%s payload=%s",
            self.id,
            self.number,
            json.dumps(payload, ensure_ascii=False),
        )
        return payload, numero_comp_retencion

    def action_send_hka_wh_iva(self):
        for wh in self:
            if wh.hka_state == "sent":
                raise UserError(_("Este comprobante de retención ya fue emitido exitosamente a HKA."))
            if wh.state != "done":
                raise UserError(_("Primero debes confirmar y realizar el comprobante de retención."))
            if not wh.company_id.hka_api_url:
                raise UserError(_("La compañía no tiene configurada la URL de la API HKA."))

            payload, transaccion = wh._hka_prepare_retention_payload()
            wh.hka_request_json = json.dumps(payload, indent=2, ensure_ascii=False)

            token = wh.company_id.hka_get_token()
            endpoint = "%s/api/Aplicar retencion" % wh.company_id.hka_api_url.rstrip("/")
            headers = {
                "Authorization": "Bearer %s" % token,
                "Content-Type": "application/json",
            }

            try:
                response = requests.post(
                    endpoint,
                    headers=headers,
                    json=payload,
                    timeout=wh.company_id.hka_timeout or 30,
                )
                response.raise_for_status()
                data = response.json()
            except requests.RequestException as exc:
                err_text = ""
                if exc.response is not None:
                    err_text = exc.response.text
                
                wh.write(
                    {
                        "hka_state": "error",
                        "hka_last_message": str(exc),
                        "hka_response_json": err_text,
                    }
                )
                raise UserError(_("Error al emitir retención IVA en HKA:\n%s\nDetalle:\n%s") % (exc, err_text)) from exc
            except ValueError as exc:
                wh.write(
                    {
                        "hka_state": "error",
                        "hka_last_message": "Respuesta no JSON",
                    }
                )
                raise UserError(_("HKA respondió un contenido no JSON.")) from exc

            codigo = data.get("codigo")
            mensaje = data.get("mensaje", "")
            validaciones = data.get("validaciones", [])
            
            # Considerar éxito si codigo es vacío/OK o si no hay validaciones de error
            success = (not codigo or codigo.lower() in {"ok", "00", "0"}) and not validaciones
            
            wh_vals = {
                "hka_response_json": json.dumps(data, indent=2, ensure_ascii=False),
                "hka_transaction_id": transaccion,
                "hka_last_message": mensaje,
                "hka_state": "sent" if success else "error",
            }
            wh.write(wh_vals)

            if not success:
                detalles = "\n".join(validaciones) if isinstance(validaciones, list) else str(validaciones)
                raise UserError(
                    _("HKA respondió con error al emitir retención IVA: %s\n\nDetalle (Validaciones):\n%s") % (mensaje, detalles)
                )

        if len(self) == 1:
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("Emisión de Retención IVA HKA Exitosa"),
                    "message": _("El comprobante de retención IVA fue emitido exitosamente en HKA."),
                    "type": "success",
                    "sticky": False,
                }
            }

        return True

    def action_cancel_hka_wh_iva(self):
        """Cancela una retención IVA en HKA usando el método DELETE"""
        for wh in self:
            if wh.hka_state != "sent":
                raise UserError(_("El comprobante de retención debe estar emitido en HKA para poder cancelarlo."))
            if not wh.hka_document_number:
                raise UserError(_("No se tiene el número de documento HKA para cancelar."))

            payload = {
                "serie": wh.company_id.hka_serie or "",
                "tipoDocumento": wh._hka_get_document_type_code(),
                "numeroDocumento": wh.hka_document_number,
                "numeroControl": wh.number or "",
            }

            token = wh.company_id.hka_get_token()
            endpoint = "%s/api/Aplicar retencion" % wh.company_id.hka_api_url.rstrip("/")
            headers = {
                "Authorization": "Bearer %s" % token,
                "Content-Type": "application/json",
            }

            try:
                response = requests.delete(
                    endpoint,
                    headers=headers,
                    json=payload,
                    timeout=wh.company_id.hka_timeout or 30,
                )
                response.raise_for_status()
                data = response.json()
            except requests.RequestException as exc:
                err_text = exc.response.text if exc.response is not None else str(exc)
                raise UserError(_("Error al cancelar retención IVA en HKA:\n%s") % err_text) from exc
            except ValueError:
                raise UserError(_("HKA respondió un contenido no JSON."))

            codigo = data.get("codigo")
            mensaje = data.get("mensaje", "")
            validaciones = data.get("validaciones", [])
            
            success = (not codigo or codigo.lower() in {"ok", "00", "0"}) and not validaciones
            
            if success:
                wh.write({
                    "hka_state": "draft",
                    "hka_last_message": mensaje,
                    "hka_response_json": json.dumps(data, indent=2, ensure_ascii=False),
                })
            else:
                detalles = "\n".join(validaciones) if isinstance(validaciones, list) else str(validaciones)
                raise UserError(
                    _("HKA respondió con error al cancelar retención IVA: %s\n\nDetalle:\n%s") % (mensaje, detalles)
                )

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Cancelación de Retención IVA HKA Exitosa"),
                "message": _("El comprobante de retención IVA fue cancelado exitosamente en HKA."),
                "type": "success",
                "sticky": False,
            }
        }

    def action_get_hka_wh_iva_info(self):
        """Consulta la información de una retención IVA en HKA usando el método GET"""
        for wh in self:
            if not wh.hka_document_number:
                raise UserError(_("No se tiene el número de documento HKA para consultar."))

            payload = {
                "serie": wh.company_id.hka_serie or "",
                "tipoDocumento": wh._hka_get_document_type_code(),
                "numeroDocumento": wh.hka_document_number,
                "numeroControl": wh.number or "",
            }

            token = wh.company_id.hka_get_token()
            endpoint = "%s/api/Aplicar retencion" % wh.company_id.hka_api_url.rstrip("/")
            headers = {
                "Authorization": "Bearer %s" % token,
                "Content-Type": "application/json",
            }

            try:
                response = requests.get(
                    endpoint,
                    headers=headers,
                    json=payload,
                    timeout=wh.company_id.hka_timeout or 30,
                )
                response.raise_for_status()
                data = response.json()
            except requests.RequestException as exc:
                err_text = exc.response.text if exc.response is not None else str(exc)
                raise UserError(_("Error al consultar retención IVA en HKA:\n%s") % err_text) from exc
            except ValueError:
                raise UserError(_("HKA respondió un contenido no JSON."))

            wh.write({
                "hka_response_json": json.dumps(data, indent=2, ensure_ascii=False),
            })

            info_retencion = data.get("infoRetencion", {})
            if info_retencion:
                message = _("Información de retención IVA en HKA:\n\n")
                message += _("Número de Comprobante: %s\n") % info_retencion.get("numeroCompRetencion", "N/A")
                message += _("Fecha de Emisión: %s\n") % info_retencion.get("fechaEmisionCR", "N/A")
                message += _("Base Imponible: %s\n") % info_retencion.get("totalesRetencion", {}).get("totalBaseImponible", "N/A")
                message += _("Total IVA: %s\n") % info_retencion.get("totalesRetencion", {}).get("totalIVA", "N/A")
                message += _("Total Retenido: %s") % info_retencion.get("totalesRetencion", {}).get("totalRetenido", "N/A")
                
                return {
                    "type": "ir.actions.client",
                    "tag": "display_notification",
                    "params": {
                        "title": _("Información de Retención IVA HKA"),
                        "message": message,
                        "type": "info",
                        "sticky": True,
                    }
                }
            else:
                raise UserError(_("No se encontró información de la retención IVA en HKA."))
