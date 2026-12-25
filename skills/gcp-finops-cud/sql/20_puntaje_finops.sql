-- PUNTAJE FINOPS del periodo por cliente: cobertura de CUD x utilización del compromiso.
-- Tokens: TABLA_DETALLE, TABLA_PRECIOS, FECHA_PRECIOS, CUENTAS_SQL, USO_INI, USO_FIN, EXPORT_FIN. Pensada para un mes. Solo lectura.
--   cobertura   = 100 x gasto cubierto por CUD / gasto elegible, a precio de lista.
--   utilización = 100 x compromiso usado / compromiso comprado (en USD de cargo de compromiso).
--   puntaje     = cobertura x utilización / 100. Sin compromisos: cobertura 0, utilización sin dato, puntaje 0.
-- Cómo se ve cada tipo de compromiso en el reseller:
--   CUD por gasto  : cargo en SKU "<Programa> Committed Use Discounts - ... N Year"; lo usado llega como crédito FEE_UTILIZATION_OFFSET sobre ese cargo.
--   CUD por recurso: cargo en SKU "Commitment v1: <familia> Cpu|Ram ... for N Year" (uso = unidades comprometidas por hora);
--                    lo usado llega como crédito COMMITTED_USAGE_DISCOUNT sobre el uso (vale el precio de lista de lo cubierto).
--                    Se convierte a unidades con el precio de lista por unidad de cada SKU y se compara contra lo comprometido, vCPU y memoria por separado.
--   Los SKU "Committed Use Discount Premium for ... Custom" son un sobreprecio, no un compromiso: se ignoran.
WITH elegibles AS (
  SELECT sku.id AS sku_id,
    ANY_VALUE((SELECT MAX(REGEXP_EXTRACT(c.consumption_model_display_name, r'^(.*) - [13] Year$')) FROM UNNEST(consumption_model_prices) c)) AS programa
  FROM `{{TABLA_PRECIOS}}`
  WHERE _PARTITIONDATE = DATE '{{FECHA_PRECIOS}}'
  GROUP BY 1
  HAVING programa IS NOT NULL
),
r AS (
  SELECT
    IFNULL(a.cliente, CONCAT('cuenta ', b.billing_account_id)) AS cliente,
    b.billing_account_id AS cuenta,
    b.sku.id AS sku_id,
    b.usage.pricing_unit AS unidad,
    CASE WHEN REGEXP_CONTAINS(b.sku.description, r'Committed Use Discounts - ') THEN 'cargo_gasto'
         WHEN REGEXP_CONTAINS(b.sku.description, r'^Commitment( v1)?: ') THEN 'cargo_recurso'
         WHEN STARTS_WITH(b.sku.description, 'Committed Use Discount Premium') THEN 'premium'
         ELSE 'uso' END AS tipo,
    e.programa,
    IFNULL(b.consumption_model.description, 'Default') != 'Default' AS en_modelo_cud,
    b.usage.amount_in_pricing_unit AS uso,
    b.cost / b.currency_conversion_rate AS costo_usd,
    b.cost_at_list / b.currency_conversion_rate AS lista_usd,
    IFNULL((SELECT SUM(cr.amount / b.currency_conversion_rate) FROM UNNEST(b.credits) cr WHERE cr.type LIKE 'COMMITTED_USAGE_DISCOUNT%'), 0) AS credito_cud_usd,
    IFNULL((SELECT SUM(cr.amount / b.currency_conversion_rate) FROM UNNEST(b.credits) cr WHERE cr.type = 'FEE_UTILIZATION_OFFSET'), 0) AS fee_offset_usd
  FROM `{{TABLA_DETALLE}}` b
  LEFT JOIN elegibles e ON e.sku_id = b.sku.id
  LEFT JOIN ({{CUENTAS_SQL}}) a ON a.ba = b.billing_account_id
  WHERE b.export_time >= TIMESTAMP '{{USO_INI}}' AND b.export_time < TIMESTAMP '{{EXPORT_FIN}}'
    AND b.usage_start_time >= TIMESTAMP '{{USO_INI}}' AND b.usage_start_time < TIMESTAMP '{{USO_FIN}}'
    AND b.cost_type = 'regular'
    AND (e.sku_id IS NOT NULL
      OR REGEXP_CONTAINS(b.sku.description, r'Committed Use Discounts - |^Commitment( v1)?: '))
),
-- Cobertura
cobertura AS (
  SELECT cliente,
    COUNT(DISTINCT cuenta) AS cuentas,
    SUM(lista_usd) AS elegible_usd,
    SUM(IF(en_modelo_cud, lista_usd, 0)) AS cubierto_gasto_usd,
    GREATEST(0, LEAST(SUM(IF(en_modelo_cud, 0, lista_usd)), -SUM(IF(en_modelo_cud, 0, credito_cud_usd)))) AS cubierto_recurso_usd
  FROM r WHERE tipo = 'uso' AND programa IS NOT NULL
  GROUP BY 1
),
-- CUD por recurso: unidades cubiertas por SKU = crédito / precio de lista por unidad
cubierto_unidades AS (
  SELECT cliente, IF(unidad = 'h', 'cpu', 'ram') AS recurso, SUM(unidades) AS unidades_cubiertas
  FROM (
    SELECT cliente, sku_id, unidad, SAFE_DIVIDE(-SUM(credito_cud_usd), SAFE_DIVIDE(SUM(lista_usd), SUM(uso))) AS unidades
    FROM r WHERE tipo = 'uso' AND NOT en_modelo_cud
    GROUP BY 1, 2, 3
    HAVING SUM(credito_cud_usd) < 0
  )
  GROUP BY 1, 2
),
comprometido_unidades AS (
  SELECT cliente, IF(unidad = 'h', 'cpu', 'ram') AS recurso, SUM(uso) AS unidades_comprometidas, SUM(costo_usd) AS cargo_usd
  FROM r WHERE tipo = 'cargo_recurso'
  GROUP BY 1, 2
),
util_recurso AS (
  SELECT c.cliente,
    SUM(c.cargo_usd) AS cargo_recurso_usd,
    SUM(c.cargo_usd * LEAST(1, IFNULL(SAFE_DIVIDE(u.unidades_cubiertas, c.unidades_comprometidas), 0))) AS usado_recurso_usd
  FROM comprometido_unidades c LEFT JOIN cubierto_unidades u USING (cliente, recurso)
  GROUP BY 1
),
util_gasto AS (
  SELECT cliente, SUM(costo_usd) AS cargo_gasto_usd, LEAST(SUM(costo_usd), -SUM(fee_offset_usd)) AS usado_gasto_usd
  FROM r WHERE tipo = 'cargo_gasto'
  GROUP BY 1
),
junto AS (
  SELECT cliente, c.cuentas,
    IFNULL(c.elegible_usd, 0) AS elegible_usd,
    IFNULL(c.cubierto_gasto_usd, 0) + IFNULL(c.cubierto_recurso_usd, 0) AS cubierto_usd,
    IFNULL(g.cargo_gasto_usd, 0) + IFNULL(ur.cargo_recurso_usd, 0) AS compromiso_comprado_usd,
    IFNULL(g.usado_gasto_usd, 0) + IFNULL(ur.usado_recurso_usd, 0) AS compromiso_usado_usd,
    IFNULL(g.cargo_gasto_usd, 0) AS cargo_gasto_usd, IFNULL(ur.cargo_recurso_usd, 0) AS cargo_recurso_usd
  FROM cobertura c
  FULL JOIN util_gasto g USING (cliente)
  FULL JOIN util_recurso ur USING (cliente)
)
SELECT cliente, cuentas,
  ROUND(elegible_usd, 2) AS elegible_usd_mes,
  ROUND(elegible_usd * 12) AS elegible_usd_anualizado,
  ROUND(cubierto_usd, 2) AS cubierto_usd_mes,
  ROUND(compromiso_comprado_usd, 2) AS compromiso_comprado_usd_mes,
  ROUND(compromiso_comprado_usd - compromiso_usado_usd, 2) AS compromiso_sin_usar_usd_mes,
  IF(cargo_gasto_usd > 0 AND cargo_recurso_usd > 0, 'gasto+recurso', IF(cargo_gasto_usd > 0, 'gasto', IF(cargo_recurso_usd > 0, 'recurso', ''))) AS tipo_cud,
  CAST(ROUND(100 * IFNULL(SAFE_DIVIDE(cubierto_usd, elegible_usd), 0)) AS INT64) AS cobertura,
  CAST(ROUND(100 * SAFE_DIVIDE(compromiso_usado_usd, compromiso_comprado_usd)) AS INT64) AS utilizacion,
  CAST(ROUND(100 * IFNULL(SAFE_DIVIDE(cubierto_usd, elegible_usd), 0) * IFNULL(SAFE_DIVIDE(compromiso_usado_usd, compromiso_comprado_usd), 0)) AS INT64) AS puntaje_finops
FROM junto
WHERE elegible_usd >= 3 OR compromiso_comprado_usd > 0
ORDER BY elegible_usd DESC
