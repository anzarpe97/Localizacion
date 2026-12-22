# -*- coding: utf-8 -*-

from odoo import models, fields


class ResPartner(models.Model):
    _inherit = 'res.partner'

    # Check para indicar si requiere información de contrato
    requires_contract_info = fields.Boolean(
        string='Requiere información de contrato',
        help='Marque esta casilla si este contacto requiere información de contrato en las facturas'
    )

    # Campos de información de contrato
    contract_number = fields.Char(
        string='N° de Contrato',
        help='Número de contrato del contacto'
    )
    order_number = fields.Char(
        string='N° de Pedido',
        help='Número de pedido del contacto'
    )
    provider_number = fields.Char(
        string='N° Proveedor',
        help='Número de proveedor del contacto'
    )
