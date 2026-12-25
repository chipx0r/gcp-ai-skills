-- EVALUACIÓN DE CUD POR SKU para UN cliente: una fila por mes, dominio, SKU y región.
-- Dice qué SKU entra a un programa de CUD por gasto, cuánto se pagó y cuánto se ahorraría.
-- El cliente se elige con CLIENTE_REGEX, que se aplica al campo `dominio` del mapa de cuentas (CUENTAS_SQL), en minúsculas.
--
-- Columnas:
--   programa            : programa de CUD por gasto que acepta el SKU según la tabla de precios (Compute Flexible CUD, Cloud SQL CUD, ...).
--                         'no entra' = el SKU no tiene precio bajo ningún CUD. 'cargo de compromiso' = pago de un CUD ya comprado.
--   lista_usd           : gasto del mes a precio de lista.
--   pagado_usd          : costo del mes ya con créditos (SUD, CUD, promociones). Si la tabla es de reseller, es el costo que el reseller
--                         ve de Google, no la factura al cliente.
--   sud_usd             : descuento por uso sostenido que ya recibe (negativo). Se pierde en la parte que pase a CUD.
--   ya_cubierto_usd     : parte que ya está bajo un CUD (a lista).
--   horas_con_uso_pct   : horas del mes con uso. 100 = nunca se apagó.
--   piso_pct            : parte del gasto que es base estable (percentil 5 del gasto por hora; 0 si hubo uso en menos de 95 % de las horas).
--   desc_1a_pct, desc_3a_pct : descuento del programa a 1 y 3 años para ese SKU (precio de CUD contra precio de lista).
--   ahorro_max_*        : ahorro si se cubriera todo el gasto no cubierto (techo; sin restar SUD).
--   ahorro_piso_*       : ahorro si se compromete solo la base estable, ya restando el SUD que se pierde. Es la cifra a proponer.
--
-- El piso se calcula por SKU y dentro de cada mes: la suma de pisos es menor o igual al piso real de la cuenta, así que el ahorro es conservador.
-- OJO: en una tabla de reseller agrupada por pagador, filtrar por cuenta NO baja el costo de la consulta.
-- Tokens: TABLA_DETALLE, TABLA_PRECIOS, FECHA_PRECIOS, CUENTAS_SQL, CLIENTE_REGEX, USO_INI, USO_FIN, EXPORT_FIN. Uno o varios meses. Solo lectura.
WITH precios AS (
  SELECT sku_id, ANY_VALUE(programa) AS programa, MAX(lista) AS lista, MAX(p1) AS p1, MAX(p3) AS p3
  FROM (
    SELECT sku.id AS sku_id,
      (SELECT MAX(t.usd_amount) FROM UNNEST(list_price.tiered_rates) t) AS lista,
      (SELECT MAX(REGEXP_EXTRACT(c.consumption_model_display_name, r'^(.*) - [13] Year$')) FROM UNNEST(consumption_model_prices) c) AS programa,
      (SELECT MAX((SELECT MAX(t.usd_amount) FROM UNNEST(c.list_price.tiered_rates) t)) FROM UNNEST(consumption_model_prices) c WHERE c.consumption_model_display_name LIKE '% - 1 Year') AS p1,
      (SELECT MAX((SELECT MAX(t.usd_amount) FROM UNNEST(c.list_price.tiered_rates) t)) FROM UNNEST(consumption_model_prices) c WHERE c.consumption_model_display_name LIKE '% - 3 Year') AS p3
    FROM `{{TABLA_PRECIOS}}`
    WHERE _PARTITIONDATE = DATE '{{FECHA_PRECIOS}}'
  )
  GROUP BY 1
  HAVING programa IS NOT NULL
),
cuentas AS (
  SELECT ba, ANY_VALUE(dominio) AS dominio
  FROM ({{CUENTAS_SQL}})
  WHERE REGEXP_CONTAINS(LOWER(dominio), r'{{CLIENTE_REGEX}}')
  GROUP BY 1
),
r AS (
  SELECT c.dominio,
    FORMAT_TIMESTAMP('%Y-%m', b.usage_start_time) AS mes,
    b.service.description AS servicio,
    b.sku.id AS sku_id,
    b.sku.description AS sku,
    IFNULL(b.location.region, b.location.location) AS region,
    TIMESTAMP_TRUNC(b.usage_start_time, HOUR) AS hora,
    CASE WHEN REGEXP_CONTAINS(b.sku.description, r'Committed Use Discounts - |^Commitment( v1)?: ') THEN 'cargo de compromiso'
         ELSE IFNULL(p.programa, 'no entra') END AS programa,
    SAFE_DIVIDE(p.p1, p.lista) AS r1,
    SAFE_DIVIDE(p.p3, p.lista) AS r3,
    IFNULL(b.consumption_model.description, 'Default') != 'Default' AS en_modelo_cud,
    b.cost_at_list / b.currency_conversion_rate AS lista_usd,
    (b.cost + IFNULL((SELECT SUM(cr.amount) FROM UNNEST(b.credits) cr), 0)) / b.currency_conversion_rate AS pagado_usd,
    IFNULL((SELECT SUM(cr.amount) FROM UNNEST(b.credits) cr WHERE cr.type = 'SUSTAINED_USAGE_DISCOUNT'), 0) / b.currency_conversion_rate AS sud_usd,
    IFNULL((SELECT SUM(cr.amount) FROM UNNEST(b.credits) cr WHERE cr.type LIKE 'COMMITTED_USAGE_DISCOUNT%'), 0) / b.currency_conversion_rate AS cud_usd
  FROM `{{TABLA_DETALLE}}` b
  JOIN cuentas c ON c.ba = b.billing_account_id
  LEFT JOIN precios p ON p.sku_id = b.sku.id
  WHERE b.export_time >= TIMESTAMP '{{USO_INI}}' AND b.export_time < TIMESTAMP '{{EXPORT_FIN}}'
    AND b.usage_start_time >= TIMESTAMP '{{USO_INI}}' AND b.usage_start_time < TIMESTAMP '{{USO_FIN}}'
    AND b.cost_type = 'regular'
),
mes AS (SELECT mes, COUNT(DISTINCT hora) AS horas FROM r GROUP BY 1),
h AS (
  SELECT dominio, mes, servicio, sku_id, sku, region, programa, hora,
    ANY_VALUE(r1) AS r1, ANY_VALUE(r3) AS r3,
    SUM(lista_usd) AS lista_usd, SUM(pagado_usd) AS pagado_usd, SUM(sud_usd) AS sud_usd,
    SUM(IF(en_modelo_cud, lista_usd, 0)) - SUM(IF(en_modelo_cud, 0, cud_usd)) AS cubierto_usd
  FROM r GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
),
s AS (
  SELECT h.dominio, h.mes, h.servicio, h.sku_id, h.sku, h.region, h.programa,
    ANY_VALUE(m.horas) AS horas_mes,
    ANY_VALUE(h.r1) AS r1, ANY_VALUE(h.r3) AS r3,
    SUM(h.lista_usd) AS lista_usd, SUM(h.pagado_usd) AS pagado_usd, SUM(h.sud_usd) AS sud_usd,
    LEAST(SUM(h.lista_usd), GREATEST(0, SUM(h.cubierto_usd))) AS cubierto_usd,
    COUNTIF(h.lista_usd > 0) AS horas_con_uso,
    IF(COUNTIF(h.lista_usd > 0) >= 0.95 * ANY_VALUE(m.horas), APPROX_QUANTILES(IF(h.lista_usd > 0, h.lista_usd, NULL), 20)[OFFSET(1)], 0) AS piso_hora
  FROM h JOIN mes m USING (mes)
  GROUP BY 1, 2, 3, 4, 5, 6, 7
),
t AS (
  SELECT *,
    IF(programa IN ('no entra', 'cargo de compromiso'), 0, lista_usd - cubierto_usd) AS libre_usd,
    LEAST(1, IFNULL(SAFE_DIVIDE(piso_hora * horas_mes, lista_usd), 0)) AS piso_frac
  FROM s
)
SELECT mes, dominio, servicio, sku_id, sku, region, programa,
  ROUND(lista_usd, 2) AS lista_usd,
  ROUND(pagado_usd, 2) AS pagado_usd,
  ROUND(sud_usd, 2) AS sud_usd,
  ROUND(cubierto_usd, 2) AS ya_cubierto_usd,
  ROUND(100 * SAFE_DIVIDE(horas_con_uso, horas_mes), 1) AS horas_con_uso_pct,
  ROUND(100 * piso_frac, 1) AS piso_pct,
  ROUND(100 * (1 - r1), 1) AS desc_1a_pct,
  ROUND(100 * (1 - r3), 1) AS desc_3a_pct,
  ROUND(libre_usd * (1 - r1), 2) AS ahorro_max_1a_usd,
  ROUND(libre_usd * (1 - r3), 2) AS ahorro_max_3a_usd,
  ROUND(GREATEST(0, piso_frac * (libre_usd * (1 - r1) + sud_usd)), 2) AS ahorro_piso_1a_usd,
  ROUND(GREATEST(0, piso_frac * (libre_usd * (1 - r3) + sud_usd)), 2) AS ahorro_piso_3a_usd
FROM t
WHERE ABS(lista_usd) >= 0.5 OR ABS(pagado_usd) >= 0.5
ORDER BY mes, (programa = 'no entra'), lista_usd DESC
