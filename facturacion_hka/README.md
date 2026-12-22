# HKA E-Invoice Demo para Odoo

Addon base para pruebas de emision de facturas electronicas con la API demo de HKA.

## Incluye

- Configuracion en Ajustes para URL, usuario, clave y serie.
- Boton en factura de cliente para enviar a `POST /api/Emision`.
- Autenticacion previa por `POST /api/Autenticacion`.
- Registro del payload enviado y respuesta devuelta por la API.

## Instalacion

1. Copia la carpeta `hka_einvoice_demo` dentro de tu ruta de addons.
2. Reinicia Odoo.
3. Actualiza la lista de aplicaciones.
4. Instala el modulo **HKA E-Invoice Demo**.

## Configuracion

1. Ve a Ajustes > HKA.
2. Completa:
   - URL API: `https://emision.thefactoryhka.com.ve`
   - Usuario y Clave de entorno demo.
   - Serie por defecto.
3. Guarda.

## Uso

1. Crea una factura de cliente.
2. Publicala.
3. Haz clic en **Enviar a HKA Demo**.
4. Revisa la pestana **HKA Demo** para request/response.

## Notas

- Este modulo es para pruebas y mapeo inicial. Ajusta campos del payload segun reglas de negocio y validaciones fiscales reales.
- La API usa JWT Bearer en el header `Authorization`.
