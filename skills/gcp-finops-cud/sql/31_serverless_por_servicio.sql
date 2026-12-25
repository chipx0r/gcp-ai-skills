-- PERFIL POR HORA de cada servicio, job y función de Cloud Run: cuál se apaga de verdad a cero y cuál paga por estar despierto.
-- Tokens: TABLA_DETALLE, CUENTAS_SQL, USO_INI, USO_FIN, EXPORT_FIN. Pensada para un mes. Solo lectura.
-- Complementa 30_serverless_por_cliente (que da el perfil por cliente): aquí hay una fila por recurso (resource.global_name), así un cliente con varios
-- servicios ya no esconde los que sí se apagan.
--
-- Qué mide por recurso:
--   modo                  : servicio por solicitud, servicio por instancia, job, función o worker pool (sale de los SKU).
--   usd_mes               : gasto del mes a precio de lista (CPU, memoria, solicitudes y red del recurso).
--   min_instancia_usd     : parte que se paga por instancias mínimas ociosas (es el "siempre prendido" del servicio).
--   horas_con_cargo_pct   : horas del mes con algún cargo. 100 = nunca llegó a cero. En un servicio por solicitud sin instancia mínima
--                           solo hay cargo cuando atiende peticiones, así que este dato es su apagado real.
--   horas_con_proceso_pct : horas del mes en que hubo CPU activa (atendiendo peticiones o corriendo), sin contar la ociosa.
--   vcpu_activas_promedio : vCPU-segundos activos entre los segundos del mes. Es cuántas vCPU estuvieron ocupadas en promedio.
--   actividad_pct         : CPU activa entre CPU activa más ociosa de instancia mínima. Solo aplica si hay instancia mínima:
--                           dice qué parte del tiempo la instancia despierta sí trabajó.
--   piso_usd_hora         : gasto por hora que casi nunca baja (percentil 5 de las horas; 0 si se apaga más de 5 % del mes).
--   comprometible_pct     : parte del gasto que cubre ese piso (lo único que conviene meter a un CUD flexible).
--   lectura               : conclusión corta para revisar con el cliente.
--
-- Reglas de referencia (ver encabezado de 30_serverless_por_cliente): el CUD flexible se paga las 24 horas, por eso solo se compromete el piso;
--   el tiempo ocioso de instancia mínima solo recibe 17 % de descuento y cuesta más que una VM E2 del mismo tamaño.
-- No incluye App Engine (no trae un recurso por servicio comparable). Solo recursos con 1 USD o más en el mes.
WITH r AS (
  SELECT
    IFNULL(a.cliente, CONCAT('cuenta ', b.billing_account_id)) AS cliente,
    b.project.id AS proyecto,
    b.resource.global_name AS recurso,
    b.sku.description AS sku,
    b.usage_start_time AS hora,
    b.usage.unit AS unidad,
    b.usage.amount AS uso,
    b.cost_at_list / b.currency_conversion_rate AS lista_usd
  FROM `{{TABLA_DETALLE}}` b
  LEFT JOIN ({{CUENTAS_SQL}}) a ON a.ba = b.billing_account_id
  WHERE b.export_time >= TIMESTAMP '{{USO_INI}}' AND b.export_time < TIMESTAMP '{{EXPORT_FIN}}'
    AND b.usage_start_time >= TIMESTAMP '{{USO_INI}}' AND b.usage_start_time < TIMESTAMP '{{USO_FIN}}'
    AND b.cost_type = 'regular'
    AND b.service.description IN ('Cloud Run', 'Cloud Run Functions', 'Cloud Functions')
    AND b.resource.global_name IS NOT NULL
),
mes AS (SELECT COUNT(DISTINCT hora) AS horas FROM r),
-- Una fila por recurso y hora
rh AS (
  SELECT cliente, proyecto, recurso, hora,
    SUM(lista_usd) AS usd,
    SUM(IF(REGEXP_CONTAINS(sku, r'Min.Instance'), lista_usd, 0)) AS min_usd,
    SUM(IF(REGEXP_CONTAINS(sku, r'CPU') AND NOT REGEXP_CONTAINS(sku, r'Min.Instance') AND unidad = 'seconds', uso, 0)) AS cpu_activa_s,
    SUM(IF(REGEXP_CONTAINS(sku, r'CPU') AND REGEXP_CONTAINS(sku, r'Min.Instance') AND unidad = 'seconds', uso, 0)) AS cpu_ociosa_s,
    LOGICAL_OR(REGEXP_CONTAINS(sku, r'Instance-based')) AS por_instancia
  FROM r GROUP BY 1, 2, 3, 4
),
rec AS (
  SELECT h.cliente, h.proyecto, h.recurso,
    ANY_VALUE(m.horas) AS horas_mes,
    SUM(h.usd) AS usd,
    SUM(h.min_usd) AS min_usd,
    COUNTIF(h.usd > 0) AS horas_con_cargo,
    COUNTIF(h.cpu_activa_s > 0) AS horas_con_proceso,
    SUM(h.cpu_activa_s) AS cpu_activa_s,
    SUM(h.cpu_ociosa_s) AS cpu_ociosa_s,
    LOGICAL_OR(h.por_instancia) AS por_instancia,
    IF(COUNTIF(h.usd > 0) >= 0.95 * ANY_VALUE(m.horas), APPROX_QUANTILES(IF(h.usd > 0, h.usd, NULL), 20)[OFFSET(1)], 0) AS piso_usd_hora
  FROM rh h CROSS JOIN mes m
  GROUP BY 1, 2, 3
  HAVING usd >= 1
),
rec2 AS (
  SELECT *,
    REGEXP_EXTRACT(recurso, r'/locations/([^/]+)/') AS region,
    REGEXP_EXTRACT(recurso, r'/([^/]+)$') AS nombre,
    CASE REGEXP_EXTRACT(recurso, r'/(services|jobs|functions|workerPools)/[^/]+$')
      WHEN 'jobs' THEN 'job' WHEN 'functions' THEN 'función' WHEN 'workerPools' THEN 'worker pool'
      ELSE IF(por_instancia, 'servicio por instancia', 'servicio por solicitud') END AS modo
  FROM rec
)
SELECT cliente, proyecto, region, nombre, modo,
  ROUND(usd, 2) AS usd_mes,
  ROUND(min_usd, 2) AS min_instancia_usd,
  ROUND(100 * SAFE_DIVIDE(horas_con_cargo, horas_mes), 1) AS horas_con_cargo_pct,
  ROUND(100 * SAFE_DIVIDE(horas_con_proceso, horas_mes), 1) AS horas_con_proceso_pct,
  ROUND(SAFE_DIVIDE(cpu_activa_s, horas_mes * 3600), 3) AS vcpu_activas_promedio,
  IF(cpu_ociosa_s > 0, ROUND(100 * SAFE_DIVIDE(cpu_activa_s, cpu_activa_s + cpu_ociosa_s), 1), NULL) AS actividad_pct,
  ROUND(piso_usd_hora, 4) AS piso_usd_hora,
  ROUND(100 * SAFE_DIVIDE(piso_usd_hora * horas_mes, usd), 1) AS comprometible_pct,
  CASE
    WHEN modo = 'job' THEN 'job: corre y termina'
    WHEN SAFE_DIVIDE(min_usd, usd) >= 0.5 THEN 'paga por estar despierto: revisar instancia mínima'
    WHEN modo = 'servicio por instancia' AND horas_con_cargo >= 0.95 * horas_mes THEN 'siempre encendido por instancia: comparar contra VM y CUD'
    WHEN horas_con_cargo < 0.5 * horas_mes THEN 'se apaga a cero más de la mitad del mes'
    WHEN horas_con_cargo < 0.95 * horas_mes THEN 'se apaga a cero parte del mes'
    WHEN min_usd > 0 THEN 'tráfico continuo con instancia mínima'
    ELSE 'tráfico continuo sin instancia mínima'
  END AS lectura
FROM rec2
ORDER BY usd DESC
