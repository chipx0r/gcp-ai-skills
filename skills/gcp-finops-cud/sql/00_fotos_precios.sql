-- Últimas fotos (particiones) de la tabla de precios, para elegir FECHA_PRECIOS.
-- Tokens: TABLA_PRECIOS. Solo lectura.
SELECT _PARTITIONDATE AS foto, COUNT(*) AS skus
FROM `{{TABLA_PRECIOS}}`
WHERE _PARTITIONDATE >= DATE_SUB(CURRENT_DATE(), INTERVAL 90 DAY)
GROUP BY 1
ORDER BY 1 DESC
LIMIT 10
