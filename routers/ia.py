from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from models import UsoIA, Usuario
from auth import lectura, solo_admin
from services import ia
from services.util import periodo, hoy

router = APIRouter()


@router.get("/estado")
async def estado(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await ia.estado(db)


@router.post("/chat")
async def chat(body: dict, db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    historial = body.get("mensajes") or []
    if not isinstance(historial, list):
        raise HTTPException(400, "Formato inválido.")
    try:
        r = await ia.conversar(db, u, historial, body.get("contexto"))
    except RuntimeError as e:
        raise HTTPException(502, str(e))
    if any(a["herramienta"] == "proponer_ajuste" and a["ok"] for a in r.get("acciones", [])):
        from services import cache
        cache.limpiar()          # el chat no invalida la cache salvo que haya dejado un ajuste en borrador
    return r


@router.get("/uso")
async def uso(db: AsyncSession = Depends(get_db), u: Usuario = Depends(solo_admin)):
    filas = (await db.execute(select(UsoIA.usuario, func.count(), func.sum(UsoIA.costo_usd)).where(UsoIA.periodo == periodo(hoy()))
                              .group_by(UsoIA.usuario))).all()
    return [{"usuario": a, "consultas": n, "costo_mxn": round(float(c or 0) * ia.TIPO_CAMBIO, 2)} for a, n, c in filas]
