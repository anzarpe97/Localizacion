{
    "name": "HKA E-Invoice",
    "version": "17.0.1.0.0",
    "summary": "Emision de facturas electronicas de prueba con HKA",
    "author": "Tu Empresa",
    "license": "LGPL-3",
    "depends": [
        "account",
        "account_debit_note",
        "stock",
        "sale_stock",
        "partner_contract_info",
    ],
    "data": [
        "security/hka_security.xml",
        "views/res_company_views.xml",
        "views/res_partner_views.xml",
        "views/account_move_views.xml",
        "views/stock_picking_views.xml"
    ],
    "installable": True,
    "application": False,
}
