# -*- coding: utf-8 -*-

from odoo import fields, models


class HkaApiLog(models.Model):
    _name = "hka.api.log"
    _description = "Historial de Llamadas API HKA"
    _order = "create_date desc, id desc"

    company_id = fields.Many2one("res.company", string="Compañía", default=lambda self: self.env.company, required=True)
    http_method = fields.Selection(
        [("GET", "GET"), ("POST", "POST"), ("DELETE", "DELETE")],
        string="Método",
        required=True,
        default="POST",
    )
    endpoint = fields.Char(string="Endpoint", required=True)
    status_code = fields.Integer(string="HTTP Status")
    success = fields.Boolean(string="Exitoso", default=False)
    request_json = fields.Text(string="Request (JSON)")
    response_json = fields.Text(string="Response (JSON)")
