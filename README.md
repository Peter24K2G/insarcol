# Flujo reproducible: Subsidencia con Sentinel-1 InSAR + MintPy (WSL/Linux)

Este repositorio es un **esqueleto ejecutable y reproducible** para estimar y analizar subsidencia (deformación LOS y, opcionalmente, aproximación vertical) usando:

- Descarga de Sentinel-1 desde **ASF** (requiere **NASA Earthdata**)
- Preprocesamiento interferométrico (elige una ruta)
  - A) **SLC → ISCE/topsStack → MintPy** (máximo control)
  - B) **ARIA GUNW / HyP3 → MintPy** (arranque rápido)
- Series temporales con **MintPy** (`smallbaselineApp.py`)
- Exportación a GeoTIFF/CSV y QA científico

> Nota: MintPy hace la inversión de series temporales; **no genera interferogramas desde SLC**. Por eso este workflow separa “preprocesamiento interferométrico” y “MintPy time-series”.

## CLI ejecutable (nuevo): `insarcol`

Estamos encapsulando este workflow en un CLI para poder repetirlo con **nuevas AOIs en Colombia** con menos fricción (y con opciones tipo “1 adquisición por mes” y sin depender del NAS).

### Repositorio oficial del módulo

- https://github.com/Peter24K2G/insarcol

### Ejecución portable

Opciones recomendadas para usar `insarcol` en distintos equipos:

1) Instalación aislada con `pipx`:

- `pipx install git+https://github.com/Peter24K2G/insarcol.git`

2) Contenedor Docker (CLI portable):

- `docker build -t insarcol:0.2.0 .`
- `docker run --rm insarcol:0.2.0 --help`

Guía completa en:

- `docs/PORTABLE_EXECUTION.md`

### Instalar el CLI (modo editable)

Desde la raíz del repo:

- `pip install -e .`

Esto instala el comando `insarcol`.

### Comandos iniciales

1) Crear archivos de AOI desde bbox (lon/lat):

- `insarcol aoi-create --name puerto_wilches --bbox -74.2 7.2 -73.6 7.9`

2) Preparar ISCE2 (generar `run_files/` con topsStack):

- `insarcol isce-prepare \
  --aoi puerto_wilches --orbit DESC --path-number 69 \
  --stack-dir /path/to/slc_zips \
  --dem /path/to/dem.tif \
  --bbox -74.2 7.2 -73.6 7.9 \
  --monthly --monthly-strategy grace --monthly-target-day 15 \
  --execute`

Notas:
- `--monthly-strategy grace` elige, para cada mes, la adquisición más cercana al día objetivo (`--monthly-target-day`, default 15).
- La referencia temporal se fuerza a la **fecha más antigua** disponible (se guarda como `ref_date`).
- Se escribe un archivo de metadatos en el run dir de ISCE: `insarcol_runmeta.json` (incluye fechas seleccionadas y meses faltantes).

3) Ejecutar MintPy apuntando al run dir de ISCE:

- `insarcol mintpy-run --isce-run-dir work/isce2/puerto_wilches_DESC_path69/topsStack`

4) Exportar `displacement_timeseries.nc` (con máscara de huella, fuera de huella → NaN):

- `insarcol export-timeseries \
  --mintpy-workdir work/mintpy_isce \
  --isce-run-dir work/isce2/puerto_wilches_DESC_path69/topsStack`

### Un solo comando (nuevo): `insarcol run`

Pipeline completo (descarga → ISCE → MintPy → NetCDF), con opción de “1 adquisición por mes”:

- `insarcol run \
  --aoi puerto_wilches \
  --bbox -74.2 7.2 -73.6 7.9 \
  --start 2021-01-01 --end 2024-12-31 \
  --orbit DESC --path-number 69 \
  --dem /path/to/dem.tif \
  --monthly --monthly-strategy grace --monthly-target-day 15`

Antes de correr (recomendado):
- `insarcol preflight --aoi puerto_wilches --bbox -74.2 7.2 -73.6 7.9 --start 2014-01-01 --end 2025-12-31 --orbit DESC --path-number 69 --dem /path/to/dem.tif --monthly --monthly-strategy grace --monthly-target-day 15`

Esto valida:
- Conda envs ejecutables
- Credenciales en `~/.netrc`
- Cobertura mensual estimada desde ASF (sin descargar)
- Inventario local de ZIPs (si existen)
- Búsqueda de errores recurrentes en logs

Notas:
- Por defecto crea carpetas por AOI/orbita/path y un tag del tipo `topsStack_monthly-grace15_last24`.
- Para liberar disco al final (destructivo), añade `--clean-isce --yes-clean`.
- Para probar sin ejecutar nada: añade `--dry-run`.

Sobre referencia temporal y cobertura:
- El NetCDF exportado incluye `ref_date` explícito (no solo “relative to REF_DATE”).
- El export también copia (si existe) `months_missing` y resumen de cobertura desde `insarcol_runmeta.json`.

Opcional (automatización completa de ISCE):

- Ejecutar `run_files/run_01..run_16` automáticamente:
  - `insarcol isce-run --isce-run-dir work/isce2/puerto_wilches_DESC_path69/topsStack_monthly-median_last24 --start 1 --end 16`

Opcional (sin NAS / liberar disco):

- Borrar intermediarios grandes de ISCE (conservador; requiere confirmación):
  - `insarcol isce-clean --isce-run-dir work/isce2/puerto_wilches_DESC_path69/topsStack_monthly-median_last24 --dry-run`
  - `insarcol isce-clean --isce-run-dir work/isce2/puerto_wilches_DESC_path69/topsStack_monthly-median_last24 --yes`

Notas:
- Aún estamos generalizando el pipeline completo (descarga→ISCE→MintPy→NetCDF) en un solo comando.
- ISCE2 requiere credenciales de Copernicus Dataspace (normalmente en `~/.netrc`) para descargar órbitas.

## 0) Requisitos

- Linux o WSL2 (recomendado).
- Miniconda (ya instalado en este WSL).
- Espacio en disco: decenas a cientos de GB según AOI y periodo.

En WSL:
- Trabaja en el filesystem Linux (por ejemplo `~/insar-mintpy-workflow`), evita `/mnt/c` por I/O.

## 1) Crear entorno Conda

1. Crear el env (con `mamba` si está disponible):

- `cd ~/insar-mintpy-workflow`
- `conda env create -f config/environment.yml`
- `conda activate insar-mintpy`

2. Verificar:

- `mintpy --help`
- `smallbaselineApp.py -h`

Si hay problemas con HDF5 en WSL, ver sección “Tips WSL” abajo.

## 2) Definir AOI y periodo

- Guarda tu AOI en `data/aoi/aoi.geojson` (polígono) o edita `config/aoi.example.geojson`.
- Decide:
  - órbita: ASC o DESC (mantén consistencia)
  - track / relativeOrbit (ideal)
  - periodo (mínimo 1–2 años para tendencias lentas)

## 3) Descargar Sentinel-1 SLC desde ASF

### 3.1 Configurar Earthdata (recomendado: .netrc)

Crea `~/.netrc` con permisos estrictos:

- `machine urs.earthdata.nasa.gov login TU_USUARIO password TU_PASSWORD`
- `chmod 600 ~/.netrc`

### 3.2 Descarga automatizada (Python)

- `conda activate insar-mintpy`
- `python scripts/asf_download_slc.py --help`

Ejemplo (rellena bbox/dates y opcionalmente `--relative-orbit`):

- `python scripts/asf_download_slc.py \
    --bbox -99.5 19.0 -98.8 19.7 \
    --start 2021-01-01 --end 2024-12-31 \
    --orbit ASC \
    --out data/sentinel1_slc`

## 3b) Guardar datos en un NAS (WSL)

Si tienes mucho volumen (SLC 2014–2025 puede ser varios TiB), es normal guardar **raw data** en un NAS.

Recomendación práctica:
- Guardar **descargas SLC** en NAS.
- Mantener `work/` (ISCE/MintPy) en el filesystem Linux local (`/home/...`) por rendimiento.

### Opción 1: NAS mapeado como letra en Windows

Si Windows tiene el NAS mapeado como una unidad (por ejemplo `Z:`), WSL a veces lo expone como `/mnt/z`.

- `scripts/nas_quick_check.sh`

### Opción 2: Montar NAS por SMB/CIFS en WSL

1) Crea credenciales (no las guardes en el repo):

- Copia `config/nas_smb.credentials.example` a `~/.smbcredentials-nas`
- `chmod 600 ~/.smbcredentials-nas`

2) Monta el share:

- `scripts/mount_nas_cifs.sh //SERVIDOR/SHARE /mnt/nas ~/.smbcredentials-nas`

3) Descarga SLC al NAS:

- `python scripts/asf_download_slc.py ... --out /mnt/nas/insar/sentinel1_slc`

Nota: en NAS/HDDs de red, HDF5 locking/I/O pueden ser problemáticos para MintPy; por eso se recomienda ejecutar el procesamiento en local y solo almacenar raw + outputs finales en NAS.

## 4) Preprocesamiento interferométrico (elige ruta)

### Ruta A) Sentinel-1 SLC → ISCE (topsStack) → MintPy

- Objetivo: producir `merged/interferograms/*/*.unw` + `*.cor` + `*.unw.conncomp` + geometría (DEM/ángulos).
- Luego usar `config/mintpy.smallbaseline.isce.cfg` y ejecutar MintPy en `work/mintpy_isce`.

Arranque recomendado (preparación, sin procesar aún):

- Preparar listas de SLCs descargados:
  - `bash scripts/prepare_isce2_stack.sh /RUTA/AL/STACK_ZIPS work/isce2/mi_stack 24`
  - Esto valida que no existan `.part` y escribe `slc_zips_all.txt` + un subset (útil para un smoke test).

> Nota importante: el stack Bogotá DESC path69 (2014–2025) puede ser **~TiB**. El preprocesamiento ISCE suele ir mejor en disco local (`/home/...`) y luego copiar resultados al NAS.

### Ruta B) ARIA GUNW / ARIA-tools → MintPy

- Objetivo: producir stacks VRT (`unwrapStack.vrt`, `cohStack.vrt`, `connCompStack.vrt`) + geometría.
- Usa `config/mintpy.smallbaseline.aria.cfg` y ejecuta en `work/mintpy_aria`.

> Este repo incluye templates de MintPy para ambas rutas. La parte de ISCE/ARIA/HyP3 puede variar según tu instalación/infra.

## 5) Ejecutar MintPy (time-series)

Ejemplo (ISCE):

- `mkdir -p work/mintpy_isce && cd work/mintpy_isce`
- `smallbaselineApp.py ../../config/mintpy.smallbaseline.isce.cfg`

Productos típicos:
- `inputs/ifgramStack.h5`, `inputs/geometryGeo.h5` (o `geometryRadar.h5`)
- `timeseries.h5`, `velocity.h5`, `temporalCoherence.h5`, `maskTempCoh.h5`

## 6) Visualizar y exportar

- Mapa de velocidad: `view.py velocity.h5`
- Series temporales: `tsview.py timeseries.h5`
- Exportar GeoTIFF: `save_gdal.py velocity.h5`
- Exportar CSV de un punto: `python scripts/extract_timeseries_csv.py --help`

## Tips WSL (I/O y HDF5)

Si ves errores de locking o rendimiento:

- Mantén todo el proyecto bajo `~/`.
- Exporta variables antes de ejecutar MintPy:
  - `export HDF5_USE_FILE_LOCKING=FALSE`
  - `export VRT_SHARED_SOURCE=0`

## Siguiente paso

Dime:
1) AOI (bbox o polígono) y periodo exactos, y si quieres ASC o DESC.
2) Si prefieres ruta A (SLC→ISCE) o ruta B (ARIA/HyP3→MintPy).

Con eso adapto los templates y los scripts a tu caso real (track/orbit, subset, referencia, máscaras y QA).

### Atajo: Bogotá DESC path69 (ya descargado)

- Guía verbose: [docs/next_step_bogota_desc69.md](docs/next_step_bogota_desc69.md)
- Script para arrancar ISCE2 (genera `run_files`, no procesa aún):
  - `bash scripts/start_isce2_bogota_desc69.sh 24`
  - (Si quieres log completo con errores): `bash scripts/start_isce2_bogota_desc69.sh 24 2>&1 | tee work/isce2/bogota_desc69/start_isce2_bogota_desc69.log`
