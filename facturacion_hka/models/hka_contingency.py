# -*- coding: utf-8 -*-

import json

from odoo import _, fields, models


class HkaContingencyDocument(models.Model):
    _name = "hka.contingency.document"
    _description = "Documento de Contingencia HKA"
    _order = "create_date desc, id desc"

    name = fields.Char(string="Referencia", default="Nuevo", required=True)
    company_id = fields.Many2one("res.company", string="Compañía", default=lambda self: self.env.company, required=True)
    hka_contingency_id = fields.Char(string="ID Contingencia HKA", copy=False)
    fecha_inicio = fields.Date(string="Fecha Inicio", default=fields.Date.context_today)
    fecha_fin = fields.Date(string="Fecha Fin", default=fields.Date.context_today)
    payload_json = fields.Text(
        string="Documento Contingencia (JSON)",
        default='{\n  "documentoContingencia": {}\n}',
    )
    response_json = fields.Text(string="Respuesta HKA (JSON)", readonly=True)
    file_data = fields.Binary(string="Archivo Respaldo / CSV", readonly=True)
    file_name = fields.Char(string="Nombre Archivo", readonly=True)

    def action_registrar_contingencia(self):
        self.ensure_one()
        payload = json.loads(self.payload_json or "{}")
        data = self.company_id.hka_call_endpoint("POST", "api/Contingencia/Registrar", payload=payload)
        self.write({
            "hka_contingency_id": str(data.get("id") or data.get("idContingencia") or self.hka_contingency_id or ""),
            "response_json": json.dumps(data, indent=2, ensure_ascii=False),
        })

    def action_listado_contingencia(self):
        self.ensure_one()
        payload = {
            "fechaInicio": self.fecha_inicio.strftime("%d/%m/%Y") if self.fecha_inicio else "",
            "fechaFin": self.fecha_fin.strftime("%d/%m/%Y") if self.fecha_fin else "",
        }
        data = self.company_id.hka_call_endpoint("POST", "api/Contingencia/Listado", payload=payload)
        self.response_json = json.dumps(data, indent=2, ensure_ascii=False)

    def action_descargar_contingencia(self):
        self.ensure_one()
        payload = {"id": self.hka_contingency_id or ""}
        data = self.company_id.hka_call_endpoint("POST", "api/Contingencia/Descargar", payload=payload)
        vals = {"response_json": json.dumps(data, indent=2, ensure_ascii=False)}
        if data.get("archivo"):
            vals["file_data"] = data["archivo"]
            vals["file_name"] = "contingencia_%s.pdf" % (self.hka_contingency_id or self.id)
        self.write(vals)

    def action_exportar_csv_contingencia(self):
        self.ensure_one()
        payload = {
            "fechaInicio": self.fecha_inicio.strftime("%d/%m/%Y") if self.fecha_inicio else "",
            "fechaFin": self.fecha_fin.strftime("%d/%m/%Y") if self.fecha_fin else "",
        }
        data = self.company_id.hka_call_endpoint("POST", "api/Contingencia/ExportarCSV", payload=payload)
        vals = {"response_json": json.dumps(data, indent=2, ensure_ascii=False)}
        if data.get("archivo"):
            vals["file_data"] = data["archivo"]
            vals["file_name"] = "contingencia_%s.csv" % self.id
        self.write(vals)
