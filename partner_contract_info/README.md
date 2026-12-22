# Información de Contrato en Contactos

Módulo para Odoo 16 que agrega funcionalidad de información de contrato en contactos y facturas de cliente.

## Características

### En Contactos (res.partner)
- **Check "Requiere información de contrato"**: Permite indicar qué contactos requieren información de contrato en las facturas
- **Nueva pestaña "Información de Contrato"**: Contiene los siguientes campos:
  - N° de Contrato
  - N° de Pedido
  - N° Proveedor

### En Facturas de Cliente (account.move)
Cuando se selecciona un contacto con el check activado en una factura de cliente:
- **Campos de contrato (solo lectura)**: Se autocompletan automáticamente desde el contacto:
  - N° de Contrato
  - N° de Pedido
  - N° Proveedor
- **Campos específicos de factura (editables)**: 
  - Desde (Fecha)
  - Hasta (Fecha)
  - HES (Numérico)
  - ACTA (Char)

## Comportamiento
- Si el check no está activado en el contacto, los campos de contrato no se muestran en la factura
- Al cambiar el cliente en una factura en borrador, la información se actualiza automáticamente según el nuevo contacto
- Los campos de contrato provenientes del contacto son de solo lectura en la factura
- Los campos específicos de factura son editables en cada factura

## Instalación
1. Copiar el módulo en el directorio de addons de Odoo
2. Actualizar la lista de módulos en Odoo
3. Buscar e instalar "Información de Contrato en Contactos"

## Dependencias
- base
- account

## Versión
- Odoo 16.0
- Versión del módulo: 16.0.1.0.0
