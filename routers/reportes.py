from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from models import Usuario
from auth import lectura, canales_de
from services import reportes, margen, forecast, cache, clientes

router = APIRouter()


@router.get("/resumen")
async def resumen(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    c = canales_de(u)
    return await cache.memo(("resumen", tuple(sorted(c)) if c else None), lambda: reportes.resumen(db, c))


@router.get("/precision")
async def precision(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    c = canales_de(u)
    return await cache.memo(("precision", tuple(sorted(c)) if c else None), lambda: reportes.precision(db, c))


@router.get("/inventario")
async def inventario(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await cache.memo("inventario", lambda: reportes.inventario(db))


@router.get("/perdidas")
async def perdidas(meses: int = 6, db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await reportes.perdidas(db, max(1, min(24, meses)), canales_de(u))


@router.get("/abc-xyz/productos")
async def abc_xyz_productos(celda: str, db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    """Los productos de una celda de la matriz ABC-XYZ (ej. AX), con ultima venta, demanda, forecast, stock y ultima compra."""
    try:
        return await cache.memo(("abc_productos", celda.upper()), lambda: reportes.abc_xyz_productos(db, celda))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/abc-xyz")
async def abc_xyz(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return await cache.memo("abc", lambda: reportes.abc_xyz(db))


@router.get("/margen")
async def margen_rotacion(canal: str = "", db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    from fastapi import HTTPException
    from auth import puede_canal
    if canal and not puede_canal(u, canal):
        raise HTTPException(403, "No tienes acceso a ese canal.")

    async def calc():
        req = await forecast.requerimiento(db)
        return await margen.reporte(db, {f["sku"]: f["semaforo"] for f in req["filas"]}, canal or None)
    return await cache.memo(("reporte_margen", canal), calc)


@router.get("/clientes-atipicos")
async def clientes_atipicos(meses: int = 3, db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    """Pedidos fuera de lo normal, agrupados por cliente y por vendedor."""
    meses = max(1, min(12, meses))
    c = canales_de(u)
    return await cache.memo(("clientes_atipicos", meses, tuple(sorted(c)) if c else None), lambda: clientes.analizar(db, meses, c))
