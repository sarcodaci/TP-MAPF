"""Configuracion local de Alpaca PAPER: editar solamente los tres valores.

Guardar y reiniciar el bot para aplicar los cambios.
Ejecutar este archivo inicia el bot continuo con envio de ordenes PAPER.
Usar --comprobar para verificar la conexion o --vista-previa para un ciclo sin envio.
Las claves se guardan en este archivo local; no compartirlo cuando este completo.
"""

# Numero de cuenta PAPER (PA...) o su ID. Debe corresponder a las dos claves.
CUENTA_PAPER = ""

# Pegar entre las comillas las dos claves de esa misma cuenta PAPER.
API_KEY = ""
SECRET_KEY = ""


if __name__ == "__main__":
    from configuracion_alpaca import main
    raise SystemExit(main())
