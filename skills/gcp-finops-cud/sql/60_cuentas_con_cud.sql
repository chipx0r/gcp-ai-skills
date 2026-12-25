-- QUIÉN YA TIENE CUD: cuentas con uso bajo un modelo de consumo CUD (Cloud SQL CUD, Compute Flexible CUD, ...),
-- con créditos CUD clásicos o con cargos de compromiso, desde USO_INI.
-- El uso cubierto por un CUD por gasto NO aparece como crédito: aparece como modelo de consumo. Por eso se revisan las tres señales.
-- Sirve para no proponer un CUD nuevo a quien ya tiene uno (archivo --ya-con-cud de finops_cud.py propuesta).
-- Basta con pocos días recientes: pasar --desde con una fecha cercana para que sea barata.
-- Tokens: TABLA_DETALLE, CUENTAS_SQL, USO_INI. Solo lectura.
SELECT
  IFNULL(a.cliente, CONCAT('cuenta ', b.billing_account_id)) AS cliente,
  b.billing_account_id AS cuenta,
  b.service.description AS servicio,
  IFNULL(b.consumption_model.description, 'Default') AS modelo_consumo,
  ROUND(SUM(b.cost_at_list / b.currency_conversion_rate), 2) AS lista_usd,
  ROUND(SUM(b.cost / b.currency_conversion_rate), 2) AS costo_usd,
  ROUND(SUM((SELECT SUM(cr.amount / b.currency_conversion_rate) FROM UNNEST(b.credits) cr WHERE cr.type LIKE 'COMMITTED%')), 2) AS credito_cud_usd,
  ROUND(SUM(IF(b.sku.description LIKE 'Commitment%', b.cost / b.currency_conversion_rate, 0)), 2) AS cargo_compromiso_usd
FROM `{{TABLA_DETALLE}}` b
LEFT JOIN ({{CUENTAS_SQL}}) a ON a.ba = b.billing_account_id
WHERE b.export_time >= TIMESTAMP '{{USO_INI}}'
  AND b.usage_start_time >= TIMESTAMP '{{USO_INI}}'
GROUP BY 1, 2, 3, 4
HAVING modelo_consumo != 'Default' OR credito_cud_usd < 0 OR cargo_compromiso_usd > 0
ORDER BY cliente, servicio, modelo_consumo
