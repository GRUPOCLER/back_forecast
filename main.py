import asyncio
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from services import cache
from sqlalchemy import select
from database import Base, engine, AsyncSessionLocal
from models import Usuario, Canal
from auth import hashear
from routers import auth as r_auth, admin, cargas, forecast, ajustes, eventos, perdidas, tablero, ia, reportes

VERSION = "0.1.0"
CANALES_INICIALES = ["Mayoreo", "Telemarketing", "E-commerce", "EFCO", "Surtidora del Pastelero", "Energía y Potencia",
                     "Centroamérica", "Raiker tiendas", "Raiker e-commerce"]


@asynccontextmanager
async def lifespan(app):
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    from services import migraciones
    await migraciones.aplicar(engine)
    await _inicial()
    cache.precalentar(_calentar)
    from services import actualizacion
    actualizacion.configurar(_calentar)
    prog = asyncio.create_task(actualizacion.programador())
    yield
    prog.cancel()


async def _inicial():
    """Administradores desde ADMIN_USUARIOS (recuperacion de acceso) y catalogo de canales de la minuta si esta vacio."""
    lista = [x.strip().lower() for x in os.getenv("ADMIN_USUARIOS", "").split(",") if x.strip()]
    clave = os.getenv("ADMIN_PASSWORD_INICIAL", "")
    async with AsyncSessionLocal() as db:
        for nombre in lista:
            u = (await db.execute(select(Usuario).where(Usuario.usuario == nombre))).scalar_one_or_none()
            if u:
                u.rol, u.activo = "admin", True
            elif len(clave) >= 8:
                db.add(Usuario(usuario=nombre, nombre=nombre, rol="admin", password_hash=hashear(clave), activo=True))
        if not (await db.execute(select(Canal).limit(1))).scalar_one_or_none():
            for i, n in enumerate(CANALES_INICIALES):
                db.add(Canal(nombre=n, orden=i))
        await db.commit()


app = FastAPI(title="CLER Forecast", version=VERSION, lifespan=lifespan)

if os.getenv("CORS_ESTRICTO") == "1":
    origenes = [o.strip().rstrip("/") for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origenes or ["*"], allow_methods=["*"], allow_headers=["*"])
else:
    # Autenticacion por cabecera Authorization (sin cookies): abierto mientras se estabiliza el despliegue.
    app.add_middleware(CORSMiddleware, allow_origin_regex=".*", allow_methods=["*"], allow_headers=["*"])

app.add_middleware(GZipMiddleware, minimum_size=1024)


# escrituras que no cambian datos de negocio: no hace falta tirar la cache ni recalcular el tablero
SIN_INVALIDAR = ("/api/auth/", "/api/ia/chat", "/api/ia/sugerir-proyeccion", "/api/ia/comentar", "/api/cargas/actualizar")


@app.middleware("http")
async def _vaciar_cache(request, call_next):
    """Cualquier escritura exitosa de datos invalida los calculos guardados."""
    r = await call_next(request)
    if request.method not in ("GET", "HEAD", "OPTIONS") and r.status_code < 400 and not request.url.path.startswith(SIN_INVALIDAR):
        cache.limpiar()
        cache.precalentar(_calentar)
    return r


async def _calentar():
    from routers.tablero import _tablero
    from services import reportes, forecast
    async with AsyncSessionLocal() as db:
        await cache.memo(("tablero", None), lambda: _tablero(db, None))      # el tablero ya deja listo el requerimiento y el margen
        await cache.memo(("forecast_general", None), lambda: forecast.vista_general(db, None))
        await cache.memo(("resumen", None), lambda: reportes.resumen(db, None))


app.include_router(r_auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(admin.router, prefix="/api/admin", tags=["admin"])
app.include_router(cargas.router, prefix="/api/cargas", tags=["cargas"])
app.include_router(forecast.router, prefix="/api/forecast", tags=["forecast"])
app.include_router(ajustes.router, prefix="/api/ajustes", tags=["ajustes"])
app.include_router(eventos.router, prefix="/api/eventos", tags=["eventos"])
app.include_router(perdidas.router, prefix="/api/perdidas", tags=["perdidas"])
app.include_router(tablero.router, prefix="/api/tablero", tags=["tablero"])
app.include_router(ia.router, prefix="/api/ia", tags=["ia"])
app.include_router(reportes.router, prefix="/api/reportes", tags=["reportes"])


@app.get("/")
async def raiz():
    return {"sistema": "CLER Forecast", "version": VERSION, "status": "ok"}
