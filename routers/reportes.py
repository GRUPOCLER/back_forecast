from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from models import Usuario
from auth import lectura, canales_de
from services import reportes, margen, forecast

router = APIRouter()


@router.get("/resumen")
async def resumen(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await reportes.resumen(db, canales_de(u))


@router.get("/precision")
async def precision(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await reportes.precision(db, canales_de(u))


@router.get("/inventario")
async def inventario(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await reportes.inventario(db)


@router.get("/perdidas")
async def perdidas(meses: int = 6, db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await reportes.perdidas(db, max(1, min(24, meses)), canales_de(u))


@router.get("/abc-xyz")
async def abc_xyz(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await reportes.abc_xyz(db)


@router.get("/margen")
async def margen_rotacion(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    req = await forecast.requerimiento(db)
    return await margen.reporte(db, {f["sku"]: f["semaforo"] for f in req["filas"]})
