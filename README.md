# CLER Forecast - backend

FastAPI + PostgreSQL. Lee Odoo v19 (solo lectura), recibe archivos semanales de SAP y Retail ONE (R1),
calcula el forecast por SKU x canal, el plan de demanda, el requerimiento de compra con stock de seguridad,
detecta ventas atipicas, registra ventas perdidas y tiene un asistente con Claude limitado al forecast.

**Nunca escribe en Odoo, SAP ni R1.** El cliente de Odoo rechaza cualquier metodo que no sea de lectura.
Candados, reglas de reabastecimiento y apartados se hacen directamente en Odoo.

## Estructura
- `conectores/`: `odoo_conector.py` (JSON-RPC) y `archivo.py` (Excel semanal SAP/R1). Misma salida para ambos.
- `services/sincronizar.py`: guarda en el modelo comun (ventas, stock_foto, oc_abiertas, stock_seguridad).
- `services/motor.py`: metodos estadisticos y prueba contra meses pasados (funciones puras).
- `services/forecast.py`: historia, corrida, plan, requerimiento de compra, atipicas.
- `services/ia.py`: asistente con herramientas de solo lectura y tope mensual en pesos.
- `routers/`: API (`/api/...`).

## Despliegue en Railway
1. Proyecto con servicio Postgres + servicio desde este repo.
2. Variables: ver `.env.example`.
3. Dominio publico al backend; su URL va en `VITE_API_URL` del frontend.
4. Tarea nocturna (opcional): servicio cron que corra
   `curl -X POST -H "X-Tareas-Token: $TAREAS_TOKEN" https://<backend>/api/cargas/tarea-nocturna`
   (sincroniza Odoo de los ultimos 3 meses, foto de stock, OC, seguridad y detecta atipicas).

## Primer arranque
1. Entrar con el usuario de `ADMIN_USUARIOS`.
2. Administracion > Odoo > Diagnostico: confirma que existen los campos que usa el conector [VERIFICAR en v19].
3. Administracion > Mapeo de canal: equipo de ventas o etiqueta de cliente -> canal.
4. Cargas > Sincronizar Odoo (36 meses la primera vez).
5. Revisar atipicas, luego Forecast > Calcular.

## Formulas clave
- Demanda historica = ventas confirmadas + ventas perdidas (atipicas revisadas como "evento unico" o "error" se topan a lo esperado).
- Plan = forecast p50, reemplazado por el ultimo ajuste aprobado.
- Requerimiento: `linea_urgente = max(0, SS - (disponible + en camino))`, `linea_demanda = max(0, demanda de COBERTURA_MESES - excedente)`,
  total = `max(0, demanda + SS - disponible - en camino)`. Disponible = stock - reservado.

## Pruebas
```
pip install -r requirements.txt -r requirements-dev.txt
python tests/t_integral.py
```
