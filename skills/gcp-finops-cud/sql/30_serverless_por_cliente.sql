-- POTENCIAL SERVERLESS por cliente: qué tanto del cómputo en VM podría evaluarse para moverse a Cloud Run.
-- Tokens: TABLA_DETALLE, CUENTAS_SQL, USO_INI, USO_FIN, EXPORT_FIN. Pensada para un mes. Solo lectura.
-- Los precios de referencia de este encabezado son una foto de lista (us-central1); revisarlos antes de citarlos.
-- Da un TECHO, no un ahorro: la facturación dice cuántas horas estuvo encendida una VM, no cuánta CPU usó.
-- Regla de referencia (precios de lista de cloud_pricing_export al 2026-11-19, us-central1): 1 vCPU + 4 GiB cuesta por hora 0.0335 USD en E2,
--   0.0486 en N2, y en Cloud Run activo 0.1224 (cobro por solicitud) o 0.0936 (cobro por instancia). Contra E2, Cloud Run conviene solo si la carga
--   está activa menos de 27 % del tiempo (por solicitud) o 36 % (por instancia); contra N2, 40 % y 52 %.
--   Apagarse de noche no basta: Cloud Run con cobro por instancia encendido 14 h al día cuesta 1.31 USD, más que la VM E2 encendida 24 h (0.80)
--   o con apagado programado de 14 h (0.47). El ahorro viene del cobro por solicitud: menos de ~6.5 h efectivas de proceso al día contra E2.
-- Para convertir el techo en ahorro hacen falta las métricas de CPU del cliente (Cloud Monitoring o Recommender).
-- Regla del compromiso (CUD flexible, documentación de Cloud Run al 2026-11-21): el compromiso se paga las 24 horas, así que sobre un servicio
--   que se apaga solo conviene si está encendido más de 72 % del tiempo (1 año, 28 %) o 54 % (3 años, 46 %); en cobro por solicitud y
--   funciones el descuento es 17 %. Por eso se compromete el PISO del gasto por hora, nunca el pico. El CUD flexible es una sola bolsa con
--   Compute Engine y GKE: si el cliente tiene VMs 24x7, ellas consumen el compromiso mientras Cloud Run está en cero.
--
-- Qué mide:
--   1) Adopción actual: gasto en Cloud Run + Cloud Run Functions + instancias de App Engine contra el gasto en vCPU y memoria de VMs.
--      serverless_min_instancia_usd = parte de serverless que se paga por mantener instancias mínimas encendidas (no se apaga).
--      Perfil por hora del serverless actual (dice si de verdad se apaga y cuánto se podría comprometer):
--        serverless_horas_con_gasto_pct = horas del mes en que hubo cargo de serverless (100 = nunca llega a cero)
--        serverless_piso_usd_hora       = gasto por hora que casi nunca baja (percentil 5 de las horas; 0 si se apaga más de 5 % del mes)
--        serverless_comprometible_pct   = parte del gasto serverless que cubre ese piso; el resto es variable y no conviene comprometerlo
--   2) Lo que NO es candidato (por VM, usando resource.name): nodos de GKE, Spot/Preemptible, VMs con licencia de Windows o SQL Server y VMs con GPU.
--   3) Perfil de encendido de las VMs candidatas, según horas encendidas entre su primera y última hora del mes:
--        efimera      : vivió menos de 48 horas (ya es elástica: autoescalado o trabajos por lotes)
--        intermitente : encendida menos de 30 % de su vida en el mes (ya se apaga; candidata natural a Cloud Run o Cloud Run Jobs)
--        parcial      : encendida de 30 a 95 %
--        24x7         : encendida 95 % o más (aquí solo las métricas de CPU dicen si conviene)
--      candidata_chica_24x7_usd = VMs 24x7 de 2 vCPU o menos, que suelen ser servicios web o APIs pequeñas.
--
-- Los montos son a precio de lista de vCPU y memoria (sin discos, red ni licencias).
WITH r AS (
  SELECT
    IFNULL(a.cliente, CONCAT('cuenta ', b.billing_account_id)) AS cliente,
    b.billing_account_id AS cuenta,
    b.service.description AS servicio,
    b.sku.description AS sku,
    b.resource.global_name AS recurso,
    b.usage_start_time AS hora,
    b.usage.pricing_unit AS unidad,
    b.usage.amount_in_pricing_unit AS uso,
    b.cost / b.currency_conversion_rate AS costo_usd,
    b.cost_at_list / b.currency_conversion_rate AS lista_usd,
    EXISTS (SELECT 1 FROM UNNEST(b.labels) l WHERE l.key IN ('goog-gke-node', 'goog-k8s-cluster-name')) AS es_gke
  FROM `{{TABLA_DETALLE}}` b
  LEFT JOIN ({{CUENTAS_SQL}}) a ON a.ba = b.billing_account_id
  WHERE b.export_time >= TIMESTAMP '{{USO_INI}}' AND b.export_time < TIMESTAMP '{{EXPORT_FIN}}'
    AND b.usage_start_time >= TIMESTAMP '{{USO_INI}}' AND b.usage_start_time < TIMESTAMP '{{USO_FIN}}'
    AND b.cost_type = 'regular'
),
gasto AS (
  SELECT cliente, COUNT(DISTINCT cuenta) AS cuentas,
    SUM(costo_usd) AS gasto_usd,
    SUM(IF(servicio = 'Compute Engine' AND REGEXP_CONTAINS(sku, r'Instance (Core|Ram)') AND NOT REGEXP_CONTAINS(sku, r'^Commitment'), lista_usd, 0)) AS vm_total_usd,
    SUM(IF(servicio IN ('Cloud Run', 'Cloud Run Functions', 'Cloud Functions') OR (servicio = 'App Engine' AND REGEXP_CONTAINS(sku, r'Instance')), lista_usd, 0)) AS serverless_usd,
    SUM(IF(servicio IN ('Cloud Run', 'Cloud Run Functions', 'Cloud Functions') AND REGEXP_CONTAINS(sku, r'Min.Instance'), lista_usd, 0)) AS serverless_min_instancia_usd
  FROM r GROUP BY 1
),
-- Perfil por hora del serverless actual: horas con cargo y piso por hora
mes AS (SELECT COUNT(DISTINCT hora) AS horas FROM r),
sl_hora AS (
  SELECT cliente, hora, SUM(lista_usd) AS usd
  FROM r
  WHERE servicio IN ('Cloud Run', 'Cloud Run Functions', 'Cloud Functions') OR (servicio = 'App Engine' AND REGEXP_CONTAINS(sku, r'Instance'))
  GROUP BY 1, 2
  HAVING usd > 0
),
sl AS (
  SELECT h.cliente,
    SAFE_DIVIDE(COUNT(*), ANY_VALUE(m.horas)) AS horas_con_gasto,
    IF(COUNT(*) >= 0.95 * ANY_VALUE(m.horas), APPROX_QUANTILES(h.usd, 20)[OFFSET(1)], 0) AS piso_usd_hora,
    ANY_VALUE(m.horas) AS horas_mes
  FROM sl_hora h CROSS JOIN mes m
  GROUP BY 1
),
-- Una fila por VM: solo renglones de Compute Engine que traen nombre de recurso
vm AS (
  SELECT cliente, recurso,
    SUM(IF(REGEXP_CONTAINS(sku, r'Instance (Core|Ram)'), lista_usd, 0)) AS vm_usd,
    COUNT(DISTINCT IF(REGEXP_CONTAINS(sku, r'Instance Core'), hora, NULL)) AS horas_encendida,
    TIMESTAMP_DIFF(MAX(IF(REGEXP_CONTAINS(sku, r'Instance Core'), hora, NULL)), MIN(IF(REGEXP_CONTAINS(sku, r'Instance Core'), hora, NULL)), HOUR) + 1 AS horas_de_vida,
    SAFE_DIVIDE(SUM(IF(REGEXP_CONTAINS(sku, r'Instance Core') AND unidad = 'h', uso, 0)), COUNT(DISTINCT IF(REGEXP_CONTAINS(sku, r'Instance Core'), hora, NULL))) AS vcpus,
    LOGICAL_OR(es_gke) AS es_gke,
    LOGICAL_OR(REGEXP_CONTAINS(sku, r'Spot|Preemptible')) AS es_spot,
    -- Solo licencias con costo: las imágenes gratuitas (Debian, Ubuntu...) también traen un renglón "Licensing Fee" en cero
    SUM(IF(REGEXP_CONTAINS(sku, r'Licensing Fee'), lista_usd, 0)) > 0 AS con_licencia,
    LOGICAL_OR(REGEXP_CONTAINS(sku, r'GPU')) AS con_gpu
  FROM r
  WHERE servicio = 'Compute Engine' AND recurso IS NOT NULL AND NOT REGEXP_CONTAINS(sku, r'^Commitment')
  GROUP BY 1, 2
  HAVING vm_usd > 0 AND horas_encendida > 0
),
vm2 AS (
  SELECT *,
    CASE WHEN es_gke THEN 'gke' WHEN con_gpu THEN 'gpu' WHEN con_licencia THEN 'licencia' WHEN es_spot THEN 'spot' ELSE 'candidata' END AS grupo,
    CASE WHEN horas_de_vida < 48 THEN 'efimera'
         WHEN SAFE_DIVIDE(horas_encendida, horas_de_vida) >= 0.95 THEN '24x7'
         WHEN SAFE_DIVIDE(horas_encendida, horas_de_vida) >= 0.30 THEN 'parcial'
         ELSE 'intermitente' END AS perfil
  FROM vm
),
vmc AS (
  SELECT cliente,
    COUNT(*) AS vms,
    SUM(vm_usd) AS vm_usd,
    SUM(IF(grupo = 'gke', vm_usd, 0)) AS vm_gke_usd,
    SUM(IF(grupo = 'gpu', vm_usd, 0)) AS vm_gpu_usd,
    SUM(IF(grupo = 'licencia', vm_usd, 0)) AS vm_licencia_usd,
    SUM(IF(grupo = 'spot', vm_usd, 0)) AS vm_spot_usd,
    COUNTIF(grupo = 'candidata') AS vms_candidatas,
    SUM(IF(grupo = 'candidata', vm_usd, 0)) AS candidata_usd,
    SUM(IF(grupo = 'candidata' AND perfil = 'efimera', vm_usd, 0)) AS candidata_efimera_usd,
    SUM(IF(grupo = 'candidata' AND perfil = 'intermitente', vm_usd, 0)) AS candidata_intermitente_usd,
    SUM(IF(grupo = 'candidata' AND perfil = 'parcial', vm_usd, 0)) AS candidata_parcial_usd,
    SUM(IF(grupo = 'candidata' AND perfil = '24x7', vm_usd, 0)) AS candidata_24x7_usd,
    COUNTIF(grupo = 'candidata' AND perfil = '24x7' AND vcpus <= 2) AS vms_chicas_24x7,
    SUM(IF(grupo = 'candidata' AND perfil = '24x7' AND vcpus <= 2, vm_usd, 0)) AS candidata_chica_24x7_usd
  FROM vm2 GROUP BY 1
)
SELECT g.cliente, g.cuentas,
  ROUND(g.gasto_usd, 2) AS gasto_usd_mes,
  ROUND(g.vm_total_usd, 2) AS vm_vcpu_ram_usd,
  ROUND(g.vm_total_usd - IFNULL(v.vm_usd, 0), 2) AS vm_sin_detalle_usd,
  ROUND(g.serverless_usd, 2) AS serverless_usd,
  ROUND(g.serverless_min_instancia_usd, 2) AS serverless_min_instancia_usd,
  ROUND(100 * SAFE_DIVIDE(g.serverless_usd, g.serverless_usd + g.vm_total_usd), 1) AS adopcion_serverless_pct,
  ROUND(100 * s.horas_con_gasto, 1) AS serverless_horas_con_gasto_pct,
  ROUND(s.piso_usd_hora, 4) AS serverless_piso_usd_hora,
  ROUND(100 * SAFE_DIVIDE(s.piso_usd_hora * s.horas_mes, g.serverless_usd), 1) AS serverless_comprometible_pct,
  IFNULL(v.vms, 0) AS vms,
  ROUND(IFNULL(v.vm_gke_usd, 0), 2) AS no_candidata_gke_usd,
  ROUND(IFNULL(v.vm_gpu_usd, 0), 2) AS no_candidata_gpu_usd,
  ROUND(IFNULL(v.vm_licencia_usd, 0), 2) AS no_candidata_licencia_usd,
  ROUND(IFNULL(v.vm_spot_usd, 0), 2) AS no_candidata_spot_usd,
  IFNULL(v.vms_candidatas, 0) AS vms_candidatas,
  ROUND(IFNULL(v.candidata_usd, 0), 2) AS candidata_usd,
  ROUND(IFNULL(v.candidata_efimera_usd, 0), 2) AS candidata_efimera_usd,
  ROUND(IFNULL(v.candidata_intermitente_usd, 0), 2) AS candidata_intermitente_usd,
  ROUND(IFNULL(v.candidata_parcial_usd, 0), 2) AS candidata_parcial_usd,
  ROUND(IFNULL(v.candidata_24x7_usd, 0), 2) AS candidata_24x7_usd,
  IFNULL(v.vms_chicas_24x7, 0) AS vms_chicas_24x7,
  ROUND(IFNULL(v.candidata_chica_24x7_usd, 0), 2) AS candidata_chica_24x7_usd,
  ROUND(100 * SAFE_DIVIDE(IFNULL(v.candidata_usd, 0), g.gasto_usd), 1) AS techo_candidato_pct_del_gasto
FROM gasto g
LEFT JOIN vmc v USING (cliente)
LEFT JOIN sl s USING (cliente)
WHERE g.gasto_usd >= 10
ORDER BY candidata_usd DESC, g.gasto_usd DESC
