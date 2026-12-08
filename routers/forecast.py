from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from models import ForecastCorrida, Usuario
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
             "series": c.series, "vigente": c.vigente} for c in (await db.execute(select(ForecastCorrida).order_by(ForecastCorrida.id.desc()).limit(24))).scalars()]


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
    periodos, series, _ = await forecast.historia(db, meses=24, sku=sku, canal=canal or None)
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
    return {"sku": sku, "canal": canal or None, "historia": [{"periodo": a, "demanda": b} for a, b in zip(periodos, hist)],
            "plan": sorted(fut.values(), key=lambda x: x["periodo"]), "metodo": p["filas"][0]["metodo"] if p["filas"] else None}


@router.get("/compras")
async def compras(sku: str = "", texto: str = "", solo_alertas: bool = False, solo_estrellas: bool = False, factor: float = 1.0, canal_factor: str = "",
                  db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    if not 0 <= factor <= 5:
        raise HTTPException(400, "El factor de simulación debe estar entre 0 y 5.")
    return await forecast.requerimiento(db, sku=sku or None, factor=factor, canal_factor=canal_factor or None, solo_alertas=solo_alertas, texto=texto or None, solo_estrellas=solo_estrellas)
