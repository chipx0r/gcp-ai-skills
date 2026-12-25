-- DESPERDICIO del periodo por cliente: compromisos sin usar, reservaciones sin usar, IP sin usar y conceptos por revisar.
-- Tokens: TABLA_DETALLE, CUENTAS_SQL, USO_INI, USO_FIN, EXPORT_FIN, HORAS. Pensada para un mes. Solo lectura.
-- Definición de la FinOps Foundation: desperdicio es cualquier uso o costo de recursos que no aporta valor a la organización.
-- Con la facturación sola se puede PROBAR una parte y solo SEÑALAR otra; por eso hay dos grupos:
--
--   DESPERDICIO COMPROBADO (se pagó y no se usó; la facturación lo demuestra):
--     compromiso_sin_usar  : cargo de CUD que no cubrió ningún uso (FinOps lo llama "vacancy"). Misma lógica de 20_puntaje_finops:
--                            CUD por gasto = cargo menos crédito FEE_UTILIZATION_OFFSET; CUD por recurso = unidades comprometidas menos unidades cubiertas.
--     reservacion_sin_usar : capacidad reservada de Compute Engine que nadie ocupó (system label compute.googleapis.com/is_unused_reservation = true).
--     ip_sin_usar          : IP estática externa reservada y no asignada (SKU "Static Ip Charge"; Google la cobra al doble que una en uso).
--
--   POR REVISAR (cargos que suelen esconder desperdicio, pero la facturación no dice si el recurso se usa):
--     snapshots_imagenes   : snapshots de disco, papelera de snapshots, imágenes e imágenes de máquina.
--     red_cargo_fijo       : túneles VPN, reglas de reenvío de balanceadores, proxies, Cloud NAT y endpoints de Private Service Connect, que cobran por hora aunque no pase tráfico.
--
--   NO se ve en la facturación (hace falta Recommender o métricas de uso): VMs ociosas o sobradas, discos sin conectar, bases de datos sin conexiones.
WITH r AS (
  SELECT
    IFNULL(a.cliente, CONCAT('cuenta ', b.billing_account_id)) AS cliente,
    b.billing_account_id AS cuenta,
    b.sku.id AS sku_id,
    b.usage.pricing_unit AS unidad,
    CASE WHEN REGEXP_CONTAINS(b.sku.description, r'Committed Use Discounts - ') THEN 'cargo_gasto'
         WHEN REGEXP_CONTAINS(b.sku.description, r'^Commitment( v1)?: ') THEN 'cargo_recurso'
         ELSE 'uso' END AS tipo,
    CASE
      WHEN EXISTS (SELECT 1 FROM UNNEST(b.system_labels) sl WHERE sl.key = 'compute.googleapis.com/is_unused_reservation' AND sl.value = 'true') THEN 'reservacion_sin_usar'
      WHEN b.sku.description = 'Static Ip Charge' THEN 'ip_sin_usar'
      WHEN REGEXP_CONTAINS(b.sku.description, r'^(Storage PD Snapshot|Snapshot Recycle Bin Storage|Storage Machine Image|Storage Image)') OR REGEXP_CONTAINS(b.sku.description, r'Instant Snapshot data storage') THEN 'snapshots_imagenes'
      WHEN REGEXP_CONTAINS(b.sku.description, r'Cloud VPN Tunnel|Forwarding Rule (Minimum|Additional)|Proxy Instance Charge|Cloud Nat Gateway Uptime|Private Service Connect .*End Point') THEN 'red_cargo_fijo'
      ELSE NULL END AS senal,
    IFNULL(b.consumption_model.description, 'Default') != 'Default' AS en_modelo_cud,
    b.usage.amount_in_pricing_unit AS uso,
    b.cost / b.currency_conversion_rate AS costo_usd,
    b.cost_at_list / b.currency_conversion_rate AS lista_usd,
    IFNULL((SELECT SUM(cr.amount / b.currency_conversion_rate) FROM UNNEST(b.credits) cr WHERE cr.type LIKE 'COMMITTED_USAGE_DISCOUNT%'), 0) AS credito_cud_usd,
    IFNULL((SELECT SUM(cr.amount / b.currency_conversion_rate) FROM UNNEST(b.credits) cr WHERE cr.type = 'FEE_UTILIZATION_OFFSET'), 0) AS fee_offset_usd
  FROM `{{TABLA_DETALLE}}` b
  LEFT JOIN ({{CUENTAS_SQL}}) a ON a.ba = b.billing_account_id
  WHERE b.export_time >= TIMESTAMP '{{USO_INI}}' AND b.export_time < TIMESTAMP '{{EXPORT_FIN}}'
    AND b.usage_start_time >= TIMESTAMP '{{USO_INI}}' AND b.usage_start_time < TIMESTAMP '{{USO_FIN}}'
    AND b.cost_type = 'regular'
),
gasto AS (
  SELECT cliente, COUNT(DISTINCT cuenta) AS cuentas,
    SUM(costo_usd) AS gasto_usd,
    SUM(IF(senal = 'reservacion_sin_usar', lista_usd, 0)) AS reservacion_sin_usar_usd,
    SUM(IF(senal = 'ip_sin_usar', lista_usd, 0)) AS ip_sin_usar_usd,
    SUM(IF(senal = 'ip_sin_usar', uso, 0)) / {{HORAS}} AS ips_sin_usar_promedio,
    SUM(IF(senal = 'snapshots_imagenes', lista_usd, 0)) AS snapshots_imagenes_usd,
    SUM(IF(senal = 'red_cargo_fijo', lista_usd, 0)) AS red_cargo_fijo_usd
  FROM r GROUP BY 1
),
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
vac_recurso AS (
  SELECT c.cliente, SUM(c.cargo_usd) AS cargo_usd,
    SUM(c.cargo_usd * (1 - LEAST(1, IFNULL(SAFE_DIVIDE(u.unidades_cubiertas, c.unidades_comprometidas), 0)))) AS sin_usar_usd
  FROM comprometido_unidades c LEFT JOIN cubierto_unidades u USING (cliente, recurso)
  GROUP BY 1
),
vac_gasto AS (
  SELECT cliente, SUM(costo_usd) AS cargo_usd, GREATEST(0, SUM(costo_usd) + SUM(fee_offset_usd)) AS sin_usar_usd
  FROM r WHERE tipo = 'cargo_gasto'
  GROUP BY 1
)
SELECT g.cliente, g.cuentas,
  ROUND(g.gasto_usd, 2) AS gasto_usd_mes,
  ROUND(IFNULL(vg.cargo_usd, 0) + IFNULL(vr.cargo_usd, 0), 2) AS compromiso_comprado_usd,
  ROUND(IFNULL(vg.sin_usar_usd, 0) + IFNULL(vr.sin_usar_usd, 0), 2) AS compromiso_sin_usar_usd,
  ROUND(g.reservacion_sin_usar_usd, 2) AS reservacion_sin_usar_usd,
  ROUND(g.ip_sin_usar_usd, 2) AS ip_sin_usar_usd,
  ROUND(g.ips_sin_usar_promedio, 1) AS ips_sin_usar_promedio,
  ROUND(IFNULL(vg.sin_usar_usd, 0) + IFNULL(vr.sin_usar_usd, 0) + g.reservacion_sin_usar_usd + g.ip_sin_usar_usd, 2) AS desperdicio_comprobado_usd,
  ROUND(100 * SAFE_DIVIDE(IFNULL(vg.sin_usar_usd, 0) + IFNULL(vr.sin_usar_usd, 0) + g.reservacion_sin_usar_usd + g.ip_sin_usar_usd, g.gasto_usd), 2) AS desperdicio_comprobado_pct,
  ROUND(g.snapshots_imagenes_usd, 2) AS por_revisar_snapshots_imagenes_usd,
  ROUND(g.red_cargo_fijo_usd, 2) AS por_revisar_red_cargo_fijo_usd,
  ROUND(100 * SAFE_DIVIDE(g.snapshots_imagenes_usd + g.red_cargo_fijo_usd, g.gasto_usd), 2) AS por_revisar_pct
FROM gasto g
LEFT JOIN vac_gasto vg USING (cliente)
LEFT JOIN vac_recurso vr USING (cliente)
WHERE g.gasto_usd >= 10
ORDER BY desperdicio_comprobado_usd DESC, g.gasto_usd DESC
