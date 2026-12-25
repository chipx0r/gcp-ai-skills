-- Mapa de cuentas vacío: cada cuenta de facturación queda como su propio cliente ("cuenta <id>").
-- La capa del cliente lo reemplaza con su propio mapa: una fila por cuenta con ba, cliente y dominio.
SELECT * FROM UNNEST(ARRAY<STRUCT<ba STRING, cliente STRING, dominio STRING>>[])
