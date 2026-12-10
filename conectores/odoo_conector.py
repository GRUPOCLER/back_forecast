"""Conector Odoo v19 de SOLO LECTURA. Usa services/odoo.py (lista blanca de metodos de lectura).
Campos supuestos (confirmar con /api/odoo/diagnostico):
  sale.order.line: order_id, product_id, product_uom_qty, price_subtotal, display_type
  sale.order: date_order, state, team_id, partner_id, warehouse_id, name, user_id (vendedor)
  product.supplierinfo: product_tmpl_id, product_id, min_qty, delay, sequence  (MOQ y tiempo de entrega del proveedor)
  res.partner: category_id
  stock.quant: product_id, location_id, quantity, reserved_quantity  (ubicaciones internas)
  stock.location: warehouse_id
  purchase.order.line: order_id, product_id, product_qty, qty_received, date_planned, date_order, partner_id, display_type (OC abiertas y ultima compra)
  stock.warehouse.orderpoint: product_id, warehouse_id, product_min_qty, product_max_qty, trigger
  product.product: default_code, name, categ_id, standard_price, lst_price
"""
import os
from datetime import date
from services import odoo
from services.util import fecha, norm

LOTE = 2000
CODIGOS_EXCLUIR = {norm(c) for c in os.getenv("CODIGOS_EXCLUIR", "ANTICIPO").split(",") if c.strip()}

CAMPOS = {
    "sale.order.line": ["order_id", "product_id", "product_uom_qty", "price_subtotal", "display_type"],
    "sale.order": ["date_order", "state", "team_id", "partner_id", "warehouse_id", "name", "user_id"],
    "res.partner": ["category_id"],
    "stock.quant": ["product_id", "location_id", "quantity", "reserved_quantity"],
    "stock.location": ["warehouse_id", "usage"],
    "purchase.order.line": ["order_id", "product_id", "product_qty", "qty_received", "date_planned", "date_order", "partner_id", "display_type"],
    "stock.warehouse.orderpoint": ["product_id", "warehouse_id", "product_min_qty", "product_max_qty", "trigger"],
    "product.product": ["default_code", "name", "categ_id", "standard_price", "lst_price", "product_tmpl_id"],
    "product.supplierinfo": ["product_tmpl_id", "product_id", "min_qty", "delay", "sequence", "partner_id"],
}


async def _todo(modelo, dominio, campos, orden="id"):
    out, offset = [], 0
    while True:
        lote = await odoo.search_read(modelo, dominio, campos, limite=LOTE, orden=orden, offset=offset)
        out.extend(lote)
        if len(lote) < LOTE:
            return out
        offset += LOTE


async def _leer(modelo, ids, campos):
    ids = [i for i in dict.fromkeys(ids) if i]
    out = {}
    for i in range(0, len(ids), 500):
        for r in await odoo.rpc(modelo, "read", [ids[i:i + 500], campos], {"context": {"active_test": False}}):
            out[r["id"]] = r
    return out


def _m2o(v):
    return (v[0], v[1]) if isinstance(v, (list, tuple)) and len(v) >= 2 else (None, "")


async def productos_por_id(ids) -> dict:
    """id Odoo -> {sku, descripcion, categoria, costo, precio}. Productos sin codigo usan 'ID-<id>'."""
    out = {}
    for pid, r in (await _leer("product.product", ids, CAMPOS["product.product"])).items():
        # textos recortados al tamano de las columnas (hay descripciones y rutas de categoria muy largas)
        out[pid] = {"sku": (norm(r.get("default_code")) or f"ID-{pid}")[:80], "descripcion": " ".join(str(r.get("name") or "").split())[:300],
                    "categoria": str(_m2o(r.get("categ_id"))[1] or "")[:150], "costo": r.get("standard_price") or 0, "precio": r.get("lst_price") or 0,
                    "_tmpl": _m2o(r.get("product_tmpl_id"))[0]}
    await _proveedor(out)
    for v in out.values():
        v.pop("_tmpl", None)
    return out


async def _proveedor(prods: dict):
    """MOQ y tiempo de entrega (dias -> meses) del proveedor principal (menor 'sequence') de cada producto.
    Si el modelo no existe o no hay datos, se deja vacio y aplica el parametro general."""
    tmpls = list({v["_tmpl"] for v in prods.values() if v.get("_tmpl")})
    if not tmpls:
        return
    filas = []
    try:
        for i in range(0, len(tmpls), 1000):
            filas += await _todo("product.supplierinfo", [["product_tmpl_id", "in", tmpls[i:i + 1000]]], CAMPOS["product.supplierinfo"], orden="sequence, id")
    except Exception:
        return
    por_tmpl, por_prod = {}, {}
    for f in filas:
        pid = _m2o(f.get("product_id"))[0]
        if pid:
            por_prod.setdefault(pid, f)
        else:
            por_tmpl.setdefault(_m2o(f.get("product_tmpl_id"))[0], f)
    for pid, v in prods.items():
        f = por_prod.get(pid) or por_tmpl.get(v.get("_tmpl"))
        if f:
            dias = float(f.get("delay") or 0)
            v["lead_time_odoo"] = round(dias / 30.44, 2) if dias > 0 else None
            v["moq_odoo"] = float(f.get("min_qty") or 0) or None


async def ventas(desde: date) -> tuple:
    """Lineas de pedidos confirmados desde una fecha. Devuelve (ventas, productos)."""
    pedidos = await _todo("sale.order", [["state", "in", ["sale", "done"]], ["date_order", ">=", desde.isoformat()]],
                          CAMPOS["sale.order"])
    if not pedidos:
        return [], []
    por_id = {p["id"]: p for p in pedidos}
    partners = await _leer("res.partner", [_m2o(p["partner_id"])[0] for p in pedidos], CAMPOS["res.partner"])
    tag_ids = {t for r in partners.values() for t in (r.get("category_id") or [])}
    tags = {k: v.get("name", "") for k, v in (await _leer("res.partner.category", list(tag_ids), ["name"])).items()}
    lineas = []
    ids = list(por_id)
    for i in range(0, len(ids), 500):
        lineas += await _todo("sale.order.line", [["order_id", "in", ids[i:i + 500]], ["display_type", "=", False]],
                              CAMPOS["sale.order.line"])
    prods = await productos_por_id([_m2o(l["product_id"])[0] for l in lineas])
    out = []
    for l in lineas:
        p = por_id.get(_m2o(l["order_id"])[0])
        prod = prods.get(_m2o(l["product_id"])[0])
        if not p or not prod or prod["sku"] in CODIGOS_EXCLUIR:
            continue
        pid, pnom = _m2o(p["partner_id"])
        out.append({"ref": f"SOL-{l['id']}", "fecha": fecha(p["date_order"]), "sku_origen": prod["sku"], "canal": None,
                    "equipo": _m2o(p.get("team_id"))[1], "etiquetas": [tags.get(t, "") for t in (partners.get(pid, {}).get("category_id") or [])],
                    "almacen": _m2o(p.get("warehouse_id"))[1], "cliente": pnom, "documento": p.get("name") or "",
                    "cantidad": float(l.get("product_uom_qty") or 0), "monto": float(l.get("price_subtotal") or 0),
                    "vendedor": _m2o(p.get("user_id"))[1] or ""})
    return out, list(prods.values())


async def stock() -> tuple:
    quants = await _todo("stock.quant", [["location_id.usage", "=", "internal"]], CAMPOS["stock.quant"])
    locs = await _leer("stock.location", [_m2o(q["location_id"])[0] for q in quants], CAMPOS["stock.location"])
    prods = await productos_por_id([_m2o(q["product_id"])[0] for q in quants])
    agg = {}
    for q in quants:
        prod = prods.get(_m2o(q["product_id"])[0])
        if not prod:
            continue
        alm = _m2o(locs.get(_m2o(q["location_id"])[0], {}).get("warehouse_id"))[1] or "SIN ALMACEN"
        k = (prod["sku"], alm)
        a = agg.setdefault(k, {"sku_origen": prod["sku"], "almacen": alm, "cantidad": 0.0, "reservado": 0.0})
        a["cantidad"] += float(q.get("quantity") or 0)
        a["reservado"] += float(q.get("reserved_quantity") or 0)
    return list(agg.values()), list(prods.values())


async def oc_abiertas() -> tuple:
    lineas = await _todo("purchase.order.line", [["order_id.state", "in", ["purchase", "done"]], ["display_type", "=", False]],
                         CAMPOS["purchase.order.line"])
    prods = await productos_por_id([_m2o(l["product_id"])[0] for l in lineas])
    out = []
    for l in lineas:
        pend = float(l.get("product_qty") or 0) - float(l.get("qty_received") or 0)
        prod = prods.get(_m2o(l["product_id"])[0])
        if not prod:
            continue
        # ultima compra del producto (de las mismas lineas, sin otra consulta)
        f = fecha(l.get("date_order") or l.get("date_planned"))
        if f and (not prod.get("ultima_compra") or f > prod["ultima_compra"]):
            prod["ultima_compra"], prod["ultima_compra_cant"] = f, float(l.get("product_qty") or 0)
            prod["ultima_compra_proveedor"] = str(_m2o(l.get("partner_id"))[1] or "")[:150]
        if pend <= 0:
            continue
        out.append({"referencia": _m2o(l["order_id"])[1], "sku_origen": prod["sku"], "almacen": "",
                    "cantidad_pendiente": pend, "fecha_esperada": fecha(l.get("date_planned")), "proveedor": _m2o(l.get("partner_id"))[1]})
    return out, list(prods.values())


async def seguridad() -> tuple:
    reglas = await _todo("stock.warehouse.orderpoint", [], CAMPOS["stock.warehouse.orderpoint"])
    prods = await productos_por_id([_m2o(r["product_id"])[0] for r in reglas])
    out = []
    for r in reglas:
        prod = prods.get(_m2o(r["product_id"])[0])
        if not prod:
            continue
        out.append({"sku_origen": prod["sku"], "almacen": _m2o(r.get("warehouse_id"))[1], "minimo": float(r.get("product_min_qty") or 0),
                    "maximo": float(r.get("product_max_qty") or 0), "disparador": r.get("trigger") or ""})
    return out, list(prods.values())


async def diagnostico() -> dict:
    """Confirma que los campos que usa el conector existen en esta version de Odoo."""
    out = {}
    for modelo, campos in CAMPOS.items():
        try:
            existentes = await odoo.rpc(modelo, "fields_get", [], {"attributes": ["type"]})
            out[modelo] = {"ok": all(c in existentes for c in campos), "faltan": [c for c in campos if c not in existentes]}
        except Exception as e:
            out[modelo] = {"ok": False, "error": str(e)[:200]}
    return out
