# Corre un paso local de finops_cud.py (oleada-resumen, familia-grupos, propuesta) sobre CSV ya descargados.
# No usa BigQuery ni la sesión del cliente: levanta un contenedor de un solo uso (--rm, sin red) solo para tener Python.
#
#   analizar.ps1 -Comando oleada-resumen -Archivos @{ oleada = 'C:\ruta\oleada.csv' } -SalidaDir C:\ruta
#   analizar.ps1 -Comando familia-grupos -Archivos @{ familia = '...csv'; resumen = '...\oleada_resumen_por_cliente.csv' } -SalidaDir C:\ruta
#   analizar.ps1 -Comando propuesta -Archivos @{ lista = '...csv'; detalle = '...csv'; 'ya-con-cud' = '...csv' } -SalidaDir C:\ruta -Extra '--dias 92'
param(
    [Parameter(Mandatory)][ValidateSet('oleada-resumen', 'familia-grupos', 'propuesta')][string]$Comando,
    [Parameter(Mandatory)][hashtable]$Archivos,
    [Parameter(Mandatory)][string]$SalidaDir,
    [string]$Extra = '',
    [string]$Imagen = 'gcr.io/google.com/cloudsdktool/google-cloud-cli:slim'
)
$ErrorActionPreference = 'Stop'
if ($Extra -notmatch '^[\w\s\.\-\|=]*$') { throw '-Extra solo admite opciones simples (letras, números, guiones, puntos y |).' }
$stage = Join-Path $env:TEMP ('finops_' + [guid]::NewGuid().ToString('N'))
try {
    New-Item -ItemType Directory -Force (Join-Path $stage 'in'), (Join-Path $stage 'out') | Out-Null
    Copy-Item (Join-Path $PSScriptRoot 'finops_cud.py') $stage
    $a = ''
    foreach ($k in $Archivos.Keys) {
        if ($k -notmatch '^[a-z\-]+$') { throw "Nombre de entrada inválido: $k" }
        Copy-Item (Resolve-Path $Archivos[$k]).Path (Join-Path $stage "in\$k.csv")
        $a += " --$k /w/in/$k.csv"
    }
    $bash = 'PY=$(gcloud info --format="value(basic.python_location)" 2>/dev/null); "$PY" /w/finops_cud.py ' + "$Comando$a --out-dir /w/out $Extra".Replace('|', '\|')
    docker run --rm --network none -v "${stage}:/w" $Imagen bash -c $bash
    if ($LASTEXITCODE -ne 0) { throw "finops_cud.py $Comando terminó con error." }
    New-Item -ItemType Directory -Force $SalidaDir | Out-Null
    Copy-Item (Join-Path $stage 'out\*') $SalidaDir -Force
    "Archivos en $SalidaDir"
}
finally {
    if (Test-Path $stage) { Remove-Item $stage -Recurse -Force -Confirm:$false }
}
