"""Controles de la devolucion docente; sin envio de ordenes."""
import numpy as np
import pandas as pd


def referencia_numerica(S0, F, K, r, sigma, T, N, precio, tipo, americana):
    from ibt_mapf import precio_crr
    n = max(1, int(N))
    bajo = precio_crr(S0, F, K, r, sigma, T, n, tipo, americana)
    fino = precio_crr(S0, F, K, r, sigma, T, 200, tipo, americana)
    if not np.isfinite([bajo, fino, precio]).all():
        raise ValueError('Referencia CRR invalida; senal bloqueada')
    discretizacion = abs(bajo - fino)
    discrepancia = abs(precio - fino)
    # La segunda incluye diferencias de modelo/smile, no solo discretizacion.
    return dict(precio_crr_200=float(fino), error_discretizacion_crr=float(discretizacion),
                discrepancia_modelo_crr=float(discrepancia),
                margen_numerico=float(max(discretizacion, discrepancia)), sigma_referencia=float(sigma))


def clasificar_spreads(df):
    d = df.copy()
    d['moneyness'] = d['strike'] / d['underlying_close']
    d['DTE'] = (pd.to_datetime(d.expiration_date) - pd.to_datetime(d.quote_date)).dt.days
    d['grupo_moneyness'] = pd.cut(d.moneyness, [0, .9, .97, 1.03, 1.1, np.inf]).astype(str)
    d['grupo_DTE'] = pd.cut(d.DTE, [0, 7, 30, 60, 120, np.inf]).astype(str)
    return d


def ajustar_spreads(fotos, fecha_corte):
    """Medianas con fechas estrictamente anteriores al bloque evaluado."""
    d = fotos.copy()
    d = d[pd.to_datetime(d.quote_date) < pd.Timestamp(fecha_corte)]
    d = d.drop_duplicates(['contract_symbol', 'quote_timestamp'])
    d = d[(d.bid > 0) & (d.ask >= d.bid) & (d.underlying_close > 0)]
    d = clasificar_spreads(d)
    d = d[d.DTE > 0]
    d['spread_rel'] = (d.ask - d.bid) / ((d.ask + d.bid) / 2)
    claves = ['option_type', 'grupo_moneyness', 'grupo_DTE']
    tabla = d.groupby(claves).agg(spread_rel_mediano=('spread_rel', 'median'),
        observaciones=('spread_rel', 'size'), dias=('quote_date', 'nunique')).reset_index()
    tabla['fecha_corte_exclusiva'] = str(pd.Timestamp(fecha_corte).date())
    return tabla


def aplicar_costos_estimados(panel, tabla, fecha_inicio):
    """Solo para sensibilidad con precios mid; nunca reemplaza bid/ask observado.

    Devuelve bid/ask ESTIMADOS identificados. El spread queda congelado antes
    del bloque. Sin bucket observado suficiente se rechaza, sin medio tick fijo.
    """
    if tabla.empty or pd.to_datetime(tabla.fecha_corte_exclusiva).max() > pd.Timestamp(fecha_inicio):
        raise ValueError('Costos ausentes o calibrados con informacion posterior al inicio')
    d = clasificar_spreads(panel)
    d = d.merge(tabla, on=['option_type', 'grupo_moneyness', 'grupo_DTE'], how='left', validate='many_to_one')
    if d.spread_rel_mediano.isna().any() or (d.observaciones < 5).any():
        raise ValueError('Bucket de spread sin al menos 5 observaciones anteriores')
    if not np.isfinite(d['mid']).all() or (d['mid'] <= 0).any():
        raise ValueError('Mid invalido')
    d['bid_estimado'] = d['mid'] * (1 - d.spread_rel_mediano / 2)
    d['ask_estimado'] = d['mid'] * (1 + d.spread_rel_mediano / 2)
    d['fuente_costos'] = 'mediana_historica_congelada_no_quote_observada'
    return d
