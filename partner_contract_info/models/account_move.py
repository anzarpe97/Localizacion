# -*- coding: utf-8 -*-

from odoo import models, fields, api


class AccountMove(models.Model):
    _inherit = 'account.move'

    # Campos de contrato (provenientes del contacto, solo lectura en vista)
    contract_number = fields.Char(
        string='N° de Contrato',
        help='Número de contrato del cliente (solo lectura)'
    )
    order_number = fields.Char(
        string='N° de Pedido',
        help='Número de pedido del cliente (solo lectura)'
    )
    provider_number = fields.Char(
        string='N° Proveedor',
        help='Número de proveedor del cliente (solo lectura)'
    )

    # Campo relacionado para verificar si el partner requiere contrato
    partner_requires_contract = fields.Boolean(
        related='partner_id.requires_contract_info',
        string='Partner Requiere Contrato',
        readonly=True,
        store=True
    )

    # Campos específicos de factura (editables)
    contract_date_from = fields.Date(
        string='Desde',
        help='Fecha de inicio del periodo del contrato'
    )
    contract_date_to = fields.Date(
        string='Hasta',
        help='Fecha de fin del periodo del contrato'
    )
    contract_hes = fields.Char(
        string='HES',
        help='Valor HES del contrato'
    )
    contract_acta = fields.Char(
        string='ACTA',
        help='Número de ACTA del contrato'
    )

    @api.onchange('partner_id')
    def _onchange_partner_id_contract_info(self):
        """Autocompletar campos de contrato al cambiar el cliente"""
        if self.partner_id and self.partner_id.requires_contract_info:
            # Si el partner requiere contrato, copiar los campos del partner
            self.contract_number = self.partner_id.contract_number
            self.order_number = self.partner_id.order_number
            self.provider_number = self.partner_id.provider_number
        else:
            # Si el partner no requiere contrato o no hay partner, limpiar todos los campos
            self.contract_number = False
            self.order_number = False
            self.provider_number = False
            self.contract_date_from = False
            self.contract_date_to = False
            self.contract_hes = False
            self.contract_acta = False

    @api.model_create_multi
    def create(self, vals_list):
        """Sobrescribir create para copiar valores de contrato del partner"""
        for vals in vals_list:
            if vals.get('partner_id'):
                partner = self.env['res.partner'].browse(vals['partner_id'])
                if partner.requires_contract_info:
                    # Copiar valores del partner solo si no están ya establecidos
                    vals.setdefault('contract_number', partner.contract_number)
                    vals.setdefault('order_number', partner.order_number)
                    vals.setdefault('provider_number', partner.provider_number)
        return super().create(vals_list)

    def write(self, vals):
        """Sobrescribir write para actualizar valores de contrato cuando cambia el partner"""
        if vals.get('partner_id'):
            partner = self.env['res.partner'].browse(vals['partner_id'])
            if partner.requires_contract_info:
                # Actualizar valores del partner si cambia el partner_id
                vals.setdefault('contract_number', partner.contract_number)
                vals.setdefault('order_number', partner.order_number)
                vals.setdefault('provider_number', partner.provider_number)
            else:
                # Limpiar valores si el nuevo partner no requiere contrato
                vals.setdefault('contract_number', False)
                vals.setdefault('order_number', False)
                vals.setdefault('provider_number', False)
                vals.setdefault('contract_date_from', False)
                vals.setdefault('contract_date_to', False)
                vals.setdefault('contract_hes', False)
                vals.setdefault('contract_acta', False)
        return super().write(vals)
