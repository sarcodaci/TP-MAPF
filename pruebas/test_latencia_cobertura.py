"""El monitor reutiliza fills finales; incertidumbre y riesgo siguen vigentes."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(BASE/'08_Paper_trading/_api'))
import cobertura
import paper_bot as bot
from test_replica import HedgeAPI


class LatenciaCoberturaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.reg=bot.Registro(Path(self.tmp.name)/'test.sqlite','test');self.addCleanup(self.reg.db.close)
        cobertura.inicializar(self.reg)
        self.api=HedgeAPI();self.api.request=Mock(wraps=self.api.request)

    def agregar(self,cid,status='filled',side='buy',qty=10,filled=10,**cambios):
        order=dict(symbol='COP',qty=str(qty),side=side,type='limit',client_order_id=cid)
        resp=dict(order,status=status,filled_qty=str(filled),id=cid)
        resp.update(cambios)
        self.reg.db.execute('INSERT INTO hedge_ordenes VALUES (?,?,?,?)',
                            (self.reg.account,cid,json.dumps(order),json.dumps(resp)))
        self.reg.db.commit()
        return order,resp

    def consultas_hedge(self):
        return [c for c in self.api.request.call_args_list if c.args[0]=='/v2/orders:by_client_order_id']

    def test_ochenta_fills_finales_no_generan_ochenta_consultas(self):
        for i in range(80):self.agregar(str(i),side='buy' if i%2 else 'sell')
        res=cobertura.revisar(self.api,self.reg,{},False)
        self.assertEqual(self.consultas_hedge(),[])
        self.assertIn('cubierto',[r['estado'] for r in res])
        self.assertIn('/v2/positions',[c.args[0] for c in self.api.request.call_args_list])
        self.assertFalse(self.api.posts)

    def test_terminal_con_fill_parcial_conserva_atribucion_de_acciones(self):
        self.agregar('compra',status='canceled',qty=50,filled=20)
        self.agregar('venta',side='sell',qty=10,filled=10)
        self.api.positions=[dict(symbol='COP',qty='10')]
        res=cobertura.revisar(self.api,self.reg,{},False)
        propuesta=next(r for r in res if r['estado']=='propuesta')
        self.assertEqual(propuesta['orden']['side'],'sell')
        self.assertEqual(propuesta['orden']['qty'],'10')
        self.assertEqual(self.consultas_hedge(),[])
        self.assertFalse(self.api.posts)

    def test_posiciones_ajenas_bloquean_aunque_el_fill_este_guardado(self):
        self.agregar('compra')
        self.api.positions=[dict(symbol='COP',qty='11')]
        res=cobertura.revisar(self.api,self.reg,{},True)
        self.assertIn('bloqueado_acciones_ajenas_o_asignacion',[r['estado'] for r in res])
        self.assertFalse(self.api.posts)

    def test_rejected_terminal_sigue_bloqueando_nuevos_hedges(self):
        self.agregar('rechazo',status='rejected',filled=0)
        res=cobertura.revisar(self.api,self.reg,{},True)
        self.assertEqual(self.consultas_hedge(),[])
        self.assertFalse(any('orden' in r for r in res))
        self.assertFalse(self.api.posts)

    def test_activa_se_consulta_y_solo_se_reutiliza_despues_del_fill_confirmado(self):
        order,_=self.agregar('pendiente',status='new',filled=0)
        self.api.orders['pendiente']=dict(order,id='pendiente',status='filled',filled_qty='10')
        self.api.positions=[dict(symbol='COP',qty='10')]
        for _ in range(2):cobertura.revisar(self.api,self.reg,{},False)
        self.assertEqual(len(self.consultas_hedge()),1)
        respuesta=json.loads(self.reg.db.execute('SELECT respuesta FROM hedge_ordenes').fetchone()[0])
        self.assertEqual(respuesta['status'],'filled')
        self.assertFalse(self.api.posts)

    def test_otros_estados_terminales_preservan_fills_cero(self):
        for estado in ('canceled','expired','replaced'):
            self.agregar(estado,status=estado,filled=0)
        res=cobertura.revisar(self.api,self.reg,{},False)
        self.assertEqual(self.consultas_hedge(),[])
        self.assertIn('cubierto',[r['estado'] for r in res])
        self.assertFalse(self.api.posts)

    def test_cache_no_terminal_o_incompleto_se_reconcilia(self):
        cambios=[dict(status='new',filled_qty='0'),dict(status='partially_filled',filled_qty='2'),
                 dict(status='unknown'),dict(filled_qty=None),dict(filled_qty='NaN'),
                 dict(filled_qty='11'),dict(filled_qty='9'),dict(client_order_id='otro'),
                 dict(symbol='OTRO'),dict(side='sell'),dict(qty='11')]
        for i,cambio in enumerate(cambios):
            order,resp=self.agregar(str(i))
            resp.update(cambio)
            self.reg.db.execute('UPDATE hedge_ordenes SET respuesta=? WHERE cid=?',
                                (json.dumps(resp),str(i)))
            self.api.orders[str(i)]=dict(order,status='new',filled_qty='0')
        self.reg.db.commit()
        cobertura.revisar(self.api,self.reg,{},True)
        self.assertEqual(len(self.consultas_hedge()),len(cambios))
        self.assertFalse(self.api.posts)

    def test_post_incierto_y_404_bloquea_sin_duplicar(self):
        self.agregar('incierto',status='new',filled=0)
        def request(path,*args,**kwargs):
            if path=='/v2/orders:by_client_order_id':raise HTTPError(path,404,'incierto',{},None)
            return self.api.request._mock_wraps(path,*args,**kwargs)
        self.api.request.side_effect=request
        res=cobertura.revisar(self.api,self.reg,{},True)
        self.assertIn('hedge_pendiente_reconciliar',[r['estado'] for r in res])
        self.assertFalse(self.api.posts)


if __name__=='__main__':unittest.main()
