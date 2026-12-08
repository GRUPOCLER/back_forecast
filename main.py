import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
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
    await _inicial()
    yield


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
