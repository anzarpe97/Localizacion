# -*- coding: utf-8 -*-

import json

from odoo import _, fields, models
from odoo.exceptions import UserError

HKA_DOC_TYPES = [
    ("01", "01 - Factura"),
    ("02", "02 - Nota de Crédito"),
    ("03", "03 - Nota de Débito"),
    ("04", "04 - Guía de Despacho / Orden de Entrega"),
    ("05", "05 - Comprobante Retención IVA"),
    ("06", "06 - Comprobante Retención ISLR"),
]


class HkaAnnulmentWizard(models.TransientModel):
    _name = "hka.annulment.wizard"
    _description = "Asistente de Anulación de Documentos HKA"

    company_id = fields.Many2one(
        "res.company",
        string="Compañía",
        default=lambda self: self.env.company,
        required=True,
    )
    move_id = fields.Many2one("account.move", string="Factura Odoo")
    serie = fields.Char(
        string="Serie",
        default=lambda self: self.env.company.hka_serie or "",
    )
    tipo_documento = fields.Selection(
        HKA_DOC_TYPES,
        string="Tipo de Documento",
        default="01",
        required=True,
    )
    numero_documento = fields.Char(string="Número de Documento HKA", required=True)
    motivo_anulacion = fields.Text(string="Motivo de Anulación", required=True)
    fecha_anulacion = fields.Date(
        string="Fecha de Anulación",
        help="Opcional. Si se deja vacío, HKA usa la fecha actual del servidor (hora Caracas).",
    )
    hora_anulacion = fields.Char(
        string="Hora de Anulación",
        help="Opcional. Formato hh:mm:ss am/pm. Si se deja vacío, HKA usa la hora actual del servidor.",
    )
    response_json = fields.Text(string="Respuesta HKA", readonly=True)

    def action_confirm_annulment(self):
        self.ensure_one()
        reason = (self.motivo_anulacion or "").strip()
        if not reason:
            raise UserError(_("Debe ingresar el motivo de anulación."))

        fecha_str = self.fecha_anulacion.strftime("%d/%m/%Y") if self.fecha_anulacion else ""
        if self.move_id:
            self.move_id.action_annul_hka_document(
                reason=reason,
                fecha_anulacion=fecha_str,
                hora_anulacion=self.hora_anulacion,
                serie=self.serie or "",
                numero_documento=self.numero_documento,
            )
            return {"type": "ir.actions.act_window_close"}

        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento,
            "numeroDocumento": self.numero_documento,
            "motivoAnulacion": reason,
        }
        if fecha_str:
            payload["fechaAnulacion"] = fecha_str
        if self.hora_anulacion:
            payload["horaAnulacion"] = self.hora_anulacion
        data = self.company_id.hka_call_endpoint("POST", "api/Anular", payload=payload)
        self.response_json = json.dumps(data, indent=2, ensure_ascii=False)
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }
