-- FAMILIA x REGIÓN: ¿la familia de máquina que usa cada cliente tiene CUD en la región donde corre?
-- Una fila por cliente, familia de máquina y región, para TODOS los clientes. Si la combinación no tiene CUD, la estrategia cambia:
-- pedir cambio de familia de máquina (o de región). La separación en cartera y campaña se hace después, en local:
-- finops_cud.py familia-grupos (usa el resumen de la oleada).
--
-- Columnas:
--   familia               : familia de máquina según el catálogo de precios (N1, N2, E2, C2, T2D, ...).
--   vm, vm_siempre_prendidas : VM con uso en el periodo y cuántas estuvieron prendidas 95 % o más de las horas.
--   lista_usd             : vCPU y memoria del periodo a precio de lista.
--   lista_siempre_prendido_usd : lo mismo, solo de las VM siempre prendidas (lo que conviene comprometer).
--   cud_flexible          : 'si' cuando el SKU trae precio de Compute Flexible CUD (CUD por gasto) en esa región.
--   lista_sin_flexible_usd: parte del gasto cuyo SKU no trae precio de CUD flexible.
--   cud_por_recurso       : 'si' cuando el catálogo tiene SKU de compromiso por recurso de esa familia en esa región.
--   desc_flex_1a_pct, desc_flex_3a_pct : descuento del CUD flexible contra lista, según el catálogo.
--   veredicto             : 'entra: CUD flexible', 'entra: solo CUD por recurso' o 'no entra: cambiar de familia'.
--
-- OJO: solo VM bajo demanda (vCPU y memoria). No incluye Spot, GPU, nodos de un solo inquilino ni Cloud SQL.
-- Tokens: TABLA_DETALLE, TABLA_PRECIOS, FECHA_PRECIOS, CUENTAS_SQL, USO_INI, USO_FIN, EXPORT_FIN, HORAS. Pensada para un mes. Solo lectura.
WITH cat AS (
  SELECT sku.id AS sku_id,
    ARRAY_REVERSE(product_taxonomy)[SAFE_OFFSET(0)] AS familia,
    'VMs On Demand' IN UNNEST(product_taxonomy) AS es_uso,
    EXISTS (SELECT 1 FROM UNNEST(product_taxonomy) x WHERE x LIKE 'VMs Commit%') AS es_compromiso,
    geo_taxonomy.regions AS regiones,
    (SELECT MAX(t.usd_amount) FROM UNNEST(list_price.tiered_rates) t) AS lista,
    (SELECT MAX((SELECT MAX(t.usd_amount) FROM UNNEST(c.list_price.tiered_rates) t)) FROM UNNEST(consumption_model_prices) c
      WHERE c.consumption_model_display_name = 'Compute Flexible CUD - 1 Year') AS p1,
    (SELECT MAX((SELECT MAX(t.usd_amount) FROM UNNEST(c.list_price.tiered_rates) t)) FROM UNNEST(consumption_model_prices) c
      WHERE c.consumption_model_display_name = 'Compute Flexible CUD - 3 Year') AS p3
  FROM `{{TABLA_PRECIOS}}`
  WHERE _PARTITIONDATE = DATE '{{FECHA_PRECIOS}}' AND service.description = 'Compute Engine'
    AND EXISTS (SELECT 1 FROM UNNEST(product_taxonomy) x WHERE x IN ('Cores: Per Core', 'Memory: Per GB'))
),
uso AS (SELECT sku_id, familia, lista, p1, p3 FROM cat WHERE es_uso),
compromiso AS (
  SELECT DISTINCT familia, region FROM cat, UNNEST(regiones) AS region WHERE es_compromiso
),
r AS (
  SELECT
    IFNULL(a.cliente, CONCAT('cuenta ', b.billing_account_id)) AS cliente,
    b.project.id AS proyecto,
    REGEXP_EXTRACT(b.resource.name, r'[^/]+$') AS recurso,
    u.familia,
    IFNULL(b.location.region, b.location.location) AS region,
    TIMESTAMP_TRUNC(b.usage_start_time, HOUR) AS hora,
    u.p1 IS NOT NULL AS flex,
    SAFE_DIVIDE(u.p1, u.lista) AS r1,
    SAFE_DIVIDE(u.p3, u.lista) AS r3,
    b.cost_at_list / b.currency_conversion_rate AS lista_usd
  FROM `{{TABLA_DETALLE}}` b
  JOIN uso u ON u.sku_id = b.sku.id
  LEFT JOIN ({{CUENTAS_SQL}}) a ON a.ba = b.billing_account_id
  WHERE b.export_time >= TIMESTAMP '{{USO_INI}}' AND b.export_time < TIMESTAMP '{{EXPORT_FIN}}'
    AND b.usage_start_time >= TIMESTAMP '{{USO_INI}}' AND b.usage_start_time < TIMESTAMP '{{USO_FIN}}'
    AND b.cost_type = 'regular'
    AND b.service.description = 'Compute Engine'
    AND b.resource.name IS NOT NULL
),
x AS (
  SELECT cliente, proyecto, recurso, familia, region,
    COUNT(DISTINCT IF(lista_usd > 0, hora, NULL)) AS horas_con_uso,
    SUM(lista_usd) AS lista_usd,
    SUM(IF(flex, 0, lista_usd)) AS sin_flex_usd,
    SUM(IF(flex, lista_usd * r1, 0)) AS a_flex1_usd,
    SUM(IF(flex, lista_usd * r3, 0)) AS a_flex3_usd,
    SUM(IF(flex, lista_usd, 0)) AS con_flex_usd
  FROM r
  GROUP BY 1, 2, 3, 4, 5
  -- umbral mínimo: una VM cuyos cargos y ajustes se cancelan suma casi cero y, con '> 0', entraba o salía según la corrida
  HAVING lista_usd > 0.000001
),
g AS (
  SELECT cliente, familia, region,
    COUNT(*) AS vm,
    COUNTIF(horas_con_uso >= 0.95 * {{HORAS}}) AS vm_siempre_prendidas,
    SUM(lista_usd) AS lista_usd,
    SUM(IF(horas_con_uso >= 0.95 * {{HORAS}}, lista_usd, 0)) AS lista_siempre_prendido_usd,
    SUM(sin_flex_usd) AS sin_flex_usd,
    SUM(con_flex_usd) AS con_flex_usd,
    SUM(a_flex1_usd) AS a_flex1_usd,
    SUM(a_flex3_usd) AS a_flex3_usd
  FROM x
  GROUP BY 1, 2, 3
)
SELECT g.cliente, g.familia, g.region, g.vm, g.vm_siempre_prendidas,
  ROUND(g.lista_usd, 2) AS lista_usd,
  ROUND(g.lista_siempre_prendido_usd, 2) AS lista_siempre_prendido_usd,
  IF(g.con_flex_usd > 0, 'si', 'no') AS cud_flexible,
  ROUND(g.sin_flex_usd, 2) AS lista_sin_flexible_usd,
  IF(c.familia IS NOT NULL, 'si', 'no') AS cud_por_recurso,
  ROUND(100 * (1 - SAFE_DIVIDE(g.a_flex1_usd, g.con_flex_usd)), 1) AS desc_flex_1a_pct,
  ROUND(100 * (1 - SAFE_DIVIDE(g.a_flex3_usd, g.con_flex_usd)), 1) AS desc_flex_3a_pct,
  CASE WHEN g.con_flex_usd >= 0.99 * g.lista_usd THEN 'entra: CUD flexible'
       WHEN c.familia IS NOT NULL THEN 'entra: solo CUD por recurso'
       ELSE 'no entra: cambiar de familia' END AS veredicto
FROM g
LEFT JOIN compromiso c ON c.familia = g.familia AND c.region = g.region
ORDER BY g.cliente, g.lista_usd DESC
