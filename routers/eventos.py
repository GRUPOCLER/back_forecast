"""Politica 12 (eventos extraordinarios avisados por los canales) y ventas atipicas detectadas por el sistema."""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from models import Evento, Atipica, Usuario
from auth import propone, planeacion, lectura, bitacora, puede_canal, canales_de
from services import forecast
from services.util import fecha

router = APIRouter()
TIPOS = ("licitacion", "full", "gobierno", "extraordinaria", "otro")
CLASES = {"evento_unico": "topar", "error": "topar", "promocion": "conservar", "tendencia": "conservar"}


def ser_e(e: Evento) -> dict:
    return {"id": e.id, "tipo": e.tipo, "canal": e.canal, "sku": e.sku, "cantidad": e.cantidad, "probabilidad": e.probabilidad,
            "fecha_estimada": e.fecha_estimada.isoformat() if e.fecha_estimada else None, "motivo": e.motivo, "estado": e.estado,
            "creado_por": e.creado_por, "creado_en": e.creado_en.isoformat() if e.creado_en else None}


@router.post("")
async def crear(body: dict, db: AsyncSession = Depends(get_db), u: Usuario = Depends(propone)):
    tipo, canal, sku = body.get("tipo"), str(body.get("canal", "")).strip(), str(body.get("sku", "")).strip().upper()
    try:
        cantidad = float(body.get("cantidad"))
        prob = int(body.get("probabilidad") or 100)
    except (TypeError, ValueError):
        raise HTTPException(400, "Cantidad y probabilidad deben ser números.")
    if tipo not in TIPOS or not canal or not sku or cantidad <= 0 or not 0 < prob <= 100:
        raise HTTPException(400, "Tipo, canal, SKU, cantidad mayor a cero y probabilidad (1 a 100) son obligatorios.")
    if not puede_canal(u, canal):
        raise HTTPException(403, "No tienes acceso a ese canal.")
    e = Evento(tipo=tipo, canal=canal, sku=sku, cantidad=cantidad, probabilidad=prob, fecha_estimada=fecha(body.get("fecha_estimada")),
               motivo=str(body.get("motivo") or "")[:2000], creado_por=u.usuario)
    db.add(e)
    await db.commit()
    await bitacora(db, u.usuario, "evento", f"{tipo} {canal} {sku} {cantidad} ({prob} %)")
    return ser_e(e)


@router.get("")
async def listar(estado: str = "abierto", db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    q = select(Evento)
    if estado:
        q = q.where(Evento.estado == estado)
    permitidos = canales_de(u)
    if permitidos is not None:
        q = q.where(Evento.canal.in_(list(permitidos)))
    return [ser_e(e) for e in (await db.execute(q.order_by(Evento.id.desc()).limit(300))).scalars()]


@router.post("/{eid}/cerrar")
async def cerrar(eid: int, db: AsyncSession = Depends(get_db), u: Usuario = Depends(propone)):
    e = (await db.execute(select(Evento).where(Evento.id == eid))).scalar_one_or_none()
    if not e or not puede_canal(u, e.canal):
        raise HTTPException(404, "Evento no encontrado.")
    e.estado = "cerrado"
    await db.commit()
    return ser_e(e)


def ser_a(a: Atipica) -> dict:
    return {"id": a.id, "sku": a.sku, "canal": a.canal, "periodo": a.periodo, "cantidad": a.cantidad, "esperado": a.esperado,
            "umbral": a.umbral, "monto": a.monto, "direccion": a.direccion, "notificada": a.notificada, "estado": a.estado,
            "clasificacion": a.clasificacion, "efecto": a.efecto, "nota": a.nota, "revisado_por": a.revisado_por}


@router.get("/atipicas")
async def atipicas(estado: str = "pendiente", db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    q = select(Atipica)
    if estado:
        q = q.where(Atipica.estado == estado)
    permitidos = canales_de(u)
    if permitidos is not None:
        q = q.where(Atipica.canal.in_(list(permitidos)))
    return [ser_a(a) for a in (await db.execute(q.order_by(Atipica.periodo.desc(), Atipica.monto.desc()).limit(500))).scalars()]


@router.get("/atipicas/{aid}/clientes")
async def atipica_clientes(aid: int, db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    """Quien compro en el mes atipico: principales clientes y su vendedor."""
    from services import clientes
    a = await db.get(Atipica, aid)
    if not a or not puede_canal(u, a.canal):
        raise HTTPException(404, "No encontrada.")
    return await clientes.quien_explica(db, a.sku, a.canal, a.periodo, 5)


@router.post("/atipicas/detectar")
async def detectar(periodo: str = "", db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    return await forecast.detectar_atipicas(db, periodo or None)


@router.post("/atipicas/{aid}/revisar")
async def revisar(aid: int, body: dict, db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    a = (await db.execute(select(Atipica).where(Atipica.id == aid))).scalar_one_or_none()
    if not a:
        raise HTTPException(404, "No encontrada.")
    clase = body.get("clasificacion")
    if clase not in CLASES:
        raise HTTPException(400, "Clasificación inválida: evento_unico, tendencia, promocion o error.")
    nota = str(body.get("nota") or "").strip()
    if len(nota) < 5:
        raise HTTPException(400, "Escribe por qué se clasificó así (queda en la bitácora).")
    a.clasificacion, a.efecto, a.nota = clase, body.get("efecto") or CLASES[clase], nota
    a.estado, a.revisado_por, a.revisado_en = "revisada", u.usuario, datetime.utcnow()
    await db.commit()
    await bitacora(db, u.usuario, "atipica", f"#{a.id} {a.sku}/{a.canal}/{a.periodo}: {clase} ({a.efecto}). {nota}"[:500])
    return ser_a(a)
