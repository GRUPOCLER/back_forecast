"""Cumplimiento del plan: las tres situaciones (monto con otra mezcla, plan cumplido, plan superado) y el corte de ajustes al inicio del mes.
Correr: python tests/t_cumplimiento.py"""
import os, sys, asyncio
from datetime import datetime
BD = "/tmp/cumpl_prueba.db"
if os.path.exists(BD):
    os.remove(BD)
os.environ.update(ACTUALIZACION_AUTOMATICA="0", DATABASE_URL=f"sqlite+aiosqlite:///{BD}", JWT_SECRET="x" * 32, ADMIN_USUARIOS="admin", ADMIN_PASSWORD_INICIAL="clave-segura-1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from database import Base, engine, AsyncSessionLocal
from models import ForecastCorrida, ForecastValor, Venta, Ajuste, Producto
from services import cumplimiento
from services.util import ultimo_mes_cerrado, sumar_meses

fallas = []
def ok(c, m):
    print(("OK   " if c else "FALLA"), m)
    if not c:
        fallas.append(m)

PER = ultimo_mes_cerrado()
ANT = sumar_meses(PER, -1)
y, m = int(PER[:4]), int(PER[5:7])
FECHA = datetime(y, m, 15)

async def main():
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        db.add(ForecastCorrida(ultimo_mes_cerrado=ANT, oficial=True, vigente=False, series=5))
        await db.flush()
        cid = 1
        def fv(sku, canal, p50): db.add(ForecastValor(corrida_id=cid, sku=sku, canal=canal, periodo=PER, p10=p50, p50=p50, p90=p50, metodo="tendencia"))
        def vta(sku, canal, q, i):
            db.add(Venta(erp_origen="ODOO", ref_origen=f"{sku}{canal}{i}", fecha=FECHA.date(), periodo=PER, sku=sku, canal=canal, cantidad=q, monto=q * 10.0))
        for s in ("S1", "S2", "S3"):
            db.add(Producto(sku=s, descripcion=f"Producto {s}", precio=10.0))
        # Canal A: cumple en piezas, pesos y productos. El ajuste de S1 (80 -> 100) se aprobo al inicio: cuenta.
        fv("S1", "A", 80); fv("S2", "A", 100); vta("S1", "A", 100, 1); vta("S2", "A", 100, 2)
        db.add(Ajuste(sku="S1", canal="A", periodo=PER, cantidad_base=80, cantidad=100, motivo="reunion con el canal", estado="aprobado", creado_por="plan", resuelto_en=datetime(y, m, 1, 9)))
        # un ajuste tardio (a mitad de mes) no debe cambiar el plan con el que arranco el mes
        db.add(Ajuste(sku="S2", canal="A", periodo=PER, cantidad_base=100, cantidad=300, motivo="tardio", estado="aprobado", creado_por="plan", resuelto_en=datetime(y, m, 20, 9)))
        # Canal B: alcanza el monto (1,000) pero vendio otro producto
        fv("S1", "B", 100); vta("S3", "B", 100, 3)
        # Canal C: supera el plan
        fv("S1", "C", 100); vta("S1", "C", 150, 4)
        # Canal D: por debajo
        fv("S1", "D", 100); vta("S1", "D", 40, 5)
        await db.commit()
        r = await cumplimiento.resumen(db, PER, 1, "inicio")
        por = {c["canal"]: c for c in r["canales"]}
        ok(por["A"]["estado"] == "cumplio" and por["A"]["plan_q"] == 200, f"A cumple con el ajuste del inicio: {por['A']['estado']} plan {por['A']['plan_q']}")
        ok(por["B"]["estado"] == "mezcla_distinta" and por["B"]["cumpl_m"] == 1.0 and por["B"]["mezcla"] == 0.0, f"B alcanza el monto con otra mezcla: {por['B']['estado']}")
        ok(por["C"]["estado"] == "supero" and por["C"]["cumpl_m"] == 1.5, f"C supera: {por['C']['estado']}")
        ok(por["D"]["estado"] == "debajo", f"D por debajo: {por['D']['estado']}")
        ok(por["A"]["ajustes"] == 1 and por["A"]["suben"] == 1, "cuenta el ajuste que sube")
        fin = await cumplimiento.resumen(db, PER, 1, "final")
        ok({c["canal"]: c for c in fin["canales"]}["A"]["plan_q"] == 400, "con corte final entra tambien el ajuste tardio")
        ok(r["total"]["plan_q"] == 200 + 100 + 100 + 100 and r["lecturas"], "total y lecturas")
        d = await cumplimiento.detalle(db, "B", PER, 1, "inicio")
        est = {f["sku"]: f["estado"] for f in d["filas"]}
        ok(est == {"S1": "sin_venta", "S3": "no_planeado"} and d["no_planeado_m"] == 1000.0, f"detalle B: {est}")
        da = await cumplimiento.detalle(db, "A", PER, 1, "inicio")
        s1 = next(f for f in da["filas"] if f["sku"] == "S1")
        ok(s1["ajustado"] and s1["motivo"] == "reunion con el canal" and s1["estadistico"] == 80.0, "detalle trae el motivo del ajuste")
        sinf = await cumplimiento.resumen(db, sumar_meses(PER, -3), 1, "inicio")
        ok(sinf["sin_forecast"] and not sinf["canales"], "mes sin forecast de referencia no inventa datos")
asyncio.run(main())
print("FALLAS:", fallas or "ninguna")
sys.exit(1 if fallas else 0)
