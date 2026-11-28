"""Perfiles locales del circuito exclusivamente PAPER; no cambian permisos Alpaca."""
PERFILES={
    'conservador':dict(umbral_senal=.02,p_be_max=.70,liq_spread_exec=.20,spread_senal=.20,
        paquete_holgura_entrada_ticks=0,usar_ticks_contrato=False,
        liq_prof_exec=5,min_open_interest=100,butterfly_min_open_interest=100,
        oi_obligatorio=True,butterfly_ganancia_min_usd=5.,
        volumen_desconocido_permitido=False,ganancia_min_entrada_usd=None,
        filtros_salida=False,tomar_ganancia_long=False,confirmaciones_stop=1,
        pausa_reentrada_segundos=0,max_edad_quote_entrada=1200,
        reevaluar_pendientes_segundos=90),
    'activo':dict(umbral_senal=.005,p_be_max=.85,liq_spread_exec=.25,spread_senal=.25,
        paquete_holgura_entrada_ticks=0,usar_ticks_contrato=False,
        liq_prof_exec=2,min_open_interest=20,butterfly_min_open_interest=20,
        oi_obligatorio=False,butterfly_ganancia_min_usd=2.,
        volumen_desconocido_permitido=True,ganancia_min_entrada_usd=2.,
        comision_opcion_contrato=.65,max_edad_quote_entrada=60,
        filtros_salida=True,tomar_ganancia_long=True,
        ganancia_min_long_usd=2.,ganancia_min_long_pct=.05,
        confirmaciones_stop=2,max_edad_quote_salida=60,
        reevaluar_pendientes_segundos=30,pausa_reentrada_segundos=60),
}

# Hipótesis inicial de calidad tras la auditoría; no es un óptimo estadístico.
# Los nombres anteriores siguen disponibles para reproducir sus umbrales.
PERFILES['revisado']=dict(PERFILES['activo'],
    umbral_senal=.01,p_be_max=.70,liq_spread_exec=.15,spread_senal=.15,
    liq_prof_exec=5,ganancia_min_entrada_usd=5.,butterfly_ganancia_min_usd=5.,
    paquete_edge_min_usd=5.,paquete_take_profit_usd=5.,ganancia_min_long_pct=0.)

# Hipótesis PAPER orientada a mayor actividad. El replay local reciente no
# encontró planes adicionales al pasar de pBE 80% a 85%; no prueba rentabilidad.
# Explicitar los pisos de paquetes evita heredar los USD 5 del perfil revisado.
PERFILES['operativo']=dict(PERFILES['activo'],p_be_max=.80,
    ganancia_min_long_pct=0.,paquete_edge_min_usd=2.,paquete_take_profit_usd=2.,
    paquete_holgura_entrada_ticks=1,usar_ticks_contrato=True)

# Política de resguardo tras la auditoría; limita riesgo, no acredita alpha.
PERFILES['controlado']=dict(PERFILES['revisado'],p_be_max=.65,
    liq_spread_exec=.10,spread_senal=.10,liq_prof_exec=5,
    oi_obligatorio=True,min_open_interest=100,butterfly_min_open_interest=100,
    volumen_desconocido_permitido=False,pausa_reentrada_segundos=1800,
    max_edad_quote_entrada=30,max_edad_modelo_segundos=60,
    paquete_holgura_entrada_ticks=0,usar_ticks_contrato=True)

# El perfil controlado tambien restaura estos valores al volver desde riesgo.
PERFILES['controlado'].update(
    riesgo_por_trade=.0025,riesgo_total_max=.01,max_contratos=1,
    limite_perdida_diaria_pct=.01,riesgo_max_entrada_pct=.0025,
    riesgo_total_max_pct=.01,riesgo_max_ticker_pct=.005,p_be_max_riesgo=.65,
    butterfly_presupuesto_usd=1000.,butterfly_max_paquetes=1,butterfly_max_abiertas=3,
    presupuesto_paper_usd=1000.,max_trades_paper=3,contratos_paper=1,
    ventas_garantizadas=False,enviar_cobertura=True,usar_presupuesto_completo=False)

# Seleccion explicita para PAPER: mayor tolerancia, con limites finitos.
# Las posiciones heredadas se incluyen en los topes de cartera y por ticker.
# Las opciones individuales asumen delta: no se envia el hedge de acciones.
PERFILES['riesgo']=dict(PERFILES['operativo'],
    p_be_max=.85,p_be_max_riesgo=.85,liq_spread_exec=.20,spread_senal=.20,
    riesgo_por_trade=None,riesgo_total_max=None,max_contratos=None,
    limite_perdida_diaria_pct=.03,riesgo_max_entrada_pct=None,
    riesgo_total_max_pct=None,riesgo_max_ticker_pct=None,
    max_edad_quote_entrada=60,max_edad_modelo_segundos=60,
    butterfly_presupuesto_usd=None,butterfly_max_paquetes=None,butterfly_max_abiertas=None,
    presupuesto_paper_usd=None,max_trades_paper=None,contratos_paper=None,
    usar_presupuesto_completo=True,
    estrategia_paper='mixta',butterfly_habilitada=True,butterfly_arbitraje=True,
    verticales_arbitraje=True,butterfly_modelo_bs=True,ventas_cubiertas=True,
    ventas_garantizadas=True,enviar_cobertura=False,permitir_entradas_modelo=True,
    permitir_entradas_indicative=True)


def aplicar(cfg,nombre):
    if nombre not in PERFILES:raise ValueError('Perfil PAPER desconocido')
    return dict(cfg,**PERFILES[nombre],perfil_paper=nombre)
