"""Asignacion de canales de las ventas de Odoo.

Cada venta guarda el equipo de ventas del pedido y las etiquetas del cliente. Asi, al cambiar una regla, el canal
se recalcula en la base (segundos) sin volver a leer Odoo. Orden de las reglas:
  1. Excepcion por cliente (para casos especiales).
  2. Equipo de ventas del pedido.
  3. Etiqueta del cliente (si trae varias con canal distinto, gana la de mayor prioridad y se reporta como conflicto).
  4. SIN CANAL.
SAP y Retail ONE traen el canal en el archivo: no les aplica nada de esto."""
from collections import defaultdict
from sqlalchemy import select, update, and_, func
from models import Venta, MapeoCanal, Canal
from services.sincronizar import resolutor_canal, separar_etiquetas, SIN_CANAL
from services.util import norm, sumar_meses, ultimo_mes_cerrado

TIPOS = ("cliente", "equipo", "etiqueta")


async def reaplicar(db) -> dict:
    """Recalcula el canal de las ventas de Odoo con las reglas actuales. Devuelve cuantas lineas cambiaron de canal.
    Las ventas leidas antes de guardar equipo y etiquetas solo pueden moverse por excepcion de cliente."""
    resolver = await resolutor_canal(db)
    combos = (await db.execute(select(Venta.equipo, Venta.etiquetas, Venta.cliente, Venta.canal, func.count(), func.sum(Venta.monto))
                                .where(Venta.erp_origen == "ODOO").group_by(Venta.equipo, Venta.etiquetas, Venta.cliente, Venta.canal))).all()
    movidas, monto_mov, sin_datos = 0, 0.0, 0
    hacia = defaultdict(int)
    for eq, et, cli, canal, n, m in combos:
        if eq is None and et is None:
            sin_datos += n
            nuevo = resolver(None, [], cli)
            if nuevo == SIN_CANAL:      # sin datos de origen no se puede decidir: se deja como esta
                continue
        else:
            nuevo = resolver(eq, separar_etiquetas(et), cli)
        if nuevo == canal:
            continue
        cond = [Venta.erp_origen == "ODOO", Venta.canal == canal,
                Venta.equipo.is_(None) if eq is None else Venta.equipo == eq,
                Venta.etiquetas.is_(None) if et is None else Venta.etiquetas == et,
                Venta.cliente.is_(None) if cli is None else Venta.cliente == cli]
        await db.execute(update(Venta).where(and_(*cond)).values(canal=nuevo))
        movidas += n
        monto_mov += float(m or 0)
        hacia[nuevo] += n
    await db.commit()
    return {"lineas_movidas": movidas, "monto_movido": round(monto_mov, 2), "hacia": dict(hacia), "lineas_sin_origen": sin_datos}


async def guardar_regla(db, tipo: str, valor: str, canal: str | None, prioridad: int = 0) -> None:
    """canal vacio = quitar la regla."""
    valor = str(valor or "").strip()
    if tipo not in TIPOS or not valor:
        raise ValueError("Tipo (cliente, equipo o etiqueta) y valor son obligatorios.")
    r = (await db.execute(select(MapeoCanal).where(and_(MapeoCanal.tipo == tipo, MapeoCanal.valor == valor)))).scalar_one_or_none()
    if not canal:
        if r:
            await db.delete(r)
        await db.commit()
        return
    if not (await db.execute(select(Canal.id).where(Canal.nombre == canal))).scalar():
        raise ValueError(f"El canal '{canal}' no existe.")
    if r:
        r.canal, r.prioridad = canal, prioridad
    else:
        db.add(MapeoCanal(tipo=tipo, valor=valor, canal=canal, prioridad=prioridad))
    await db.commit()


async def mapa(db, meses: int = 24) -> dict:
    """Todo lo que hace falta para asignar canales en una sola vista: equipos y etiquetas vistos en las ventas,
    con su volumen y su regla; clientes sin canal; clientes con etiquetas en conflicto; cobertura."""
    desde = sumar_meses(ultimo_mes_cerrado(), -(meses - 1))
    reglas = list((await db.execute(select(MapeoCanal))).scalars())
    regla = {(r.tipo, norm(r.valor)): r for r in reglas}
    rows = (await db.execute(select(Venta.equipo, Venta.etiquetas, Venta.cliente, Venta.canal, func.count(), func.sum(Venta.monto))
                             .where(and_(Venta.erp_origen == "ODOO", Venta.periodo >= desde))
                             .group_by(Venta.equipo, Venta.etiquetas, Venta.cliente, Venta.canal))).all()
    equipos = defaultdict(lambda: {"lineas": 0, "monto": 0.0, "clientes": set()})
    etiquetas = defaultdict(lambda: {"lineas": 0, "monto": 0.0, "clientes": set()})
    sin = defaultdict(lambda: {"lineas": 0, "monto": 0.0, "equipos": set(), "etiquetas": set()})
    cliente_tags = defaultdict(set)
    cliente_monto = defaultdict(float)
    cliente_eq = defaultdict(set)
    total = con = 0.0
    sin_origen = 0
    for eq, et, cli, canal, n, m in rows:
        m = float(m or 0)
        cli = (cli or "").strip() or "Sin cliente"
        total += m
        if canal != SIN_CANAL:
            con += m
        if eq is None and et is None:
            sin_origen += n
        if eq:
            e = equipos[eq]
            e["lineas"] += n; e["monto"] += m; e["clientes"].add(cli)
            cliente_eq[cli].add(eq)
        for t in separar_etiquetas(et):
            e = etiquetas[t]
            e["lineas"] += n; e["monto"] += m; e["clientes"].add(cli)
            cliente_tags[cli].add(t)
        cliente_monto[cli] += m
        if canal == SIN_CANAL:
            x = sin[cli]
            x["lineas"] += n; x["monto"] += m
            if eq:
                x["equipos"].add(eq)
            x["etiquetas"].update(separar_etiquetas(et))

    def filas(dic, tipo):
        out = []
        for v, d in dic.items():
            r = regla.get((tipo, norm(v)))
            out.append({"valor": v, "lineas": d["lineas"], "monto": round(d["monto"], 2), "clientes": len(d["clientes"]),
                        "canal": r.canal if r else None, "prioridad": r.prioridad if r else 0})
        # reglas que existen pero ya no aparecen en las ventas del periodo
        vistos = {norm(x["valor"]) for x in out}
        for r in reglas:
            if r.tipo == tipo and norm(r.valor) not in vistos:
                out.append({"valor": r.valor, "lineas": 0, "monto": 0.0, "clientes": 0, "canal": r.canal, "prioridad": r.prioridad})
        return sorted(out, key=lambda x: -x["monto"])

    # conflictos: cliente sin excepcion ni equipo con regla, cuyas etiquetas apuntan a canales distintos
    conflictos = []
    for cli, tags in cliente_tags.items():
        if (("cliente", norm(cli)) in regla) or any(("equipo", norm(e)) in regla for e in cliente_eq.get(cli, ())):
            continue
        destinos = sorted({regla[("etiqueta", norm(t))].canal for t in tags if ("etiqueta", norm(t)) in regla})
        if len(destinos) > 1:
            # mismo orden que el resolutor: mayor prioridad y, si empatan, la primera en orden alfabetico
            ganadora = sorted((regla[("etiqueta", norm(t))] for t in tags if ("etiqueta", norm(t)) in regla), key=lambda r: (-(r.prioridad or 0), r.valor))[0]
            conflictos.append({"cliente": cli, "monto": round(cliente_monto[cli], 2), "etiquetas": sorted(tags), "canales": destinos,
                               "queda_en": ganadora.canal})
    excepciones = [{"cliente": r.valor, "canal": r.canal, "monto": round(cliente_monto.get(r.valor, 0.0), 2)} for r in reglas if r.tipo == "cliente"]
    lect = []
    cob = con / total if total else None
    if cob is not None:
        lect.append(f"{cob * 100:.1f} % de la venta de Odoo de los últimos {meses} meses tiene canal." +
                    (" Lo que queda sin canal no entra al forecast de ningún canal." if cob < 0.999 else ""))
    if sin:
        top = max(sin.items(), key=lambda x: x[1]["monto"])
        lect.append(f"El cliente sin canal con más venta es {top[0]} (${top[1]['monto']:,.0f}). Si comparte equipo o etiqueta con otros, conviene asignar ese equipo o etiqueta en vez de una excepción.")
    if conflictos:
        lect.append(f"{len(conflictos)} cliente{'s' if len(conflictos) != 1 else ''} trae{'n' if len(conflictos) != 1 else ''} etiquetas que apuntan a canales distintos; revísalos en Conflictos.")
    if sin_origen:
        lect.append(f"{sin_origen:,} líneas se leyeron antes de guardar equipo y etiquetas: las reglas nuevas no las mueven hasta leer el historial completo una vez (Cargas).")
    return {"meses": meses, "cobertura": round(cob, 4) if cob is not None else None, "monto_total": round(total, 2), "monto_sin_canal": round(total - con, 2),
            "equipos": filas(equipos, "equipo"), "etiquetas": filas(etiquetas, "etiqueta"),
            "sin_canal": sorted([{"cliente": c, "lineas": d["lineas"], "monto": round(d["monto"], 2), "equipos": sorted(d["equipos"]), "etiquetas": sorted(d["etiquetas"])}
                                 for c, d in sin.items()], key=lambda x: -x["monto"])[:300],
            "conflictos": sorted(conflictos, key=lambda x: -x["monto"])[:300], "excepciones": sorted(excepciones, key=lambda x: -x["monto"]),
            "lineas_sin_origen": sin_origen, "lecturas": lect}
