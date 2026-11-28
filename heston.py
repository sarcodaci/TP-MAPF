"""Valuacion europea Heston bajo Q y calibracion determinista para Alpaca.

Conserva los nombres y la parametrizacion del archivo original: ``a=kappa*theta``
y ``b=kappa`` bajo la medida neutral al riesgo. ``sigma`` es volatilidad de la
varianza, no la volatilidad BS. Se usa la forma con exp(-d*T) de Little Heston
Trap (Albrecher et al., 2007), evitando los desbordamientos de exp(+d*T).
Referencia: https://www.maths.univ-evry.fr/pages_perso/crepey/Equities/HestonTrap.pdf

La formula es europea; no agrega ejercicio americano ni una prima de alpha.
El original recibido se conserva sin cambios en heston_original.py.
"""
from functools import lru_cache

import numpy as np
from numpy.polynomial.legendre import leggauss
from scipy.optimize import brentq, least_squares
from scipy.stats import norm

PARAMETERS = ('a', 'b', 'sigma', 'rho', 'v0')


def _option(option):
    if option not in ('call', 'put'):
        raise ValueError('Tipo de opcion invalido: usar call o put')


def black_scholes_price(S, K, T, t, r, sigma, option='call', q=0.):
    """BS con dividendos continuos, incluyendo vencimiento y varianza cero."""
    _option(option)
    if not np.isfinite([S, K, T, t, r, sigma, q]).all() or S <= 0 or K <= 0 or T < t or sigma < 0:
        raise ValueError('Parametros BS invalidos')
    tau = T-t
    sd, kd = S*np.exp(-q*tau), K*np.exp(-r*tau)
    if tau == 0 or sigma == 0:
        return float(max(sd-kd, 0) if option == 'call' else max(kd-sd, 0))
    vol = sigma*np.sqrt(tau)
    d1 = (np.log(S/K)+(r-q)*tau)/vol+vol/2
    d2 = d1-vol
    return float(sd*norm.cdf(d1)-kd*norm.cdf(d2) if option == 'call'
                 else kd*norm.cdf(-d2)-sd*norm.cdf(-d1))


def iv_bs(S0, K, r, T, precio, tipo='call', q=0.):
    if not np.isfinite(precio) or precio < 0 or T <= 0:
        raise ValueError('Precio o plazo invalido para invertir IV')
    return brentq(lambda s: black_scholes_price(S0, K, T, 0, r, s, tipo, q)-precio, 1e-4, 3.)


def preparar_datos_bs(datos, S0, r):
    df = datos.copy()
    df['mid'] = (df['bid']+df['ask'])/2
    iv = []
    for _, f in df.iterrows():
        try:
            iv.append(iv_bs(S0, f['strike'], r, f['T'], f['mid'], f['tipo']))
        except ValueError:
            iv.append(np.nan)
    df['iv'] = iv
    df['x'] = df['strike']/S0
    return df.dropna(subset=['iv']).reset_index(drop=True)


def vol_smile_bs(datos, S0, grado=2):
    ajustes = {float(T): np.polyfit(g['x'], g['iv'], min(grado, len(g)-1))
               for T, g in datos.groupby('T')}
    if not ajustes:
        raise ValueError('No hay datos para ajustar smile')
    tiempos = np.array(sorted(ajustes))
    def vol(K, T):
        vols = np.array([np.polyval(ajustes[t], K/S0) for t in tiempos])
        return float(np.interp(T, tiempos, vols))
    return vol


def _parameters(params):
    try:
        p = tuple(float(params[k]) for k in PARAMETERS)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('Se requieren a, b, sigma, rho y v0') from exc
    a, b, sigma, rho, v0 = p
    if not np.isfinite(p).all() or a < 0 or b <= 0 or sigma < 0 or abs(rho) >= 1 or v0 < 0:
        raise ValueError('Parametros Heston invalidos: a,v0,sigma>=0, b>0 y |rho|<1')
    return p


@lru_cache(maxsize=16)
def _quadrature(order):
    if isinstance(order, bool) or int(order) != order or not 32 <= order <= 2048:
        raise ValueError('integration_order debe ser un entero entre 32 y 2048')
    x, w = leggauss(int(order))
    return (x+1)/2, w/2


def _variance_integral(tau, a, b, v0):
    decay = -np.expm1(-b*tau)/b
    return v0*decay+(a/b)*(tau-decay)


def _characteristic(u, tau, a, b, sigma, rho, v0):
    """CF de log(S_T/F), con raiz de parte real no negativa."""
    beta = b-rho*sigma*1j*u
    d = np.sqrt(beta*beta+sigma*sigma*(u*u+1j*u))
    # beta-d se racionaliza para evitar cancelacion para sigma pequena.
    h_over_sigma2 = -(u*u+1j*u)/(beta+d)
    h = sigma*sigma*h_over_sigma2
    g = h/(beta+d)
    em = np.exp(-d*tau)
    logratio = np.log1p(-g*em)-np.log1p(-g)
    C = a*(h_over_sigma2*tau-2*logratio/(sigma*sigma))
    D = h_over_sigma2*(-np.expm1(-d*tau))/(1-g*em)
    return np.exp(C+D*v0)


def heston_prices(S, strikes, tau, r, params, option_types='call', q=0.,
                  integration_order=128, integration_limit=200.):
    """Precios por accion; strikes, tau, q, r y tipos admiten broadcasting.

    Gauss-Legendre vectorizado. El limite aumenta para plazos cortos y baja
    varianza; una integracion mas fina puede pedirse con integration_order.
    No se truncan errores grandes al intervalo de no arbitraje: se rechazan.
    """
    a, b, sigma, rho, v0 = _parameters(params)
    if not np.isfinite(S) or S <= 0 or not np.isfinite(integration_limit) or integration_limit <= 0:
        raise ValueError('Spot o limite de integracion invalido')
    K, ts, rs, qs, types = np.broadcast_arrays(np.asarray(strikes, dtype=float),
        np.asarray(tau, dtype=float), np.asarray(r, dtype=float), np.asarray(q, dtype=float),
        np.asarray(option_types))
    shape = K.shape
    K, ts, rs, qs, types = [x.ravel() for x in (K, ts, rs, qs, types)]
    if not np.isfinite(np.concatenate((K, ts, rs, qs))).all() or np.any(K <= 0) or np.any(ts < 0):
        raise ValueError('Strikes, plazos o tasas invalidos')
    if not np.isin(types, ['call', 'put']).all():
        raise ValueError('Tipo de opcion invalido: usar call o put')
    sd, kd = S*np.exp(-qs*ts), K*np.exp(-rs*ts)
    call = np.maximum(sd-kd, 0.)
    active = ts > 0
    if active.any():
        var = _variance_integral(ts[active], a, b, v0)
        if sigma <= 1e-6:
            v = np.sqrt(np.maximum(var, 1e-300))
            d1 = (np.log(S/K[active])+(rs[active]-qs[active])*ts[active])/v+v/2
            d2 = d1-v
            call[active] = np.where(var > 0, sd[active]*norm.cdf(d1)-kd[active]*norm.cdf(d2), call[active])
        else:
            nodes, weights = _quadrature(integration_order)
            # Una misma CF por vencimiento, en vez de recalcularla por strike.
            for time in np.unique(ts[active]):
                mask = active & (ts == time)
                integrated_var = float(_variance_integral(time, a, b, v0))
                limit = max(float(integration_limit), min(4000., 10/np.sqrt(max(integrated_var, 1e-8))))
                # La cola puede decaer lentamente cuando Feller no se cumple.
                # Verificar ambas medidas evita aceptar un cutoff200 sesgado.
                while limit < 4000.:
                    tail = max(abs(_characteristic(limit, time, a, b, sigma, rho, v0)),
                               abs(_characteristic(limit-1j, time, a, b, sigma, rho, v0)))
                    if tail <= 1e-10:
                        break
                    limit = min(4000., limit*2)
                tail = max(abs(_characteristic(limit, time, a, b, sigma, rho, v0)),
                           abs(_characteristic(limit-1j, time, a, b, sigma, rho, v0)))
                if tail > 1e-7:
                    raise ArithmeticError('Cola Fourier Heston no convergente con el limite de integracion')
                # Paneles limitados mantienen resolucion al aumentar el cutoff;
                # estirar 128 nodos a 4000 produciria aliasing en strikes OTM.
                panels = max(1, int(np.ceil(limit/200.)))
                width = limit/panels
                u = ((np.arange(panels)[:, None]+nodes)*width).ravel()
                w = np.tile(weights*width, panels)
                cf2 = _characteristic(u, time, a, b, sigma, rho, v0)
                cf1 = _characteristic(u-1j, time, a, b, sigma, rho, v0)
                x = np.log(S/K[mask])+(rs[mask]-qs[mask])*time
                phase = np.exp(1j*x[:, None]*u)
                p1 = .5+np.real(phase*cf1/(1j*u))@w/np.pi
                p2 = .5+np.real(phase*cf2/(1j*u))@w/np.pi
                call[mask] = sd[mask]*p1-kd[mask]*p2
    lower, upper = np.maximum(sd-kd, 0.), sd
    tol = max(1e-7, float(S)*1e-6)
    if not np.isfinite(call).all() or np.any(call < lower-tol) or np.any(call > upper+tol):
        raise ArithmeticError('Integracion Heston no finita o fuera de limites; aumentar precision')
    call = np.clip(call, lower, upper)
    prices = np.where(types == 'call', call, call-sd+kd)
    return np.maximum(prices, 0.).reshape(shape)


def heston_price(S, K, T, t, r, a, b, sigma, rho, v0, option='call', q=0., **kwargs):
    return float(heston_prices(S, K, T-t, r, dict(a=a, b=b, sigma=sigma, rho=rho, v0=v0), option, q, **kwargs))


def heston_deltas(S, strikes, tau, r, params, option_types='call', q=0., **kwargs):
    """Delta por accion, parametros Q y q fijos; no recalibra al mover spot."""
    step = float(S)*1e-4
    if not np.isfinite(step) or step <= 0:
        raise ValueError('Spot invalido para delta')
    return (heston_prices(S+step, strikes, tau, r, params, option_types, q, **kwargs)-
            heston_prices(S-step, strikes, tau, r, params, option_types, q, **kwargs))/(2*step)


def heston_delta(S, K, T, t, r, a, b, sigma, rho, v0, option='call', q=0., **kwargs):
    return float(heston_deltas(S, K, T-t, r, dict(a=a, b=b, sigma=sigma, rho=rho, v0=v0), option, q, **kwargs))


def calibrate_heston(market_data, S, t, r, model='heston', q=0., weights=None,
                     max_nfev=100, revisar=None, initial_params=None,
                     integration_order=128, integration_limit=200.):
    """Minimos cuadrados acotados y multistart reproducible, sin estado global.

    market_data contiene (strike, vencimiento T, precio, tipo). weights son
    pesos del error cuadratico (se aplica su raiz al residuo). La devolucion
    conserva exclusivamente los cinco parametros del archivo original.
    La calibracion de cinco parametros requiere al menos seis cotizaciones.
    Una sola madurez no identifica necesariamente todos los parametros.
    ``heston_nandi`` se rechaza: fijar rho=1 no implementa el GARCH de ese modelo.
    """
    if model != 'heston':
        raise ValueError('Solo heston; Heston-Nandi GARCH no se obtiene fijando rho=1')
    rows = list(market_data)
    if len(rows) < 6:
        raise ValueError('Calibracion Heston requiere al menos seis cotizaciones')
    try:
        ks = np.array([x[0] for x in rows], dtype=float)
        taus = np.array([x[1]-t for x in rows], dtype=float)
        prices = np.array([x[2] for x in rows], dtype=float)
        types = np.array([x[3] for x in rows])
    except (TypeError, ValueError, IndexError) as exc:
        raise ValueError('Datos Heston invalidos; usar (K,T,precio,tipo)') from exc
    if (not np.isfinite(np.concatenate((ks, taus, prices))).all() or np.any(ks <= 0)
            or np.any(taus <= 0) or np.any(prices < 0) or not np.isin(types, ['call', 'put']).all()
            or not np.isfinite([S, t, r]).all() or S <= 0):
        raise ValueError('Datos Heston no finitos, tipos o plazos invalidos')
    qs = np.broadcast_to(np.asarray(q, dtype=float), prices.shape)
    if not np.isfinite(qs).all():
        raise ValueError('Dividend yield invalido')
    w = np.ones(len(rows)) if weights is None else np.asarray(weights, dtype=float)
    if w.shape != prices.shape or not np.isfinite(w).all() or np.any(w <= 0):
        raise ValueError('Pesos deben ser positivos y corresponder a cada cotizacion')
    if isinstance(max_nfev, bool) or int(max_nfev) != max_nfev or max_nfev < 1:
        raise ValueError('max_nfev debe ser un entero positivo')
    w = np.sqrt(w/w.mean())
    # Optimizar kappa, theta, xi, rho, v0 mejora la escala frente a a,b.
    lower = np.array([.05, .0001, .005, -.98, .0001])
    upper = np.array([20., 2., 3., .98, 2.])
    ivs = []
    for K, T, price, typ, yield_ in zip(ks, taus, prices, types, qs):
        try:
            ivs.append(iv_bs(S, K, r, T, price, typ, yield_))
        except ValueError:
            pass
    variance = float(np.clip(np.median(ivs)**2 if ivs else .04, .0002, 1.))
    starts = [np.array([2., variance, .4, -.6, variance]),
              np.array([.6, variance, .9, -.2, variance]),
              np.array([5., variance, .15, .2, variance])]
    if initial_params is not None:
        a0, b0, xi0, rho0, v00 = _parameters(initial_params)
        starts.insert(0, np.array([b0, a0/b0, xi0, rho0, v00]))
    def as_dict(x):
        return dict(a=float(x[0]*x[1]), b=float(x[0]), sigma=float(x[2]), rho=float(x[3]), v0=float(x[4]))
    best = None
    def residual(x):
        if revisar is not None:
            revisar()
        try:
            pred = heston_prices(S, ks, taus, r, as_dict(x), types, qs,
                                 integration_order, integration_limit)
            return (pred-prices)*w
        except (ArithmeticError, FloatingPointError):
            return np.full(len(rows), S*10.)
    for start in starts:
        if revisar is not None:
            revisar()
        fit = least_squares(residual, np.clip(start, lower+1e-9, upper-1e-9), bounds=(lower, upper),
                            max_nfev=int(max_nfev), x_scale='jac', ftol=1e-7, xtol=1e-7, gtol=1e-7)
        if np.isfinite(fit.fun).all() and (best is None or fit.cost < best.cost):
            best = fit
        if best is not None and np.sqrt(2*best.cost/len(rows)) < 1e-5:
            break
    if best is None or not np.isfinite(best.x).all() or np.max(np.abs(best.fun)) >= S*9.:
        raise RuntimeError('Calibracion Heston sin solucion numerica finita')
    # Alcanzar max_nfev no transforma el ajuste en una validacion. El adaptador
    # decide confiabilidad usando errores retenidos y precision de integracion.
    return as_dict(best.x)
