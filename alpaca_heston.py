"""Arranque Heston de Alpaca PAPER usando las claves y controles existentes."""
import sys

from configuracion_alpaca import main


if __name__ == '__main__':
    raise SystemExit(main(['--modelo', 'heston', *sys.argv[1:]]))
