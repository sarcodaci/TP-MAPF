"""Punto 8: API paper. Se llama desde tp.py; no requiere editar este archivo."""
import hashlib
import sys
import time
import itertools
import inspect
import json
from copy import deepcopy
from threading import Lock
from pathlib import Path
from types import SimpleNamespace
from decimal import Decimal
from contextlib import redirect_stdout

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE/'_api'))
import paper_bot as bot
from comprar_alpaca import Alpaca
from riesgo import supervisar
import cobertura
import butterfly
import ventas_garantizadas
from freno_riesgo import PAUSA

_METRICAS_LOCK=Lock()

class LecturasRevision:
    """Comparte lecturas de una sola supervision; una mutacion invalida todo."""
    def __init__(self,api):
        self.api=api
        self.lecturas={}

    def __getattr__(self,nombre):
        return getattr(self.api,nombre)

    def request(self,path,params=None,payload=None,data=False,method=None):
        lectura=payload is None and (method is None or method.upper()=='GET')
        compartible=lectura and not data and (path in ('/v2/account','/v2/clock','/v2/positions') or
                                (path=='/v2/orders' and (params or {}).get('status')=='open'))
        clave=(path,json.dumps(params,sort_keys=True,default=str),data)
        if compartible and clave in self.lecturas:
            return deepcopy(self.lecturas[clave])
        if not lectura:
            self.lecturas.clear()
        kwargs={}
        if params is not None:kwargs['params']=params
        if payload is not None:kwargs['payload']=payload
        if data:kwargs['data']=True
        if method is not None:kwargs['method']=method
        resultado=self.api.request(path,**kwargs)
        if compartible:self.lecturas[clave]=deepcopy(resultado)
        return resultado


def paso(cfg, destino, funcion, *args, revisar=None):
    kwargs = {}
    if revisar is not None and 'revisar' in inspect.signature(funcion).parameters:
        kwargs['revisar'] = revisar
    if not cfg.get('salida_simple') or destino is None:
        return funcion(*args, **kwargs)
    with (destino / 'ejecucion.log').open('a', encoding='utf-8') as log, redirect_stdout(log):
        return funcion(*args, **kwargs)

class ClientePaper(Alpaca):
    def __init__(self, enviar=False):
        super().__init__('paper')
        self.enviar = enviar

    def request(self, path, params=None, payload=None, data=False, method=None):
        if not self.enviar and (payload is not None or (method and method.upper() != 'GET')):
            raise ValueError('Vista previa: POST/DELETE/PATCH bloqueados')
        inicio=time.perf_counter()
        try:
            return super().request(path, params, payload, data, method)
        finally:
            with _METRICAS_LOCK:
                metricas=self.__dict__.setdefault('metricas_consultas',dict(total=0,segundos=0.))
                metricas['total']+=1
                metricas['segundos']+=time.perf_counter()-inicio

def verificar_identidad(cuenta, esperada, enviar=False):
    esperada = str(esperada or '').strip()
    if enviar and not esperada:
        raise ValueError('Completar CUENTA_PAPER_ESPERADA antes de enviar')
    if esperada and esperada not in (cuenta.get('id'), cuenta.get('account_number')):
        raise ValueError(f"Las claves cargadas no corresponden a la cuenta esperada {esperada}. "
                         "Cargar las dos claves de esa cuenta en esta misma ventana. No se enviaron ordenes en esta corrida.")


def persistir_freno_diario(api,cfg):
    """Una recuperación del equity o un reinicio no libera el freno alcanzado."""
    try:
        cuenta=api.request('/v2/account')
        equity,anterior,fraccion=[Decimal(str(v)) for v in (
            cuenta.get('equity'),cuenta.get('last_equity'),cfg.get('limite_perdida_diaria_pct','.01'))]
        if not all(v.is_finite() for v in (equity,anterior,fraccion)) or min(equity,anterior)<=0 or not 0<fraccion<1:
            raise ValueError('Equity o límite inválido')
        if anterior-equity<anterior*fraccion:
            return None
        motivo=f'Freno diario: caída USD {anterior-equity}; límite USD {anterior*fraccion}. Mantener salidas; revisar antes de reanudar.'
    except Exception:
        motivo='Freno de aperturas: no se pudo verificar equity y límite diario. Mantener supervisión de salidas.'
    try:
        with PAUSA.open('x',encoding='utf-8') as archivo:
            archivo.write(str(bot.ahora())+'\n'+motivo+'\n')
    except FileExistsError:
        pass
    return motivo


def resumen_ejecucion_paquetes(registro, dia):
    """Cuenta respuestas conciliadas del journal, sin consultar de nuevo al broker."""
    resumen=dict(aperturas_aceptadas_hoy=0,aperturas_con_fills_hoy=0,
                 pendientes_sin_fills=0,parciales_activas=0)
    if not registro.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bf_ordenes'").fetchone():
        return resumen
    for row in registro.db.execute('SELECT clase,dia,respuesta FROM bf_ordenes WHERE cuenta=?',(registro.account,)):
        if row['clase']!='apertura':continue
        respuesta=json.loads(row['respuesta'])
        con_fills=(Decimal(str(respuesta.get('filled_qty') or 0))>0 or
                   any(Decimal(str(l.get('filled_qty') or 0))>0 for l in respuesta.get('legs') or []))
        pendiente=respuesta.get('status') not in bot.TERMINALES
        if row['dia']==dia:
            resumen['aperturas_aceptadas_hoy']+=bool(respuesta.get('id') and respuesta.get('status')!='rejected')
            resumen['aperturas_con_fills_hoy']+=con_fills
        resumen['pendientes_sin_fills']+=pendiente and not con_fills
        resumen['parciales_activas']+=pendiente and con_fills
    return resumen

def comprobar_conexion(cuenta_esperada=''):
    api = ClientePaper(False)
    cuenta = api.request('/v2/account')
    verificar_identidad(cuenta, cuenta_esperada)
    print('Conexion a Alpaca PAPER confirmada; no se enviaron ordenes.')
    for key in ('id','account_number','status','options_trading_level','options_buying_power'):
        print(f'{key}: {cuenta.get(key, "no informado")}')
    print('Copiar id en CUENTA_PAPER_ESPERADA. Luego usar MODO=paper con ENVIAR_ORDENES=False.')
    return cuenta

def ejecutar(cfg, *, modo, enviar, cuenta_esperada, feed, presupuesto, max_trades, contratos, ciclos, intervalo,
             descargar=None, recalibrar=None):
    estrategia=cfg.get('estrategia_paper','modelo_cubierto')
    if estrategia not in ('modelo_cubierto','butterfly','mixta'):raise ValueError('estrategia_paper desconocida')
    if cfg.get('enviar_cobertura') and not cfg.get('cobertura_delta'):raise ValueError('Envio de cobertura sin monitor habilitado')
    api = ClientePaper(enviar)
    cuenta = bot.validar_cuenta(api)
    verificar_identidad(cuenta, cuenta_esperada, enviar)
    print(f"Alpaca PAPER | cuenta {cuenta['id']} | nivel opciones {cuenta.get('options_trading_level', '?')} | modelo {cfg.get('modelo_precio', 'legado')} | feed {feed}",flush=True)
    if cfg.get('perfil_paper'):
        print(f"Perfil PAPER {cfg['perfil_paper']} | ventaja minima {cfg['umbral_senal']:.1%} | pBE max {cfg['p_be_max']:.0%} | OI obligatorio: {cfg.get('oi_obligatorio',True)}",flush=True)
    if cfg.get('usar_presupuesto_completo'):
        print('Capital PAPER: poder de compra completo disponible del broker (USD '+str(cuenta.get('options_buying_power'))+'); cantidades segun fondos y liquidez.',flush=True)
    if cfg.get('ventas_garantizadas'):
        print('Ventas individuales: puts con efectivo y calls con acciones existentes; sin opcion protectora. Cantidad por defecto: 1 contrato por senal.',flush=True)
    from politica_cobertura import tipos_cobertura
    print('Cobertura de acciones: '+((', '.join(sorted(tipos_cobertura(cfg))) or 'ninguna') if cfg.get('cobertura_delta') else 'desactivada')+
          ' | las patas protectoras de paquetes se conservan.',flush=True)
    if not cfg.get('cerrar_por_perdida',True):
        print('Cierre por perdida: DESACTIVADO (opciones y paquetes). Se conserva cierre por vencimiento y beneficio neto de paquetes.',flush=True)
    elif cfg.get('filtros_salida'):
        print(f"Cierres filtrados: ganancia neta, vencimiento y stop con {cfg.get('confirmaciones_stop',1)} cotizaciones distintas; control de liquidez y frescura.",flush=True)
    if not butterfly.stop_paquetes_activo(cfg):
        print('Paquetes de 2 y 3 patas: sin tope de perdida de USD 50 ni cierre por ese stop.',flush=True)
    if cfg.get('paquetes_sin_minimo'):
        print('Paquetes de 2 y 3 patas: sin minimo fijo de ventaja; se exige ventaja neta positiva despues de costos e incertidumbre.',flush=True)
    if cfg.get('butterfly_modelo_bs') and int(cuenta.get('options_trading_level') or 0)<3:
        print('Butterflies y ventas cubiertas requieren nivel 3. Se informaran bloqueadas hasta que Alpaca lo habilite.',flush=True)
    args = SimpleNamespace(enviar=enviar,feed=feed,presupuesto=None if presupuesto is None else Decimal(str(presupuesto)),
                           max_ordenes=max_trades,cantidad=contratos,seguimiento_segundos=cfg.get('seguimiento_segundos',90),
                           caducidad_segundos=60,configuracion={'modelo':cfg,
                           'paper':{'min_open_interest':cfg.get('min_open_interest',100),'max_edad_oi_dias':4}})
    monitor_dir = BASE.parent/'09_Monitoreo_y_stop_loss'
    monitor_dir.mkdir(parents=True,exist_ok=True)
    account = hashlib.sha256(cuenta['id'].encode()).hexdigest()[:16]
    with bot.instancia_unica():
        registro = bot.Registro(BASE/'paper_ordenes.sqlite3', account)
        modelos_actualizados = False
        continuo=bool(cfg.get('monitoreo_continuo'))
        inicio_anterior = None
        segundos_supervision = 0.
        consola = sys.stdout
        inicio_etapa = ultimo_aviso = time.monotonic()
        etiquetas = dict(supervision='Revisando posiciones y ordenes',descarga='Descargando cotizaciones',deteccion_payoff='Buscando paquetes de 2 y 3 patas',
                         calibracion='Actualizando el modelo',pendientes='Revisando ordenes pendientes',
                         deteccion_bs='Comparando paquetes con el modelo',entradas_paquetes='Validando y enviando paquetes',
                         entradas_individuales='Validando compras individuales',ventas_garantizadas='Validando ventas individuales')
        def revision():
            nonlocal segundos_supervision
            inicio_revision = time.monotonic()
            api_revision=LecturasRevision(api)
            retiradas=[]
            if enviar and cfg.get('freno_riesgo_activo'):
                motivo_freno=persistir_freno_diario(api_revision,cfg)
                if motivo_freno:
                    estado['freno_diario']=motivo_freno
            if enviar and cfg.get('freno_riesgo_activo') and PAUSA.exists():
                from pausa_aperturas import retirar_aperturas_propias
                retiradas=retirar_aperturas_propias(api_revision,registro)
            bot.seguimiento(api_revision,registro,permitir_cancelar=False)
            paquetes=butterfly.supervisar(api_revision,registro,cfg,feed,enviar,bot.STOP.exists())
            bot.guardar_json(monitor_dir/'estado_butterfly.json',{'fecha':bot.ahora(),'cuenta':account,'resultados':paquetes})
            resultados = supervisar(api_revision,registro,cfg,feed,bot.ahora(),enviar and not bot.STOP.exists())
            ventas=ventas_garantizadas.supervisar(api_revision,registro,cfg,feed,enviar and not bot.STOP.exists())
            resultados.extend(ventas)
            resultados.extend(retiradas)
            bot.guardar_json(monitor_dir/'estado_ventas_garantizadas.json',{'fecha':bot.ahora(),'cuenta':account,'resultados':ventas})
            if modelos_actualizados and cfg.get('cobertura_delta') and not bot.STOP.exists():
                cobertura_resultados=cobertura.revisar(api_revision,registro,cfg,enviar and cfg.get('enviar_cobertura',False))
                bot.guardar_json(monitor_dir/'estado_cobertura.json',{'fecha':bot.ahora(),'resultados':cobertura_resultados})
            bot.guardar_json(monitor_dir/'estado_api.json',{'fecha':bot.ahora(),'cuenta':account,
                                                          'enviar':enviar,'resultados':resultados})
            bot.guardar_json(monitor_dir/'estado_proceso.json',dict(fecha=bot.ahora(),cuenta=account,
                monitor_activo=True,motivo='ultimo_latido',enviar=enviar,modo=modo,
                aperturas_habilitadas=modo=='paper' and not (cfg.get('freno_riesgo_activo') and PAUSA.exists())))
            segundos_supervision += time.monotonic() - inicio_revision
            return resultados
        def esperar_hasta(fin):
            while time.monotonic()<fin and not bot.STOP.exists():
                time.sleep(min(5,max(0,fin-time.monotonic())))
                # El ciclo siguiente revisa de inmediato al vencer el plazo.
                if time.monotonic()<fin and not bot.STOP.exists():
                    revision()
        def paso_ciclo(etapa, destino, funcion, *args, revisar=None):
            nonlocal inicio_etapa, ultimo_aviso
            inicio = time.monotonic()
            inicio_etapa = ultimo_aviso = inicio
            estado.update(etapa_actual=etapa,en_proceso=True,segundos_etapa=0.)
            bot.guardar_json(BASE/'estado_api.json',estado)
            if cfg.get('salida_simple'):
                print(etiquetas.get(etapa,etapa)+'...',file=consola,flush=True)
            completo=False
            metricas=getattr(api,'metricas_consultas',{})
            consultas_iniciales=metricas.get('total',0) if isinstance(metricas,dict) else 0
            try:
                resultado=paso(cfg,destino,funcion,*args,revisar=revisar)
                completo=True
                return resultado
            finally:
                tiempos = estado['tiempos_segundos']
                tiempos[etapa] = tiempos.get(etapa,0.) + time.monotonic() - inicio
                estado.update(segundos_etapa=round(time.monotonic()-inicio,1),
                              etapa_completada=completo)
                metricas=getattr(api,'metricas_consultas',{})
                consultas_etapa=(metricas.get('total',0)-consultas_iniciales) if isinstance(metricas,dict) else 0
                estado.setdefault('consultas_por_etapa',{})[etapa]=estado.get('consultas_por_etapa',{}).get(etapa,0)+consultas_etapa
                bot.guardar_json(BASE/'estado_api.json',estado)
                if cfg.get('salida_simple'):
                    print(etiquetas.get(etapa,etapa)+(' completado' if completo else ' interrumpido')+
                          f' ({time.monotonic()-inicio:.1f}s; {consultas_etapa} consultas).',file=consola,flush=True)
        def terminar_ciclo(estado, inicio, destino=None):
            duracion = time.monotonic() - inicio
            estado.update(en_proceso=False,etapa_actual='ciclo_completado')
            estado['ejecucion_paquetes']=resumen_ejecucion_paquetes(registro,bot.ahora().date().isoformat())
            estado['rendimiento'].update(
                duracion_trabajo_segundos=round(duracion,3),
                exceso_intervalo_segundos=round(max(0.,duracion-intervalo),3),
                espera_programada_segundos=round(max(0.,intervalo-duracion),3),
                supervision_segundos=round(segundos_supervision,3))
            estado['tiempos_segundos']={k:round(v,3) for k,v in estado['tiempos_segundos'].items()}
            if destino is not None:
                bot.guardar_json(destino/'resultado.json',estado)
            bot.guardar_json(BASE/'estado_api.json',estado)
            if cfg.get('salida_simple'):
                print(f'Tiempo de trabajo: {duracion:.1f}s | intervalo objetivo entre inicios: {intervalo}s'
                      f' | exceso: {max(0.,duracion-intervalo):.1f}s.',flush=True)
        from supervision_ciclo import RevisorPeriodico, ErrorSupervision
        revisar_analisis = RevisorPeriodico(revision, cfg.get('intervalo_supervision_analisis',5))
        def revisar_trabajo():
            nonlocal ultimo_aviso
            ahora=time.monotonic()
            if ahora-ultimo_aviso>=10:
                estado['segundos_etapa']=round(ahora-inicio_etapa,1)
                bot.guardar_json(BASE/'estado_api.json',estado)
                if destino is not None:
                    bot.guardar_json(destino/'resultado.json',estado)
                if cfg.get('salida_simple'):
                    print('Sigue en curso: '+etiquetas.get(estado.get('etapa_actual'), 'analisis')+
                          f' ({ahora-inicio_etapa:.0f}s).',file=consola,flush=True)
                ultimo_aviso=ahora
            revisar_analisis()
        try:
            for ciclo in (itertools.count() if continuo else range(ciclos)):
                inicio_ciclo=time.monotonic()
                hay_otro=continuo or ciclo+1<ciclos
                segundos_supervision=0.
                carpeta=destino=None
                senales=[]
                args.riesgo_reservado_preview_usd=Decimal(0)
                args.riesgo_reservado_ticker_preview_usd={}
                # Stops/fills siguen activos; la cobertura exige datos de este ciclo.
                modelos_actualizados = False
                if cfg.get('cobertura_delta'): cobertura.guardar_modelos(registro, [])
                estado={'fecha':bot.ahora(),'cuenta':account,'enviar':enviar,'ciclo':ciclo+1,'modo':modo,
                        'modelo_precio':cfg.get('modelo_precio','bs')}
                aperturas_habilitadas=modo=='paper' and not (cfg.get('freno_riesgo_activo') and PAUSA.exists())
                estado['aperturas_habilitadas']=aperturas_habilitadas
                if not aperturas_habilitadas:
                    estado['motivo_pausa_aperturas']='Modo monitoreo' if modo=='monitoreo' else 'PAUSAR_ENTRADAS activo; las salidas siguen supervisadas'
                estado['tiempos_segundos']={}
                estado['rendimiento']=dict(intervalo_objetivo_segundos=intervalo,
                    intervalo_real_segundos=None if inicio_anterior is None else round(inicio_ciclo-inicio_anterior,3))
                inicio_anterior=inicio_ciclo
                estado['riesgo']=paso_ciclo('supervision',None,revision)
                if cfg.get('freno_riesgo_activo') and PAUSA.exists():
                    aperturas_habilitadas=False
                    estado.update(aperturas_habilitadas=False,
                                  motivo_pausa_aperturas='PAUSAR_ENTRADAS activo; las salidas siguen supervisadas')
                if bot.STOP.exists():
                    print('Detencion solicitada mediante 08_Paper_trading/DETENER_PAPER.')
                    break
                clock=api.request('/v2/clock')
                if clock.get('next_close'):cfg['cierre_sesion']=clock['next_close']
                if modo in ('paper','monitoreo') and clock['is_open']:
                    destino=BASE/'corridas_api'/bot.ahora().strftime('%Y%m%dT%H%M%S_%fZ')
                    carpeta = destino
                    if cfg.get('salida_simple'):
                        destino = carpeta / 'detalle'
                        print(f'Ciclo {ciclo+1}: descargando datos y recalibrando...', flush=True)
                    destino.mkdir(parents=True)
                    try:
                        if descargar:
                            rows=paso_ciclo('descarga',destino,descargar,api,cfg,feed,destino,revisar=revisar_trabajo)
                        else:
                            inicio_descarga=time.monotonic()
                            rows=bot.descargar(api,cfg['tickers'],feed,destino,con_volumen=True,config=cfg)
                            estado['tiempos_segundos']['descarga']=time.monotonic()-inicio_descarga
                    except (ConnectionError,TimeoutError,ValueError,OSError) as exc:
                        if not cfg.get('continuar_si_falla_datos'):
                            raise
                        estado.update(error_datos=str(exc),entradas_bloqueadas=True,modelos_actualizados=False)
                        terminar_ciclo(estado,inicio_ciclo,destino)
                        print(f'Datos no disponibles: {exc}. Entradas y hedge bloqueados; se conservan revisiones de stops.',flush=True)
                        if hay_otro: esperar_hasta(inicio_ciclo+intervalo)
                        continue
                    # El callback actualiza vencimiento y rutas de la captura/tasa.
                    cfg.pop('diagnostico_paquetes_bs',None)
                    cfg.pop('diagnostico_inconsistencias',None)
                    cfg.pop('diagnostico_paquetes_payoff',None)
                    bot.guardar_json(destino/'parametros.json',{'modelo':cfg,'enviar':enviar,
                                      'presupuesto':presupuesto,'max_trades':max_trades,'contratos':contratos,'feed':feed})
                    estado['butterflies']=[]
                    bot.guardar_json(destino/'resultado.json',estado)
                    senales=[]
                    if estrategia in ('modelo_cubierto','mixta') or cfg.get('butterfly_modelo_bs'):
                        try:
                            if recalibrar:
                                senales=paso_ciclo('calibracion',destino,recalibrar,rows,cfg,destino,revisar=revisar_trabajo)
                            else:
                                inicio_calibracion=time.monotonic()
                                senales=bot.recalibrar(rows,cfg['tickers'],destino,args.configuracion)
                                estado['tiempos_segundos']['calibracion']=time.monotonic()-inicio_calibracion
                        except Exception as exc:
                            if isinstance(exc,ErrorSupervision):raise
                            estado['error_calibracion']=str(exc)
                            # No perder la supervision del paquete por una falla del modelo.
                            senales=[]
                    estado['entradas_revisadas']=paso_ciclo('pendientes',destino,bot.reevaluar_pendientes,api,registro,senales,args) if modo=='paper' else []
                    if cfg.get('cobertura_delta'): cobertura.guardar_modelos(registro,senales)
                    modelos_actualizados = bool(senales)
                    estado['modelos_actualizados']=modelos_actualizados
                    estado['riesgo']=paso_ciclo('supervision',destino,revision)
                    estado['decisiones']=[]
                    if aperturas_habilitadas and estrategia in ('modelo_cubierto','mixta'):
                        reserva,ocupados,n_bf=butterfly.reserva_y_contratos(registro)
                        reserva_preview=Decimal(0)
                        propias=[f for f in senales if f.get('lado')=='COMPRAR' and f.get('contrato') not in ocupados]
                        args_modelo=SimpleNamespace(**vars(args))
                        args_modelo.reserva_preview_usd=reserva_preview
                        args_modelo.presupuesto=None if args.presupuesto is None else max(Decimal(0),args.presupuesto-reserva)
                        args_modelo.max_ordenes=None if args.max_ordenes is None else max(0,args.max_ordenes-n_bf)
                        try:
                            estado['decisiones']=paso_ciclo('entradas_individuales',destino,bot.enviar_candidatas,api,registro,propias,args_modelo)
                            args.riesgo_reservado_preview_usd=getattr(args_modelo,'riesgo_reservado_preview_usd',Decimal(0))
                            args.riesgo_reservado_ticker_preview_usd=getattr(args_modelo,'riesgo_reservado_ticker_preview_usd',{})
                        except ValueError as exc:
                            estado['decisiones']=[{'estado':'modelo_bloqueado','motivo':str(exc)}]
                    if aperturas_habilitadas and estrategia in ('modelo_cubierto','mixta') and cfg.get('ventas_garantizadas'):
                        # Las ventas simples siguen a las compras; reconsultar fondos y ordenes.
                        args_ventas=SimpleNamespace(**vars(args))
                        if not enviar:
                            # No atribuirse garantias consumidas por propuestas virtuales previas.
                            propuestas=estado.get('butterflies',[])+estado.get('decisiones',[])
                            if any(d.get('estado')=='vista_previa' for d in propuestas):
                                estado['ventas_garantizadas']=[{'estado':'omitida','motivo':'Vista previa: garantias reservadas por propuestas de compras'}]
                            else:
                                estado['ventas_garantizadas']=paso_ciclo('ventas_garantizadas',destino,ventas_garantizadas.enviar,api,registro,senales,args_ventas)
                        else:
                            estado['ventas_garantizadas']=paso_ciclo('ventas_garantizadas',destino,ventas_garantizadas.enviar,api,registro,senales,args_ventas)
                        estado['decisiones'].extend(estado['ventas_garantizadas'])
                        args.riesgo_reservado_preview_usd=getattr(args_ventas,'riesgo_reservado_preview_usd',args.riesgo_reservado_preview_usd)
                        args.riesgo_reservado_ticker_preview_usd=getattr(args_ventas,'riesgo_reservado_ticker_preview_usd',args.riesgo_reservado_ticker_preview_usd)
                    # Las busquedas y aperturas multileg se realizan despues de las simples.
                    buscar_arbitraje=(aperturas_habilitadas
                                      and ((cfg.get('butterfly_habilitada') and cfg.get('butterfly_arbitraje',not cfg.get('butterfly_modelo_bs')))
                                           or cfg.get('verticales_arbitraje'))
                                      and estrategia in ('butterfly','mixta'))
                    candidatas_arbitraje=paso_ciclo('deteccion_payoff',destino,butterfly.detectar,rows,cfg,revisar=revisar_trabajo) if buscar_arbitraje else []
                    bot.guardar_json(destino/'butterflies_arbitraje.json',candidatas_arbitraje)
                    bot.guardar_json(destino/'inconsistencias_precio.json',candidatas_arbitraje)
                    estado['busqueda_butterfly_arbitraje']=bool(buscar_arbitraje)
                    estado['butterflies_arbitraje_detectadas']=len(candidatas_arbitraje)
                    estado['busqueda_inconsistencias']=cfg.get('diagnostico_paquetes_payoff',{})
                    estado['paquetes_revisados']=paso_ciclo('pendientes',destino,butterfly.reevaluar_pendientes,api,registro,senales,cfg,feed,enviar,bot.STOP.exists()) if modo=='paper' else []
                    candidatas=list(candidatas_arbitraje)
                    candidatas_bs=[]
                    if aperturas_habilitadas and cfg.get('butterfly_modelo_bs') and (cfg.get('butterfly_habilitada') or cfg.get('ventas_cubiertas')):
                        candidatas_bs=paso_ciclo('deteccion_bs',destino,butterfly.detectar_bs,rows,senales,cfg,revisar=revisar_trabajo)
                        bot.guardar_json(destino/'paquetes_bs.json',candidatas_bs)
                        bot.guardar_json(destino/'paquetes_modelo.json',candidatas_bs)
                        estado['paquetes_detectados']=len(candidatas_bs)
                        estado['busqueda_paquetes']=cfg.get('diagnostico_paquetes_bs',{})
                        candidatas.extend(candidatas_bs)
                    from estrategias_paper import resumen_busquedas
                    estado['busquedas']=resumen_busquedas(senales,candidatas_arbitraje,candidatas_bs,cfg,modo=modo,estrategia=estrategia)
                    estado['supervisiones_durante_analisis']=revisar_analisis.revisiones
                    # Una sola apertura comparte reservas y contratos ocupados entre ambas busquedas,
                    # incluso en vista previa. Las candidatas por payoff no exigen calibracion B&S.
                    if aperturas_habilitadas:
                        # Los paquetes usan el saldo restante despues de las ordenes simples.
                        cfg_apertura=dict(cfg)
                        cfg_apertura['riesgo_reservado_preview_usd']=str(args.riesgo_reservado_preview_usd)
                        cfg_apertura['riesgo_reservado_ticker_preview_usd']=args.riesgo_reservado_ticker_preview_usd
                        if not enviar:
                            propuestas=[d for d in estado['decisiones'] if d.get('estado')=='vista_previa']
                            cfg_apertura['reserva_individual_preview_usd']=str(sum((
                                Decimal(str(d.get('garantia_reservada_usd') or d.get('prima_maxima') or 0))
                                for d in propuestas),Decimal(0)))
                            cfg_apertura['simbolos_individual_preview']=[
                                d['orden']['symbol'] for d in propuestas if (d.get('orden') or {}).get('symbol')]
                            cfg_apertura['operaciones_individual_preview']=len(propuestas)
                        estado['butterflies']=paso_ciclo('entradas_paquetes',destino,butterfly.abrir,api,registro,candidatas,cfg_apertura,feed,presupuesto,max_trades,enviar,bot.STOP.exists(),revisar=revisar_trabajo)
                elif not clock['is_open']:
                    print('Mercado cerrado. No se abren ni cierran posiciones.')
                    estado['proxima_apertura']=clock.get('next_open')
                else:
                    print(f'Monitoreo {ciclo+1}: {len(estado["riesgo"])} resultados.')
                terminar_ciclo(estado,inicio_ciclo,destino)
                if carpeta is not None and cfg.get('salida_simple'):
                    from salidas import resumen_paper
                    lineas = resumen_paper(carpeta, estado, senales)
                    print('\n'.join(lineas), flush=True)
                    print('Resumen: Resultados/paper.txt', flush=True)
                if hay_otro:
                    if cfg.get('salida_simple'):
                        restante=max(0.,inicio_ciclo+intervalo-time.monotonic())
                        print(f'Proximo analisis en {restante:.1f}s; seguimiento de posiciones cada 5s.',flush=True)
                    # Cada inicio define su propio plazo: no acumular ciclos atrasados.
                    esperar_hasta(inicio_ciclo+intervalo)
                elif enviar and destino is not None:
                    # Un ciclo finito conserva la vigilancia final solicitada.
                    fin_seguimiento=time.monotonic()+args.seguimiento_segundos
                    if args.seguimiento_segundos>0 and not bot.STOP.exists():
                        revision()
                    esperar_hasta(fin_seguimiento)
            print('Corrida terminada. El monitor no sigue activo al terminar el proceso.')
        except Exception as exc:
            bot.guardar_json(BASE/'estado_api.json',{'fecha':bot.ahora(),'error':str(exc),'cuenta':account})
            raise
        finally:
            bot.guardar_json(monitor_dir/'estado_proceso.json',dict(fecha=bot.ahora(),cuenta=account,
                monitor_activo=False,motivo='proceso_finalizado',enviar=enviar))
            registro.db.close()
