"""Motor estadistico (funciones puras, sin base de datos). Serie mensual de demanda -> pronostico con rango.

Por cada serie se prueban varios metodos dejando fuera los ultimos meses (prueba contra meses pasados);
gana el de menor error y se vuelve a ajustar con toda la historia. Metodos:
  promedio_movil, suavizado (SES), tendencia (Holt amortiguado), estacional (SES x indices mensuales),
  holt_winters (tendencia + temporada que se actualizan cada mes; Canela et al., cap. 13),
  repetir_anio (mismo mes del anio anterior), intermitente (TSB, para demanda con muchos meses en cero).
"""
import math
import numpy as np

Z90 = 1.2816


def _ses(y, a):
    nivel = y[0]
    for v in y[1:]:
        nivel = a * v + (1 - a) * nivel
    return nivel


def f_promedio_movil(y, h, n=3):
    return np.full(h, float(np.mean(y[-n:])))


def f_ses(y, h):
    mejor, err = None, math.inf
    for a in (0.1, 0.2, 0.3, 0.5, 0.7):
        nivel, e = y[0], 0.0
        for v in y[1:]:
            e += abs(v - nivel)
            nivel = a * v + (1 - a) * nivel
        if e < err:
            err, mejor = e, nivel
    return np.full(h, float(mejor))


def f_holt(y, h, phi=0.9):
    mejor, err = None, math.inf
    for a in (0.2, 0.4, 0.6):
        for b in (0.05, 0.1, 0.2):
            nivel, tend, e = y[0], (y[min(3, len(y) - 1)] - y[0]) / max(1, min(3, len(y) - 1)), 0.0
            for v in y[1:]:
                pred = nivel + phi * tend
                e += abs(v - pred)
                nuevo = a * v + (1 - a) * pred
                tend = b * (nuevo - nivel) + (1 - b) * phi * tend
                nivel = nuevo
            if e < err:
                err, mejor = e, (nivel, tend)
    nivel, tend = mejor
    out = []
    acum = 0.0
    for k in range(1, h + 1):
        acum += phi ** k
        out.append(nivel + acum * tend)
    return np.maximum(np.array(out), 0)


def _indices(y, mes0):
    """Indices estacionales por mes calendario (promedio del mes / promedio general), suavizados hacia 1."""
    media = np.mean(y) or 1.0
    idx = np.ones(12)
    for m in range(12):
        vals = [y[i] for i in range(len(y)) if (mes0 + i) % 12 == m]
        if vals:
            idx[m] = 0.7 * (np.mean(vals) / media) + 0.3
    return idx / np.mean(idx)


def f_estacional(y, h, mes0=0):
    idx = _indices(y, mes0)
    des = np.array([y[i] / idx[(mes0 + i) % 12] for i in range(len(y))])
    nivel = f_ses(des, 1)[0]
    n = len(y)
    return np.array([nivel * idx[(mes0 + n + k) % 12] for k in range(h)])


def _hw_inicio(y, mes0):
    """Arranque de Holt-Winters con los dos primeros anios: nivel = promedio del 1er anio,
    pendiente = cambio mensual promedio entre anios, factores = venta del mes / promedio de su anio."""
    a1, a2 = np.mean(y[:12]), np.mean(y[12:24])
    nivel, pend = float(a1), float((a2 - a1) / 12)
    fac = np.ones(12)
    for m in range(12):
        vals = [y[i] / (a1 if i < 12 else a2) for i in range(24) if (mes0 + i) % 12 == m and (a1 if i < 12 else a2) > 0]
        if vals:
            fac[m] = float(np.mean(vals))
    fac = np.clip(fac, 0.05, 6.0)
    return nivel, pend, fac / np.mean(fac)


def ajustar_hw(y, mes0, phi=0.9, rejilla=((0.2, 0.05, 0.1), (0.4, 0.15, 0.1), (0.2, 0.05, 0.3), (0.5, 0.1, 0.2))):
    """Holt-Winters multiplicativo con pendiente amortiguada (phi). Prueba una rejilla corta de
    (alfa, beta, gamma) y se queda con la de menor error absoluto un paso adelante.
    Devuelve (nivel, pendiente, factores[12 por mes calendario], parametros) o None."""
    y = np.asarray(y, dtype=float)
    if len(y) < 24:
        return None
    mejor = None
    for a, b, g in rejilla:
        nivel, pend, fac = _hw_inicio(y, mes0)
        fac = fac.copy()
        e = 0.0
        for i in range(12, len(y)):
            m = (mes0 + i) % 12
            pred = max(0.0, (nivel + phi * pend) * fac[m])
            if i >= 24:
                e += abs(y[i] - pred)
            previo = nivel
            base = y[i] / fac[m] if fac[m] > 0 else nivel
            nivel = max(0.0, a * base + (1 - a) * (nivel + phi * pend))
            pend = b * (nivel - previo) + (1 - b) * phi * pend
            if nivel > 0:
                fac[m] = min(6.0, max(0.05, g * (y[i] / nivel) + (1 - g) * fac[m]))
        if mejor is None or e < mejor[0]:
            mejor = (e, nivel, pend, fac / np.mean(fac), (a, b, g))
    return mejor[1], mejor[2], mejor[3], {"alfa": mejor[4][0], "beta": mejor[4][1], "gamma": mejor[4][2], "phi": phi}


def f_holt_winters(y, h, mes0=0, phi=0.9):
    r = ajustar_hw(recortar_picos(y)[0], mes0, phi)
    if r is None:
        return f_estacional(y, h, mes0)
    nivel, pend, fac, _ = r
    n = len(y)
    out, acum = [], 0.0
    for k in range(1, h + 1):
        acum += phi ** k
        out.append((nivel + acum * pend) * fac[(mes0 + n + k - 1) % 12])
    return np.maximum(np.array(out), 0)


def recortar_picos(y, k=4.0):
    """Topa meses extremos (mediana + k x MAD de los meses con venta) para que un pedido unico no se lea
    como temporada. Devuelve (serie topada, indices topados)."""
    y = np.asarray(y, dtype=float)
    nz = y[y > 0]
    if len(nz) < 6:
        return y, []
    med = float(np.median(nz))
    lim = med + k * max(float(np.median(np.abs(nz - med))) * 1.4826, 0.25 * med, 1.0)
    idx = [int(i) for i in np.where(y > lim)[0]]
    return np.minimum(y, lim), idx


def descomponer(y, mes0, h=12, phi=0.9):
    """Explicacion para el usuario: tendencia (nivel sin temporada) x factor del mes = pronostico.
    Con 24 meses o mas usa Holt-Winters; con menos, solo tendencia (factores = 1).
    Los meses extremos se topan antes de leer la temporada y se informan en 'picos' (indice en la serie original)."""
    y = np.asarray([max(0.0, float(v)) for v in y], dtype=float)
    inicio = int(np.argmax(y > 0)) if (y > 0).any() else len(y)
    mes0 = (mes0 + inicio) % 12
    y = y[inicio:]
    n = len(y)
    if n < 4:
        return None
    y, picos = recortar_picos(y)
    picos = [i + inicio for i in picos]
    r = ajustar_hw(y, mes0, phi) if n >= 24 and float(np.mean(y == 0)) < 0.3 else None
    if r:
        nivel, pend, fac, params = r
    else:
        nivel = float(np.mean(y[-6:]))
        pend = float((np.mean(y[-3:]) - np.mean(y[-6:-3])) / 3) if n >= 6 else 0.0
        fac, params = np.ones(12), None
    futuro, acum = [], 0.0
    for k in range(1, h + 1):
        acum += phi ** k
        m = (mes0 + n + k - 1) % 12
        t = max(0.0, nivel + acum * pend)
        futuro.append({"mes": m, "tendencia": round(float(t), 2), "factor": round(float(fac[m]), 3), "resultado": round(float(t) * float(fac[m]), 2)})
    cambio = (pend / nivel) if nivel > 0 else 0.0
    return {"con_temporada": r is not None, "picos": picos, "nivel": round(float(nivel), 2), "pendiente_mensual": round(float(pend), 3),
            "cambio_mensual_pct": round(float(cambio), 4), "factores": [round(float(v), 3) for v in fac],
            "parametros": params, "futuro": futuro}


def f_repetir_anio(y, h, mes0=0):
    n = len(y)
    return np.array([y[n - 12 + (k % 12)] for k in range(h)], dtype=float)


def f_intermitente(y, h, a=0.1, b=0.1):
    """TSB (Teunter-Syntetos-Babai): probabilidad de demanda x tamano medio. Bueno para refacciones de baja rotacion."""
    nz = [v for v in y if v > 0]
    if not nz:
        return np.zeros(h)
    p, z = len(nz) / len(y), float(np.mean(nz))
    for v in y:
        if v > 0:
            p = p + b * (1 - p)
            z = z + a * (v - z)
        else:
            p = (1 - b) * p
    return np.full(h, p * z)


def clasificar_xyz(y):
    y = np.asarray(y, dtype=float)
    m = y.mean()
    if m <= 0:
        return "Z", None
    cv = float(y.std() / m)
    return ("X" if cv < 0.5 else "Y" if cv < 1.0 else "Z"), cv


def candidatos(y, mes0):
    n = len(y)
    ceros = float(np.mean(y == 0))
    c = {"promedio_movil": lambda t, h, m: f_promedio_movil(t, h), "suavizado": lambda t, h, m: f_ses(t, h)}
    if n >= 8:
        c["tendencia"] = lambda t, h, m: f_holt(t, h)
    if n >= 24:
        c["estacional"] = lambda t, h, m: f_estacional(t, h, m)
        c["repetir_anio"] = lambda t, h, m: f_repetir_anio(t, h, m)
        if ceros < 0.3 and float(np.mean(y)) >= 3:      # con muy poca venta la temporada es puro ruido
            c["holt_winters"] = lambda t, h, m: f_holt_winters(t, h, m)
    if ceros >= 0.3:
        c["intermitente"] = lambda t, h, m: f_intermitente(t, h)
    return c


def wape(real, pred):
    real, pred = np.asarray(real, dtype=float), np.asarray(pred, dtype=float)
    s = real.sum()
    return float(np.abs(real - pred).sum() / s) if s > 0 else float(np.abs(real - pred).sum() > 0)


SENCILLEZ = {"promedio_movil": 0, "suavizado": 1, "intermitente": 1, "repetir_anio": 2, "tendencia": 3, "estacional": 4, "holt_winters": 5}
HORIZONTE_PRUEBA = 3      # se evalua que tan bien pronostica los siguientes 3 meses
CORTES = 4                # en hasta 4 momentos distintos del pasado
TOLERANCIA = 0.05         # si un metodo mas sencillo falla a lo mas 5 % mas que el mejor, se prefiere el sencillo


def validar(y, mes0, metodos):
    """Validacion con varios cortes (rolling origin): se 'regresa en el tiempo' a varios meses, se pronostica
    lo que seguia y se compara contra lo que realmente paso. Devuelve {metodo: (wape, errores, reales)}."""
    n = len(y)
    hv = HORIZONTE_PRUEBA
    cortes = [n - hv * k for k in range(1, CORTES + 1) if n - hv * k >= max(6, hv * 2)]
    if not cortes:
        cortes = [max(3, n - max(2, n // 4))]
    out = {}
    for nombre, f in metodos.items():
        errores, reales = [], []
        try:
            for c in cortes:
                h = min(hv, n - c)
                pred = np.maximum(f(y[:c], h, mes0), 0)
                errores.extend((y[c:c + h] - pred).tolist())
                reales.extend(y[c:c + h].tolist())
        except Exception:
            continue
        r = np.asarray(reales)
        e = np.asarray(errores)
        w = float(np.abs(e).sum() / r.sum()) if r.sum() > 0 else float(np.abs(e).sum() > 0)
        out[nombre] = (w, e, r)
    return out


def _elegir(res):
    mejor = min(v[0] for v in res.values())
    aceptables = [k for k, v in res.items() if v[0] <= mejor * (1 + TOLERANCIA) + 0.01]
    return min(aceptables, key=lambda k: (SENCILLEZ.get(k, 9), res[k][0]))


def pronosticar(y, mes0: int, h: int = 12) -> dict:
    """y: demanda mensual (lista, del mas antiguo al mas reciente). mes0: mes calendario (0=enero) del primer dato.
    Devuelve {'metodo', 'p10','p50','p90' (listas de h), 'error_prueba', 'xyz', 'nota', 'cortes'}.
    - El metodo se elige con validacion en varios cortes y, en empate tecnico, gana el mas sencillo.
    - El rango p10-p90 sale de los errores reales observados en esa validacion (no de una formula teorica)."""
    y = np.asarray([max(0.0, float(v)) for v in y], dtype=float)
    inicio = int(np.argmax(y > 0)) if (y > 0).any() else len(y)
    mes0 = (mes0 + inicio) % 12
    y = y[inicio:]
    xyz, _ = clasificar_xyz(y) if len(y) else ("Z", None)
    if len(y) == 0:
        return {"metodo": "sin_historia", "p10": [0.0] * h, "p50": [0.0] * h, "p90": [0.0] * h, "error_prueba": None, "xyz": "Z", "nota": "Sin ventas registradas."}
    if len(y) < 4:
        m = float(np.mean(y))
        return {"metodo": "historia_corta", "p10": [0.0] * h, "p50": [m] * h, "p90": [m * 2] * h, "error_prueba": None, "xyz": xyz,
                "nota": "Menos de 4 meses de historia: se usa el promedio. Revisar con el canal."}
    res = validar(y, mes0, candidatos(y, mes0))
    nombre = _elegir(res)
    err, e, _ = res[nombre]
    f = candidatos(y, mes0)[nombre]
    p50 = np.maximum(f(y, h, mes0), 0)
    # rango a partir de los errores observados; con pocos errores se usa una aproximacion normal
    if len(e) >= 8:
        bajo, alto = float(np.quantile(e, 0.1)), float(np.quantile(e, 0.9))
    else:
        sigma = float(np.sqrt(np.mean(e ** 2))) if len(e) else float(np.std(y))
        bajo, alto = -Z90 * sigma, Z90 * sigma
    bajo, alto = min(bajo, 0.0), max(alto, 0.0)
    # la incertidumbre crece con la distancia: el mes 1 usa el error tal cual; el mes 12 ~1.7 veces
    escala = np.array([math.sqrt(1 + (k) / 4) / math.sqrt(1 + (HORIZONTE_PRUEBA - 1) / 8) for k in range(h)])
    p10 = np.maximum(p50 + bajo * escala, 0)
    p90 = p50 + alto * escala
    return {"metodo": nombre, "p10": [round(float(v), 2) for v in p10], "p50": [round(float(v), 2) for v in p50],
            "p90": [round(float(v), 2) for v in p90], "error_prueba": round(err, 4), "rmse": round(float(np.sqrt(np.mean(e ** 2))), 3) if len(e) else None, "xyz": xyz, "nota": "",
            "cortes": len(e)}


def clasificar_abc(montos: dict) -> dict:
    """montos: {clave: monto 12 meses}. A = 80 % acumulado, B = hasta 95 %, C = resto."""
    total = sum(max(0, v) for v in montos.values()) or 1.0
    out, acum = {}, 0.0
    for k, v in sorted(montos.items(), key=lambda x: -x[1]):
        acum += max(0, v)
        out[k] = "A" if acum / total <= 0.8 or not out else "B" if acum / total <= 0.95 else "C"
    return out


def atipico(historia, valor, k=3.0):
    """Mediana + k * desviacion robusta (MAD). Devuelve (es_alto, es_bajo, esperado, umbral_alto).
    Demanda intermitente (30 % o mas de meses en cero): se compara contra los meses con venta y ademas
    tiene que superar el maximo historico; no se marcan caidas (un mes en cero es normal)."""
    h = np.asarray(historia, dtype=float)
    if len(h) < 6:
        return False, False, None, None
    if float(np.mean(h == 0)) >= 0.3:
        nz = h[h > 0]
        if len(nz) < 3:
            return False, False, None, None
        med = float(np.median(nz))
        escala = max(float(np.median(np.abs(nz - med))) * 1.4826, 0.25 * med, 1.0)
        alto = max(med + k * escala, float(nz.max()))
        return valor > alto, False, float(np.mean(h)), alto
    med = float(np.median(h))
    mad = float(np.median(np.abs(h - med))) * 1.4826
    escala = max(mad, 0.25 * med, 1.0)
    alto = med + k * escala
    bajo = med - k * escala
    return valor > alto, (bajo > 0 and valor < bajo), med, alto
