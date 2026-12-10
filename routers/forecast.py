from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from models import ForecastCorrida, ForecastValor, Producto, Usuario
from sqlalchemy import func
from auth import planeacion, lectura, bitacora, canales_de, puede_canal
from services import forecast
from services.util import sumar_meses, ultimo_mes_cerrado

router = APIRouter()


@router.post("/correr")
async def correr(db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    r = await forecast.correr(db, u.usuario)
    if not r["series"]:
        raise HTTPException(400, "No hay ventas cargadas para pronosticar. Sincroniza Odoo o sube los archivos primero.")
    await bitacora(db, u.usuario, "forecast", str(r))
    return r


@router.get("/corridas")
async def corridas(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return [{"id": c.id, "fecha": c.fecha.isoformat() if c.fecha else None, "usuario": c.usuario, "ultimo_mes_cerrado": c.ultimo_mes_cerrado,
             "series": c.series, "vigente": c.vigente, "oficial": bool(c.oficial)} for c in (await db.execute(select(ForecastCorrida).order_by(ForecastCorrida.id.desc()).limit(24))).scalars()]


@router.post("/corridas/{cid}/oficial")
async def marcar_oficial(cid: int, db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    """Solo puede haber un forecast oficial por mes: el que se usa para medir la precision."""
    from sqlalchemy import update
    c = (await db.execute(select(ForecastCorrida).where(ForecastCorrida.id == cid))).scalar_one_or_none()
    if not c:
        raise HTTPException(404, "Corrida no encontrada.")
    await db.execute(update(ForecastCorrida).where(ForecastCorrida.ultimo_mes_cerrado == c.ultimo_mes_cerrado).values(oficial=False))
    c.oficial = True
    await db.commit()
    await bitacora(db, u.usuario, "forecast_oficial", f"corrida {cid} (historia hasta {c.ultimo_mes_cerrado})")
    return {"ok": True}


@router.get("/plan")
async def plan(sku: str = "", canal: str = "", texto: str = "", desde: str = "", hasta: str = "", db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    if canal and not puede_canal(u, canal):
        raise HTTPException(403, "No tienes acceso a ese canal.")
    desde = desde or sumar_meses(ultimo_mes_cerrado(), 1)
    hasta = hasta or sumar_meses(desde, 11)
    return await forecast.plan(db, sku=sku or None, canal=canal or None, canales=canales_de(u), desde=desde, hasta=hasta, texto=texto or None)


@router.get("/serie")
async def serie(sku: str, canal: str = "", db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    """Historia mensual (24 meses) + plan para un SKU, de un canal o de todos los permitidos."""
    if canal and not puede_canal(u, canal):
        raise HTTPException(403, "No tienes acceso a ese canal.")
    periodos, series, _ = await forecast.historia(db, meses=forecast.MESES_HISTORIA, sku=sku, canal=canal or None)
    permitidos = canales_de(u)
    hist = [0.0] * len(periodos)
    for (s, c), y in series.items():
        if permitidos is None or c in permitidos:
            hist = [a + b for a, b in zip(hist, y)]
    p = await forecast.plan(db, sku=sku, canal=canal or None, canales=permitidos, desde=sumar_meses(ultimo_mes_cerrado(), 1))
    fut = {}
    for f in p["filas"]:
        x = fut.setdefault(f["periodo"], {"periodo": f["periodo"], "p10": 0, "p50": 0, "p90": 0, "plan": 0})
        for k in ("p10", "p50", "p90", "plan"):
            x[k] += f[k] or 0
    explicacion = forecast.explicar(hist, int(periodos[0][5:7]) - 1, periodos) if periodos else None
    return {"sku": sku, "canal": canal or None, "historia": [{"periodo": a, "demanda": b} for a, b in list(zip(periodos, hist))[-24:]],
            "plan": sorted(fut.values(), key=lambda x: x["periodo"]), "metodo": p["filas"][0]["metodo"] if p["filas"] else None,
            "explicacion": explicacion}


@router.get("/compras")
async def compras(sku: str = "", texto: str = "", solo_alertas: bool = False, solo_estrellas: bool = False, factor: float = 1.0, canal_factor: str = "",
                  db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    if not 0 <= factor <= 5:
        raise HTTPException(400, "El factor de simulación debe estar entre 0 y 5.")
    return await forecast.requerimiento(db, sku=sku or None, factor=factor, canal_factor=canal_factor or None, solo_alertas=solo_alertas, texto=texto or None, solo_estrellas=solo_estrellas)


@router.get("/series")
async def series(texto: str = "", canal: str = "", abc: str = "", pagina: int = 1, por_pagina: int = 50, orden: str = "sku",
                 db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    """Plan paginado por serie (SKU x canal) con los 12 meses en columnas. Busca por SKU o descripcion."""
    if canal and not puede_canal(u, canal):
        raise HTTPException(403, "No tienes acceso a ese canal.")
    c = await forecast.corrida_vigente(db)
    if not c:
        return {"corrida": None, "periodos": [], "total": 0, "series": []}
    FV = ForecastValor
    q = select(FV.sku, FV.canal, func.sum(FV.p50).label("tot")).where(FV.corrida_id == c.id)
    permitidos = canales_de(u)
    if permitidos is not None:
        q = q.where(FV.canal.in_(list(permitidos)))
    if canal:
        q = q.where(FV.canal == canal)
    if abc in ("A", "B", "C"):
        q = q.where(FV.clase_abc == abc)
    if texto.strip():
        t = f"%{texto.strip()}%"
        q = q.where(FV.sku.ilike(t) | FV.sku.in_(select(Producto.sku).where(Producto.descripcion.ilike(t))))
    q = q.group_by(FV.sku, FV.canal)
    total = (await db.execute(select(func.count()).select_from(q.subquery()))).scalar()
    q = q.order_by(func.sum(FV.p50).desc(), FV.sku) if orden == "volumen" else q.order_by(FV.sku, FV.canal)
    por_pagina = max(10, min(200, por_pagina))
    claves = [(s_, c_) for s_, c_, _ in (await db.execute(q.offset((max(1, pagina) - 1) * por_pagina).limit(por_pagina))).all()]
    desde = sumar_meses(c.ultimo_mes_cerrado, 1)
    hasta = sumar_meses(desde, 11)
    skus = list({k[0] for k in claves})
    set_claves = set(claves)
    filas = (await forecast.plan(db, canales=permitidos, desde=desde, hasta=hasta, skus=skus, limite=100000))["filas"] if skus else []
    desc = {p.sku: p.descripcion for p in (await db.execute(select(Producto).where(Producto.sku.in_(skus)))).scalars()} if skus else {}
    por = {}
    for f in filas:
        k = (f["sku"], f["canal"])
        if k not in set_claves:
            continue
        x = por.setdefault(k, {"sku": f["sku"], "canal": f["canal"], "descripcion": desc.get(f["sku"], ""), "metodo": f["metodo"], "error_prueba": f["error_prueba"],
                               "abc": f["abc"], "xyz": f["xyz"], "meses": {}, "total": 0.0, "pendientes": 0})
        x["meses"][f["periodo"]] = {"plan": f["plan"], "p10": f["p10"], "p50": f["p50"], "p90": f["p90"], "ajustado": f["ajustado"], "pendiente": f["ajuste_pendiente"]}
        x["total"] += f["plan"] or 0
        if f["ajuste_pendiente"] is not None:
            x["pendientes"] += 1
    return {"corrida": {"id": c.id, "fecha": c.fecha.isoformat() if c.fecha else None, "ultimo_mes_cerrado": c.ultimo_mes_cerrado},
            "periodos": [sumar_meses(desde, k) for k in range(12)], "total": total, "pagina": pagina, "por_pagina": por_pagina,
            "series": [por[k] for k in claves if k in por]}

