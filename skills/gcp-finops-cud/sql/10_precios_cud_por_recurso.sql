-- PRECIOS: vCPU y memoria bajo demanda contra los SKU "Commitment v1" a 1 y 3 años, por familia, en una zona de precios.
-- Sirve para sacar el % de descuento del CUD por recurso de cada familia y compararlo con el flexible.
-- Solo lee la tabla de precios (costo mínimo). Tokens: TABLA_PRECIOS, FECHA_PRECIOS, ZONA_PRECIOS (por ejemplo Americas).
-- Solo lectura.
SELECT sku.description AS sku, pricing_unit,
  (SELECT MAX(t.usd_amount) FROM UNNEST(list_price.tiered_rates) t) AS lista_usd,
  (SELECT MAX((SELECT MAX(t.usd_amount) FROM UNNEST(c.list_price.tiered_rates) t)) FROM UNNEST(consumption_model_prices) c WHERE c.consumption_model_display_name = 'Compute Flexible CUD - 1 Year') AS flex_1a_usd,
  (SELECT MAX((SELECT MAX(t.usd_amount) FROM UNNEST(c.list_price.tiered_rates) t)) FROM UNNEST(consumption_model_prices) c WHERE c.consumption_model_display_name = 'Compute Flexible CUD - 3 Year') AS flex_3a_usd
FROM `{{TABLA_PRECIOS}}`
WHERE _PARTITIONDATE = DATE '{{FECHA_PRECIOS}}' AND service.description = 'Compute Engine'
  AND (REGEXP_CONTAINS(sku.description, r'^Commitment v1: .*(Cpu|Ram|Core) in {{ZONA_PRECIOS}} for [13] Year$')
    OR REGEXP_CONTAINS(sku.description, r'^(E2|N2|N2D AMD|N4|N4A|C3|C3D|C4|G2|N1 Predefined|Compute optimized)( Custom)?( Instance)? (Core|Ram) running in {{ZONA_PRECIOS}}$')
    OR sku.description IN ('Custom Instance Core running in {{ZONA_PRECIOS}}', 'Custom Instance Ram running in {{ZONA_PRECIOS}}'))
ORDER BY sku
