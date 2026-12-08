"""Administracion: canales, mapeo de canal (equipo/etiqueta de Odoo), equivalencias de SKU, productos, Odoo y bitacora."""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.responses import Response
from sqlalchemy import select, delete, func
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from models import Canal, MapeoCanal, Equivalencia, Producto, Bitacora, Usuario, Venta
from auth import solo_admin, planeacion, lectura, bitacora
from conectores.base import ERPS, SIN_CANAL
from services import odoo
from services.util import norm, leer_hojas, excel

router = APIRouter()


@router.get("/canales")
async def canales(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return [{"id": c.id, "nombre": c.nombre, "orden": c.orden, "activo": c.activo}
            for c in (await db.execute(select(Canal).order_by(Canal.orden, Canal.nombre))).scalars()]


@router.post("/canales")
async def guardar_canal(body: dict, db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    nombre = " ".join(str(body.get("nombre", "")).split())
    if not nombre or nombre.upper() == SIN_CANAL:
        raise HTTPException(400, "Escribe un nombre de canal válido.")
    c = (await db.execute(select(Canal).where(Canal.id == body.get("id")))).scalar_one_or_none() if body.get("id") else None
    if not c:
        if (await db.execute(select(Canal).where(func.upper(Canal.nombre) == nombre.upper()))).scalar_one_or_none():
            raise HTTPException(400, "Ese canal ya existe.")
        c = Canal(nombre=nombre)
        db.add(c)
    c.orden, c.activo = int(body.get("orden") or 0), bool(body.get("activo", True))
    await db.commit()
    await bitacora(db, u.usuario, "canal", nombre)
    return {"id": c.id, "nombre": c.nombre}


@router.get("/mapeo")
async def mapeo(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return [{"id": m.id, "tipo": m.tipo, "valor": m.valor, "canal": m.canal, "prioridad": m.prioridad}
            for m in (await db.execute(select(MapeoCanal).order_by(MapeoCanal.tipo, MapeoCanal.valor))).scalars()]


@router.post("/mapeo")
async def guardar_mapeo(body: dict, db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    tipo, valor, canal = body.get("tipo"), str(body.get("valor", "")).strip(), str(body.get("canal", "")).strip()
    if tipo not in ("equipo", "etiqueta") or not valor or not canal:
        raise HTTPException(400, "Tipo (equipo o etiqueta), valor y canal son obligatorios.")
    if not (await db.execute(select(Canal).where(Canal.nombre == canal))).scalar_one_or_none():
        raise HTTPException(400, "El canal no existe. Créalo primero.")
    m = (await db.execute(select(MapeoCanal).where(MapeoCanal.tipo == tipo, MapeoCanal.valor == valor))).scalar_one_or_none()
    if not m:
        m = MapeoCanal(tipo=tipo, valor=valor, canal=canal)
        db.add(m)
    m.canal, m.prioridad = canal, int(body.get("prioridad") or 0)
    await db.commit()
    await bitacora(db, u.usuario, "mapeo", f"{tipo} {valor} -> {canal}")
    return {"ok": True}


@router.delete("/mapeo/{mid}")
async def borrar_mapeo(mid: int, db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    await db.execute(delete(MapeoCanal).where(MapeoCanal.id == mid))
    await db.commit()
    await bitacora(db, u.usuario, "mapeo_borrado", str(mid))
    return {"ok": True}


@router.get("/odoo/valores")
async def valores_odoo(u: Usuario = Depends(planeacion)):
    """Equipos de venta y etiquetas de cliente que existen en Odoo, para armar el mapeo a canales."""
    try:
        equipos = [r["name"] for r in await odoo.search_read("crm.team", [], ["name"], orden="name")]
        etiquetas = [r["name"] for r in await odoo.search_read("res.partner.category", [], ["name"], orden="name")]
    except Exception as e:
        raise HTTPException(502, f"No se pudo leer Odoo: {e}")
    return {"equipos": equipos, "etiquetas": etiquetas}


@router.get("/odoo/estado")
async def estado_odoo(u: Usuario = Depends(planeacion)):
    return await odoo.estado()


@router.get("/odoo/diagnostico")
async def diagnostico_odoo(u: Usuario = Depends(planeacion)):
    from conectores import odoo_conector
    return await odoo_conector.diagnostico()


@router.get("/sin-canal")
async def sin_canal(db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    """Ventas que no se pudieron asignar a un canal (falta mapeo)."""
    filas = (await db.execute(select(Venta.cliente, func.count(), func.sum(Venta.monto)).where(Venta.canal == SIN_CANAL)
                              .group_by(Venta.cliente).order_by(func.sum(Venta.monto).desc()).limit(100))).all()
    return [{"cliente": c, "lineas": n, "monto": float(m or 0)} for c, n, m in filas]


@router.get("/equivalencias")
async def equivalencias(db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    return [{"id": e.id, "erp_origen": e.erp_origen, "sku_origen": e.sku_origen, "sku": e.sku}
            for e in (await db.execute(select(Equivalencia).order_by(Equivalencia.erp_origen, Equivalencia.sku_origen))).scalars()]


@router.get("/equivalencias/plantilla")
async def plantilla_equivalencias(u: Usuario = Depends(lectura)):
    datos = excel({"EQUIVALENCIAS": (["ERP_ORIGEN", "SKU_ORIGEN", "SKU"], [["SAP", "A-123", "ABC-123"], ["R1", "7501234", "ABC-123"]])})
    return Response(datos, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="plantilla_equivalencias.xlsx"'})


@router.post("/equivalencias/cargar")
async def cargar_equivalencias(archivo: UploadFile = File(...), db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    hojas = leer_hojas(archivo.filename or "", await archivo.read())
    filas = next(iter(hojas.values()), [])
    if not filas or not all(c in filas[0] for c in ("ERP_ORIGEN", "SKU_ORIGEN", "SKU")):
        raise HTTPException(400, "El archivo debe traer las columnas ERP_ORIGEN, SKU_ORIGEN y SKU.")
    errores, nuevas = [], {}
    for i, f in enumerate(filas, start=2):
        erp, so, s = norm(f.get("ERP_ORIGEN")), norm(f.get("SKU_ORIGEN")), norm(f.get("SKU"))
        if erp not in ERPS or erp == "ODOO" or not so or not s:
            errores.append(f"Fila {i}: ERP_ORIGEN debe ser SAP o R1 y los SKU no pueden ir vacíos.")
            continue
        nuevas[(erp, so)] = s
    if errores:
        raise HTTPException(400, {"mensaje": "No se guardó nada.", "errores": errores[:50]})
    for (erp, so), s in nuevas.items():
        e = (await db.execute(select(Equivalencia).where(Equivalencia.erp_origen == erp, Equivalencia.sku_origen == so))).scalar_one_or_none()
        if e:
            e.sku = s
        else:
            db.add(Equivalencia(erp_origen=erp, sku_origen=so, sku=s))
    await db.commit()
    await bitacora(db, u.usuario, "equivalencias", f"{len(nuevas)} filas")
    return {"guardadas": len(nuevas), "aviso": "Las ventas ya cargadas conservan el SKU con el que entraron; vuelve a subir el archivo de la semana para aplicar la equivalencia."}


@router.get("/productos")
async def productos(q: str = "", db: AsyncSession = Depends(get_db), u: Usuario = Depends(lectura)):
    qq = select(Producto)
    if q.strip():
        t = f"%{q.strip()}%"
        qq = qq.where(Producto.sku.ilike(t) | Producto.descripcion.ilike(t))
    return [{"sku": p.sku, "descripcion": p.descripcion, "categoria": p.categoria, "costo": p.costo, "lead_time_meses": p.lead_time_meses}
            for p in (await db.execute(qq.order_by(Producto.sku).limit(50))).scalars()]


@router.patch("/productos/{sku}")
async def editar_producto(sku: str, body: dict, db: AsyncSession = Depends(get_db), u: Usuario = Depends(planeacion)):
    p = (await db.execute(select(Producto).where(Producto.sku == sku))).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Producto no encontrado.")
    lt = body.get("lead_time_meses")
    p.lead_time_meses = float(lt) if lt not in (None, "") else None
    await db.commit()
    await bitacora(db, u.usuario, "lead_time", f"{sku} = {p.lead_time_meses}")
    return {"ok": True}


@router.get("/bitacora")
async def ver_bitacora(db: AsyncSession = Depends(get_db), u: Usuario = Depends(solo_admin)):
    return [{"usuario": b.usuario, "accion": b.accion, "detalle": b.detalle, "fecha": b.fecha.isoformat() if b.fecha else None}
            for b in (await db.execute(select(Bitacora).order_by(Bitacora.id.desc()).limit(300))).scalars()]
