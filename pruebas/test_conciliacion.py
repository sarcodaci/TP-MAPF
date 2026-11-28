import unittest
from reconciliar_alpaca import conciliar


class ConciliacionTests(unittest.TestCase):
    def orden(self,cid='fer-bs-a',symbol='X261218C00100000',qty=1):
        return dict(id=cid,client_order_id=cid,symbol=symbol,filled_qty=str(qty))

    def fill(self,orden,precio=2,side='buy',fecha='2026-10-01T15:00:00Z'):
        return dict(id='fill-'+orden['id'],order_id=orden['id'],symbol=orden['symbol'],qty=orden['filled_qty'],
                    price=str(precio),side=side,transaction_time=fecha,activity_type='FILL')

    def test_vencimiento_requiere_evento_y_cierra_costo(self):
        o=self.orden(); a=self.fill(o)
        incompleto=conciliar([o],[a],[])
        self.assertEqual(incompleto['resumen']['estado'],'requiere_revision')
        self.assertEqual(incompleto['resumen']['pnl_realizado_bruto'],0)
        exp=dict(id='exp',symbol=o['symbol'],activity_type='OPEXP',qty='-1',status='executed',date='2026-12-18')
        r=conciliar([o],[a,exp],[])
        self.assertEqual(r['resumen']['estado'],'conciliado_bruto')
        self.assertEqual(r['resumen']['pnl_realizado_bruto'],-200)

    def ejercicio(self):
        o=self.orden()
        exc=dict(id='exc',symbol=o['symbol'],activity_type='OPEXC',qty='-1',status='executed',date='2026-12-18',group_id='g')
        trade=dict(id='trd',symbol='X',activity_type='OPTRD',qty='100',price='100',net_amount='-10000',
                   status='executed',date='2026-12-18',group_id='g')
        posicion=dict(symbol='X',qty='100',cost_basis='10200',current_price='105')
        return o,[self.fill(o),exc,trade],[posicion]

    def test_ejercicio_transfiere_prima_sin_duplicar_perdida(self):
        o,a,p=self.ejercicio(); r=conciliar([o],a,p)
        self.assertEqual(r['resumen']['estado'],'conciliado_bruto')
        self.assertEqual(r['resumen']['pnl_realizado_bruto'],0)
        self.assertEqual(r['resumen']['pnl_no_realizado_bruto'],300)
        self.assertEqual(r['transferencias'][0]['costo_acciones'],10200)
        self.assertEqual(r['abiertos'][0]['pata'],'acciones_ejercicio')

    def test_optrd_ambiguo_no_inventa_acciones(self):
        o,a,p=self.ejercicio(); a[-1]['group_id']='otro'
        r=conciliar([o],a,p)
        self.assertEqual(r['resumen']['estado'],'requiere_revision')
        self.assertEqual(r['transferencias'],[])

    def test_venta_manual_de_lote_bot_es_identificada(self):
        compra=self.orden(); venta=self.orden('manual'); a=[self.fill(compra),self.fill(venta,3,'sell','2026-10-02T15:00:00Z')]
        r=conciliar([compra,venta],a,[])
        self.assertEqual(r['resumen']['pnl_realizado_bruto'],100)
        self.assertTrue(r['cierres'][0]['cierre_manual'])
        self.assertEqual(r['cierres'][0]['modelo'],'bs')

    def test_manual_no_contamina_bot_y_cargos_no_se_prorratean(self):
        o=self.orden('manual'); a=[self.fill(o)]
        a.append(dict(id='fee',date='2026-10-01',activity_type='FEE',net_amount='-1'))
        r=conciliar([o],a,[dict(symbol=o['symbol'],qty='1',cost_basis='200',current_price='2')])
        self.assertEqual(r['resumen']['pnl_total_bruto'],0)
        self.assertEqual(r['abiertos'],[])
        self.assertEqual(r['resumen']['cargos_cuenta_sin_atribuir'],-1)

    def test_fills_duplicados_y_incompletos_no_certifican(self):
        o=self.orden(); a=self.fill(o)
        with self.assertRaisesRegex(ValueError,'duplicadas'): conciliar([o],[a,a],[])
        o['filled_qty']='2'
        self.assertEqual(conciliar([o],[a],[])['resumen']['estado'],'requiere_revision')

    def test_modelo_historico_no_se_reasigna(self):
        o=self.orden('fer-antiguo')
        p=dict(symbol=o['symbol'],qty='1',cost_basis='200',current_price='2')
        r=conciliar([o],[self.fill(o)],[p])
        self.assertEqual(r['abiertos'][0]['modelo'],'legado_sin_modelo')

    def paquete(self,cid='fer-bfo-apertura',cantidad=2):
        # El padre no tiene symbol; los client ids de las patas son del broker.
        short=self.orden('broker-'+cid+'-short','X261218P00100000',cantidad)
        long=self.orden('broker-'+cid+'-long','X261218P00090000',cantidad)
        short.update(side='sell',ratio_qty='1')
        long.update(side='buy',ratio_qty='1')
        return dict(id=cid,client_order_id=cid,order_class='mleg',filled_qty=str(cantidad),legs=[short,long])

    def fills_paquete(self,paquete,precios=(3,1),fecha='2026-10-01T15:00:00Z'):
        return [self.fill(pata,precio,pata['side'],fecha) for pata,precio in zip(paquete['legs'],precios)]

    def test_vertical_nested_atribuye_patas_al_paquete_y_no_duplica_unidades(self):
        entrada=self.paquete()
        posiciones=[dict(symbol=entrada['legs'][0]['symbol'],qty='-2',cost_basis='-600',current_price='4'),
                    dict(symbol=entrada['legs'][1]['symbol'],qty='2',cost_basis='200',current_price='1.5')]
        fills=self.fills_paquete(entrada)
        fills[0]['side']='sell_short'
        r=conciliar([entrada],fills,posiciones,{entrada['client_order_id']:{'modelo_precio':'bs'}})
        self.assertEqual(r['resumen']['estado'],'conciliado_bruto')
        self.assertEqual(r['resumen']['pnl_no_realizado_bruto'],-100)
        self.assertEqual(r['resumen']['lotes_bot_abiertos'],2)
        self.assertEqual({l['client_order_id'] for l in r['abiertos']},{entrada['client_order_id']})
        self.assertEqual({l['modelo'] for l in r['abiertos']},{'bs'})
        self.assertEqual({l['symbol']:l['cantidad'] for l in r['abiertos']},
                         {entrada['legs'][0]['symbol']:-2,entrada['legs'][1]['symbol']:2})

    def test_cierre_manual_multileg_hereda_origen_y_calcula_pnl_por_pata(self):
        entrada=self.paquete(cantidad=2); salida=self.paquete('manual-cierre',cantidad=1)
        for pata in salida['legs']:
            pata['side']='buy' if pata['side']=='sell' else 'sell'
        actividades=self.fills_paquete(entrada)+self.fills_paquete(salida,(4,1.5),'2026-10-02T15:00:00Z')
        actividades[2]['side']='buy_to_cover'
        posiciones=[dict(symbol=entrada['legs'][0]['symbol'],qty='-1',cost_basis='-300',current_price='4'),
                    dict(symbol=entrada['legs'][1]['symbol'],qty='1',cost_basis='100',current_price='1.5')]
        r=conciliar([entrada,salida],actividades,posiciones,
                    {entrada['client_order_id']:{'modelo_precio':'ibt'}})
        self.assertEqual(r['resumen']['estado'],'conciliado_bruto')
        self.assertEqual(r['resumen']['pnl_realizado_bruto'],-50)
        self.assertEqual(r['resumen']['pnl_no_realizado_bruto'],-50)
        self.assertEqual(r['resumen']['pnl_total_bruto'],-100)
        self.assertTrue(all(c['cierre_manual'] for c in r['cierres']))
        self.assertEqual({c['client_order_id_entrada'] for c in r['cierres']},{entrada['client_order_id']})
        self.assertEqual({c['client_order_id_salida'] for c in r['cierres']},{salida['client_order_id']})
        self.assertEqual({c['modelo'] for c in r['cierres']},{'ibt'})

    def test_butterfly_ratio_dos_verifica_contratos_de_cada_pata(self):
        entrada=self.paquete(cantidad=2)
        media=entrada['legs'][1]
        media.update(filled_qty='4',ratio_qty='2')
        alta=self.orden('broker-pata-alta','X261218P00080000',2)
        alta.update(side='sell',ratio_qty='1')
        entrada['legs'].append(alta)
        posiciones=[dict(symbol=p['symbol'],qty=str(int(p['filled_qty'])*(1 if p['side']=='buy' else -1)),
                         current_price=str(precio)) for p,precio in zip(entrada['legs'],(3,1,.2))]
        fills=self.fills_paquete(entrada,(3,1,.2))
        r=conciliar([entrada],fills,posiciones)
        self.assertEqual(r['resumen']['estado'],'conciliado_bruto')
        self.assertEqual(r['resumen']['pnl_total_bruto'],0)
        self.assertEqual(sorted(abs(l['cantidad']) for l in r['abiertos']),[2,2,4])

    def test_fills_parciales_de_pata_suman_y_faltante_bloquea_certificacion(self):
        entrada=self.paquete()
        fills=self.fills_paquete(entrada)
        parcial=dict(fills[0],id='parcial-1',qty='1',price='2.9')
        final=dict(fills[0],id='parcial-2',qty='1',price='3.1',transaction_time='2026-10-01T15:01:00Z')
        posiciones=[dict(symbol=entrada['legs'][0]['symbol'],qty='-2',cost_basis='-600',current_price='3'),
                    dict(symbol=entrada['legs'][1]['symbol'],qty='2',cost_basis='200',current_price='1')]
        r=conciliar([entrada],[parcial,final,fills[1]],posiciones)
        self.assertEqual(r['resumen']['estado'],'conciliado_bruto')
        self.assertAlmostEqual(r['resumen']['pnl_no_realizado_bruto'],0)
        incompleto=conciliar([entrada],[parcial,fills[1]],posiciones)
        self.assertEqual(incompleto['resumen']['estado'],'requiere_revision')
        self.assertIn('Cantidad de fills no coincide con orden '+entrada['legs'][0]['id'],
                      incompleto['resumen']['alertas'])

    def test_ordenes_duplicadas_en_padres_o_patas_no_se_aceptan(self):
        entrada=self.paquete()
        casos=([entrada,entrada],
               [entrada,dict(id='otro',client_order_id='otro',legs=[entrada['legs'][0]])],
               [entrada,entrada['legs'][0]])
        for ordenes in casos:
            with self.subTest(ordenes=len(ordenes)):
                with self.assertRaisesRegex(ValueError,'Ordenes duplicadas'):
                    conciliar(ordenes,[],[])

    def test_fill_en_padre_aggregate_no_inventa_operacion(self):
        entrada=self.paquete()
        agregado=dict(id='fill-padre',order_id=entrada['id'],symbol='X261218P00100000',
                      qty='2',price='2',side='sell',transaction_time='2026-10-01T15:00:00Z',activity_type='FILL')
        r=conciliar([entrada],[agregado],[])
        self.assertEqual(r['resumen']['estado'],'requiere_revision')
        self.assertEqual(r['abiertos'],[])
        self.assertIn('Fill agregado sin identificar la pata: fill-padre',r['resumen']['alertas'])


if __name__=='__main__': unittest.main()
