-- OLEADA MASIVA DE CUD: todos los clientes, una fila por recurso (VM de Compute Engine o instancia de Cloud SQL).
-- Tokens: TABLA_DETALLE, TABLA_PRECIOS, FECHA_PRECIOS, CUENTAS_SQL, USO_INI, USO_FIN, EXPORT_FIN, HORAS. Pensada para un mes. Solo lectura.
-- El corte cartera/campaña se hace después, en local: finops_cud.py oleada-resumen (resumen por cliente y por tipo: VM, Cloud SQL, equipo de red).
-- Marca lo que por lógica debe llevar CUD porque está prendido todo el mes: equipos de red (FortiGate, pfSense, Palo Alto, ...),
-- bases de datos de Cloud SQL y VM siempre prendidas. Sirve para dos tratamientos:
--   cartera (clientes grandes, con ejecutivo FinOps) y campaña (clientes chicos, oleada de marketing). El corte se hace al resumir por cliente.
--
-- Columnas:
--   tipo               : 'equipo de red', 'Cloud SQL' o 'VM'.
--   marca_red          : cómo se reconoció el equipo de red: nombre del producto de Marketplace (renglón de licencia sobre la misma VM)
--                        o 'por nombre' (el nombre de la VM coincide con una marca o con fw/firewall; puede traer falsos positivos).
--   detalle            : familia de máquina (N2, E2, ...) o motor y disponibilidad de Cloud SQL.
--   horas_con_uso_pct  : horas del mes con uso. siempre_prendido = 'si' con 95 % o más.
--                        Un recurso creado a mitad de mes sale como 'no' aunque no se apague.
--   lista_usd          : vCPU y memoria del mes a precio de lista (lo único que entra a CUD). No incluye discos, red ni licencias.
--   pagado_usd         : lo mismo ya con créditos (SUD, CUD). Costo de Google al reseller, no la factura del reseller.
--   sud_usd            : descuento por uso sostenido que ya recibe (negativo); se pierde en lo que pase a CUD.
--   ya_cubierto_usd    : parte que ya está bajo un CUD (a lista).
--   licencia_red_usd   : licencia de Marketplace del equipo de red. No entra a ningún CUD.
--   ahorro_1a_usd, ahorro_3a_usd : ahorro mensual si lo no cubierto pasa a CUD por gasto (Compute Flexible o Cloud SQL CUD),
--                        ya restando el SUD. Solo tiene sentido proponerlo cuando siempre_prendido = 'si'.
--
-- OJO: las VM de GKE y de grupos autoescalables cambian de nombre, así que salen como no siempre prendidas aunque el grupo tenga
--   una base estable; esa base se ve por SKU (40_cud_por_sku_cliente), no por recurso.
WITH precios AS (
  SELECT sku_id, ANY_VALUE(programa) AS programa, MAX(lista) AS lista, MAX(p1) AS p1, MAX(p3) AS p3
  FROM (
    SELECT sku.id AS sku_id,
      (SELECT MAX(t.usd_amount) FROM UNNEST(list_price.tiered_rates) t) AS lista,
      (SELECT MAX(REGEXP_EXTRACT(c.consumption_model_display_name, r'^(.*) - [13] Year$')) FROM UNNEST(consumption_model_prices) c) AS programa,
      (SELECT MAX((SELECT MAX(t.usd_amount) FROM UNNEST(c.list_price.tiered_rates) t)) FROM UNNEST(consumption_model_prices) c WHERE c.consumption_model_display_name LIKE '% - 1 Year') AS p1,
      (SELECT MAX((SELECT MAX(t.usd_amount) FROM UNNEST(c.list_price.tiered_rates) t)) FROM UNNEST(consumption_model_prices) c WHERE c.consumption_model_display_name LIKE '% - 3 Year') AS p3
    FROM `{{TABLA_PRECIOS}}`
    WHERE _PARTITIONDATE = DATE '{{FECHA_PRECIOS}}' AND service.description IN ('Compute Engine', 'Cloud SQL')
  )
  GROUP BY 1
  HAVING programa IN ('Compute Flexible CUD', 'Cloud SQL CUD')
),
r AS (
  SELECT
    IFNULL(a.cliente, CONCAT('cuenta ', b.billing_account_id)) AS cliente,
    b.billing_account_id AS cuenta,
    b.project.id AS proyecto,
    REGEXP_EXTRACT(b.resource.name, r'[^/]+$') AS recurso,
    p.sku_id IS NOT NULL AS elegible,
    b.service.description AS servicio,
    TRIM(REGEXP_REPLACE(b.sku.description, r'( Instance)? (Core|Ram)\b.*$| - (vCPU|RAM)\b.*$', '')) AS detalle,
    IFNULL(b.location.region, b.location.location) AS region,
    TIMESTAMP_TRUNC(b.usage_start_time, HOUR) AS hora,
    SAFE_DIVIDE(p.p1, p.lista) AS r1,
    SAFE_DIVIDE(p.p3, p.lista) AS r3,
    IFNULL(b.consumption_model.description, 'Default') != 'Default' AS en_modelo_cud,
    b.cost_at_list / b.currency_conversion_rate AS lista_usd,
    (b.cost + IFNULL((SELECT SUM(cr.amount) FROM UNNEST(b.credits) cr), 0)) / b.currency_conversion_rate AS pagado_usd,
    IFNULL((SELECT SUM(cr.amount) FROM UNNEST(b.credits) cr WHERE cr.type = 'SUSTAINED_USAGE_DISCOUNT'), 0) / b.currency_conversion_rate AS sud_usd,
    IFNULL((SELECT SUM(cr.amount) FROM UNNEST(b.credits) cr WHERE cr.type LIKE 'COMMITTED_USAGE_DISCOUNT%'), 0) / b.currency_conversion_rate AS cud_usd
  FROM `{{TABLA_DETALLE}}` b
  LEFT JOIN precios p ON p.sku_id = b.sku.id
  LEFT JOIN ({{CUENTAS_SQL}}) a ON a.ba = b.billing_account_id
  WHERE b.export_time >= TIMESTAMP '{{USO_INI}}' AND b.export_time < TIMESTAMP '{{EXPORT_FIN}}'
    AND b.usage_start_time >= TIMESTAMP '{{USO_INI}}' AND b.usage_start_time < TIMESTAMP '{{USO_FIN}}'
    AND b.cost_type = 'regular'
    AND b.resource.name IS NOT NULL
    AND ((p.sku_id IS NOT NULL AND b.service.description IN ('Compute Engine', 'Cloud SQL'))
      -- renglones de licencia de Marketplace de equipos de red (el servicio lleva el nombre del producto)
      OR REGEXP_CONTAINS(LOWER(b.service.description), r'forti|palo alto|vm-series|check point|cloudguard|sophos|pfsense|netgate|barracuda|big-ip|netscaler|aviatrix|cisco|juniper|vsrx'))
),
x AS (
  SELECT cliente, cuenta, proyecto, recurso,
    MAX(IF(elegible, servicio, NULL)) AS servicio,
    MAX(IF(elegible, NULL, servicio)) AS producto_red,
    STRING_AGG(DISTINCT IF(elegible, detalle, NULL), ' + ' ORDER BY IF(elegible, detalle, NULL)) AS detalle,
    MAX(IF(elegible, region, NULL)) AS region,
    COUNT(DISTINCT IF(elegible AND lista_usd > 0, hora, NULL)) AS horas_con_uso,
    SUM(IF(elegible, lista_usd, 0)) AS lista_usd,
    SUM(IF(elegible, pagado_usd, 0)) AS pagado_usd,
    SUM(IF(elegible, sud_usd, 0)) AS sud_usd,
    SUM(IF(elegible AND en_modelo_cud, lista_usd, 0)) - SUM(IF(elegible AND NOT en_modelo_cud, cud_usd, 0)) AS cubierto_usd,
    SUM(IF(elegible, 0, pagado_usd)) AS licencia_red_usd,
    SUM(IF(elegible, lista_usd * (1 - r1), 0)) AS ah1_usd,
    SUM(IF(elegible, lista_usd * (1 - r3), 0)) AS ah3_usd
  FROM r
  GROUP BY 1, 2, 3, 4
  HAVING lista_usd > 0
),
t AS (
  SELECT *,
    LEAST(lista_usd, GREATEST(0, cubierto_usd)) AS ya_cubierto_usd,
    1 - SAFE_DIVIDE(LEAST(lista_usd, GREATEST(0, cubierto_usd)), lista_usd) AS libre_frac,
    CASE WHEN servicio = 'Cloud SQL' THEN NULL
         WHEN producto_red IS NOT NULL THEN producto_red
         WHEN REGEXP_CONTAINS(LOWER(recurso), r'(^|[-_])fgt|fortigate|fortinet|fortiweb|fortimanager|fortianalyzer|pfsense|palo-?alto|checkpoint|cloudguard|sophos|big-?ip|netscaler|vsrx|ngfw|firewall|(^|[-_])fw([-_0-9]|$)') THEN 'por nombre'
    END AS marca_red
  FROM x
)
SELECT cliente, cuenta, proyecto, recurso,
  CASE WHEN servicio = 'Cloud SQL' THEN 'Cloud SQL' WHEN marca_red IS NOT NULL THEN 'equipo de red' ELSE 'VM' END AS tipo,
  marca_red, detalle, region,
  ROUND(100 * horas_con_uso / {{HORAS}}, 1) AS horas_con_uso_pct,
  IF(horas_con_uso >= 0.95 * {{HORAS}}, 'si', 'no') AS siempre_prendido,
  ROUND(lista_usd, 2) AS lista_usd,
  ROUND(pagado_usd, 2) AS pagado_usd,
  ROUND(sud_usd, 2) AS sud_usd,
  ROUND(ya_cubierto_usd, 2) AS ya_cubierto_usd,
  ROUND(licencia_red_usd, 2) AS licencia_red_usd,
  ROUND(GREATEST(0, libre_frac * (ah1_usd + sud_usd)), 2) AS ahorro_1a_usd,
  ROUND(GREATEST(0, libre_frac * (ah3_usd + sud_usd)), 2) AS ahorro_3a_usd
FROM t
WHERE lista_usd >= 5 OR marca_red IS NOT NULL
ORDER BY cliente, lista_usd DESC
