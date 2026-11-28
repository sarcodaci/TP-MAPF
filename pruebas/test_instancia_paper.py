"""Bloqueo de procesos auxiliares de prueba; no inicia ni conecta ningún bot."""
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
from instancia_paper import bloquear_instancia, InstanciaPaperActiva


PROBAR='''
import sys
from instancia_paper import bloquear_instancia, InstanciaPaperActiva
try:
    with bloquear_instancia(sys.argv[1]):
        print('adquirido')
except InstanciaPaperActiva:
    print('ocupado')
    raise SystemExit(23)
'''


class InstanciaPaperTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.ruta=Path(self.tmp.name)/'.paper.lock'

    def probar_proceso(self,ruta=None):
        return subprocess.run([sys.executable,'-c',PROBAR,str(ruta or self.ruta)],
            cwd=BASE,capture_output=True,text=True,timeout=15)

    def test_nested_conserva_lock_hasta_salir_del_contexto_exterior(self):
        with bloquear_instancia(self.ruta):
            with bloquear_instancia(self.ruta):
                self.assertEqual(self.probar_proceso().returncode,23)
            # El API interno terminó, pero el guard del launcher sigue activo.
            r=self.probar_proceso()
            self.assertEqual(r.returncode,23,r.stderr)
            self.assertEqual(r.stdout.strip(),'ocupado')
        r=self.probar_proceso()
        self.assertEqual(r.returncode,0,r.stderr)

    def test_excepcion_interna_no_libera_propiedad_exterior(self):
        with bloquear_instancia(self.ruta):
            with self.assertRaisesRegex(ValueError,'prueba'):
                with bloquear_instancia(self.ruta):raise ValueError('prueba')
            self.assertEqual(self.probar_proceso().returncode,23)
        self.assertEqual(self.probar_proceso().returncode,0)

    def test_otro_hilo_no_puede_heredar_lock_del_proceso(self):
        def intentar():
            try:
                with bloquear_instancia(self.ruta):return 'adquirido'
            except InstanciaPaperActiva as exc:return str(exc)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with bloquear_instancia(self.ruta):
                msg=pool.submit(intentar).result(timeout=5)
                self.assertIn('otra instancia PAPER',msg)
                self.assertIn('continúa sin cambios',msg)
            self.assertEqual(pool.submit(intentar).result(timeout=5),'adquirido')

    def test_ruta_distinta_es_independiente(self):
        otra=self.ruta.with_name('otro.lock')
        with bloquear_instancia(self.ruta):
            with bloquear_instancia(otra):pass
            self.assertEqual(self.probar_proceso(otra).returncode,0)
            self.assertEqual(self.probar_proceso().returncode,23)

    def test_wrapper_api_anida_guard_del_launcher_con_base_mutable(self):
        sys.path.insert(0,str(BASE/'08_Paper_trading'/'_api'))
        import paper_bot
        with patch.object(paper_bot,'BASE',self.ruta.parent):
            with bloquear_instancia(self.ruta):
                with paper_bot.instancia_unica():pass
                self.assertEqual(self.probar_proceso().returncode,23)
        self.assertEqual(self.probar_proceso().returncode,0)

    def test_modulo_lock_no_importa_api_ni_credenciales(self):
        codigo="import sys; import instancia_paper; assert not {'claves_alpaca','configuracion_alpaca','api_alpaca','paper_bot'} & set(sys.modules)"
        r=subprocess.run([sys.executable,'-c',codigo],cwd=BASE,capture_output=True,text=True,timeout=15)
        self.assertEqual(r.returncode,0,r.stderr)


if __name__=='__main__':unittest.main()
