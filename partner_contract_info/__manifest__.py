# -*- coding: utf-8 -*-
{
    'name': 'Información de Contrato en Contactos',
    'version': '17.0.1.0.0',
    'category': 'Base',
    'summary': 'Agrega información de contrato en contactos y facturas',
    'description': """
        Módulo para agregar información de contrato en contactos y facturas:
        - En res.partner: campos de N° de Contrato, N° de Pedido, N° Proveedor
        - Check para indicar qué contactos requieren información de contrato
        - En account.move: campos de contrato (solo lectura) y campos específicos de factura
        - Campos específicos de factura: Desde, Hasta, HES, ACTA
        - Autocompletado de campos al cambiar cliente en factura
    """,
    'author': 'Custom',
    'depends': ['base', 'account'],
    'data': [
        'views/res_partner_views.xml',
        'views/account_move_views.xml',
    ],
    'installable': True,
    'application': True,
    'license': 'LGPL-3',
}
