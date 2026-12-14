"""Migraciones ligeras e idempotentes: agregan columnas nuevas a tablas que ya existen en produccion
(create_all crea tablas nuevas pero no modifica las existentes). Cada entrada se aplica solo si falta la columna."""
from sqlalchemy import inspect, text

COLUMNAS = [
    ("forecast_corridas", "oficial", "BOOLEAN DEFAULT FALSE"),
    ("forecast_valores", "rmse", "FLOAT"),
    ("forecast_valores", "sesgo_prueba", "FLOAT"),
    ("forecast_valores", "tendencia", "VARCHAR(10)"),
    ("productos", "lead_time_odoo", "FLOAT"),
    ("productos", "moq", "FLOAT"),
    ("productos", "moq_odoo", "FLOAT"),
    ("productos", "multiplo", "FLOAT"),
    ("productos", "criticidad", "FLOAT"),
    ("ventas", "vendedor", "VARCHAR(150)"),
    ("oc_abiertas", "tipo", "VARCHAR(12)"),
    ("oc_abiertas", "fecha_orden", "DATE"),
    ("productos", "ultima_compra", "DATE"),
    ("productos", "ultima_compra_cant", "FLOAT"),
    ("productos", "ultima_compra_proveedor", "VARCHAR(150)"),
    ("ventas_perdidas", "atipica_id", "INTEGER"),
    ("atipicas", "impacto", "FLOAT"),
    ("ventas", "equipo", "VARCHAR(150)"),
    ("ventas", "etiquetas", "VARCHAR(500)"),
]


# indices que sobran porque un indice compuesto ya los cubre: solo cuestan espacio y hacen mas lentas las cargas
INDICES_SOBRANTES = ["ix_ventas_sku", "ix_ventas_canal", "ix_forecast_valores_corrida_id"]


async def aplicar(engine):
    async with engine.begin() as c:
        existentes = await c.run_sync(lambda s: {t: {col["name"] for col in inspect(s).get_columns(t)} for t in inspect(s).get_table_names()})
        for tabla, col, ddl in COLUMNAS:
            if tabla in existentes and col not in existentes[tabla]:
                await c.execute(text(f"ALTER TABLE {tabla} ADD COLUMN {col} {ddl}"))
                print(f"[migracion] {tabla}.{col} agregada", flush=True)
        for ix in INDICES_SOBRANTES:
            await c.execute(text(f"DROP INDEX IF EXISTS {ix}"))
