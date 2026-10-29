# Referencia de comandos

> Traducción al español de [docs/CLI.md](../CLI.md). La versión en inglés es la de referencia: si
> las dos difieren, vale la inglesa.

Cada punto de entrada ejecutable del repositorio. **Corra todos los comandos desde la raíz del
repositorio.** Las rutas de configuración, las rutas `data/…` y el `sys.path` de los scripts suponen
que la raíz es el directorio de trabajo.

Para una ronda de producción solo necesita el primer comando. Los demás son los pasos que ese
comando ejecuta, y cada uno se puede correr por separado.

| Comando | Propósito | Escribe en |
|---|---|---|
| [`run_round.py`](#run_roundpy) | **Todo:** controles previos, actualizar todos los datos, pronosticar, comparar con el WEO, instantánea | `data/` (mediante los pasos) + `<diag_dir>/<run_id>/` |
| [`pipeline.py`](#pipelinepy) | Solo pronóstico, con los datos que ya están en `data/` | `<diag_dir>/<run_id>/` |
| [`scripts/rebuild_report.py`](#scriptsrebuild_reportpy) | Reconstruye el informe y las tablas de una corrida desde `results.pkl` (sin volver a pronosticar) | esa carpeta de corrida |
| [`scripts/refresh_hub.py`](#scriptsrefresh_hubpy) | Actualización de las cachés de IPC y expectativas de DDE-Data-Hub según su antigüedad (sin correo) | DDE-Data-Hub `data/cache/…`, `data/curated/expectations_12m.*` |
| [`scripts/refresh_cpi_from_sources.py`](#scriptsrefresh_cpi_from_sourcespy) | Columnas de país del IPC: tabla de IPC de DDE-Data-Hub (recientes, oficiales primero) + historia de CEPALSTAT | `data/lac_cpi.xlsx` (+ respaldo) |
| [`scripts/refresh_gdp_from_sources.py`](#scriptsrefresh_gdp_from_sourcespy) | PIB desde QNEA del FMI + CEPALSTAT, todo desestacionalizado | `data/lac_gdp.xlsx` (+ respaldo) |
| [`scripts/refresh_expectations_from_hub.py`](#scriptsrefresh_expectations_from_hubpy) | Expectativas de inflación a 12 meses (`cpi_exp`) | `data/lac_exog.xlsx` (+ respaldo) |
| [`scripts/fetch_er_yoy.py`](#scriptsfetch_er_yoypy) | Variación interanual del tipo de cambio desde Yahoo Finance | `data/lac_exog.xlsx` (sin borrar, + respaldo) |
| [`scripts/fetch_global_exog.py`](#scriptsfetch_global_exogpy) | Covariables globales desde FRED + Fed de Nueva York | `data/lac_exog.xlsx` (sin borrar, + respaldo) |
| [`scripts/fetch_country_exog.py`](#scriptsfetch_country_exogpy) | Covariables de país desde FRED + la API SDMX del FMI | `data/lac_exog.xlsx` (sin borrar, + respaldo) |
| [`scripts/weo_scatter_report.py`](#scriptsweo_scatter_reportpy) | Gráfico "nuestro pronóstico frente al WEO del FMI" a partir de una corrida existente | `weo_comparison.html` junto al archivo de entrada |

---

## `run_round.py`

```bash
python run_round.py --config configs/cpi.yaml --dry-run
```

```bash
python run_round.py --config configs/cpi.yaml
```

```bash
python run_round.py --config configs/gdp.yaml
```

| Opción | Por defecto | Significado |
|---|---|---|
| `--config RUTA` | obligatoria | `configs/cpi.yaml` o `configs/gdp.yaml` |
| `--dry-run` | no | Corre cada paso de datos en modo de vista previa (no escribe nada) y se detiene antes de pronosticar |
| `--skip-data` | no | Omite los pasos de actualización/descarga y pronostica con los datos que ya están en `data/` |
| `--adopt-new-covariates` | no | Permite a los descargadores **agregar** columnas y hojas de covariables nuevas. Por defecto solo actualizan las columnas que ya existen en el libro, para que el conjunto de covariables candidatas nunca cambie en silencio entre rondas |
| `--no-hub-refresh` | no | IPC: omite los pasos de DDE-Data-Hub (actualización de cachés y reconstrucción de la tabla); usa el Hub tal como está |
| `--force-hub` | no | IPC: actualiza las cachés del Hub y reconstruye su tabla aunque estén al día (gasta descargas de Alphacast) |
| `--hub-etl-max-age-hours N` | `12` | IPC: reconstruye la tabla del Hub (su ETL) solo si tiene más de N horas |
| `--max-hub-age-days N` | `35` | IPC: se detiene si la tabla de IPC de DDE-Data-Hub sigue teniendo más de N días después de los pasos del Hub |
| `--allow-stale-hub` | no | IPC: continúa a pesar de una tabla del Hub desactualizada |

**Pasos.** Los pasos esenciales detienen la ronda si fallan; los demás avisan, y la ronda sigue con
los valores anteriores.

| # | Paso | IPC | PIB | Esencial |
|---|---|---|---|---|
| 1 | Controles previos: libros de insumos no abiertos en Excel; cambios sin confirmar en `data/` (solo aviso) | ✓ | ✓ | sí |
| 2 | `refresh_hub.py`: cachés de IPC + expectativas de DDE-Data-Hub, solo si están desactualizadas, nunca envía correo | ✓ | | no |
| 2″ | ETL del Hub (`python -m src.etl.run_etl --no-email --no-load`, en la copia del Hub): reconstruye la tabla publicada del Hub, la fuente de IPC del pronóstico. Solo si la tabla tiene más de `--hub-etl-max-age-hours` | ✓ | | no |
| 2′ | Control de antigüedad de la tabla de IPC del Hub (se detiene si supera `--max-hub-age-days`) | ✓ | | sí |
| 2a | `refresh_cpi_from_sources.py` | ✓ | | sí |
| 2b | `refresh_gdp_from_sources.py` | | ✓ | sí |
| 2c | `refresh_expectations_from_hub.py` | ✓ | | no |
| 2d | `fetch_er_yoy.py`, `fetch_global_exog.py`, `fetch_country_exog.py` (`--existing-only` salvo con `--adopt-new-covariates`) | ✓ | ✓ | no |
| 3 | `pipeline.main`: países, medianas regionales de abajo hacia arriba + benchmark, informe, Excel | ✓ | ✓ | sí |
| 4 | `weo_scatter_report.py` sobre el `forecasts.xlsx` de esta corrida | ✓ | | no |
| 5 | Instantánea: `inputs/` (configuración + libros objetivo y exógeno), `manifest.json` (commit de git, MD5 de los insumos, estado de los pasos), `round.log` | ✓ | ✓ | — |

**Código de salida:** `0` todo bien, `1` detenida (falló un paso esencial), `2` terminó con avisos.
Un script de paso que sale con `2` (terminó, pero señaló algo para revisar, como una respuesta
truncada de CEPALSTAT) se muestra como WARN y la ronda continúa.
Dos avisos comunes son una descarga no esencial fallida y países que faltan en la corrida. Los
cambios sin confirmar en `data/` también son un aviso, esperado justo después de una actualización y
antes de su commit.

**DDE-Data-Hub se actualiza por usted** (pasos 2 y 2″), así que no hay nada que correr antes en el
repositorio del Hub. El paso del ETL escribe los archivos curados del Hub (`data/curated/`) y su
marca de corrida, pero no envía correo ni escribe el libro de SharePoint; lo carga la próxima
corrida normal del Hub. Vea [`scripts/refresh_hub.py`](#scriptsrefresh_hubpy).

---

## `pipeline.py`

```bash
python pipeline.py --config configs/cpi.yaml
```

| Opción | Obligatoria | Significado |
|---|---|---|
| `--config RUTA` | sí | Configuración YAML. Use `configs/cpi.yaml` o `configs/gdp.yaml` (vea [CONFIG.md](CONFIG.md)) |

**Qué hace:**
1. Carga la configuración.
2. Descarga los pronósticos del WEO del FMI. No es fatal: si falla, imprime `[WEO] fetch failed`.
3. Llama a `run_country` para cada país. Un país que lanza una excepción se registra y queda como
   `None`. Para IPC con `global_model.enabled`, luego ajusta un modelo con todos los países y lo mezcla
   50/50 en el pronóstico y el backtest del ensamble de cada país (`apply_global`, vea
   [CONFIG.md](CONFIG.md#global_model)).
4. Construye los pronósticos regionales como la mediana de abajo hacia arriba de los pronósticos de
   país (`aggregate_regions`).
5. Salvo con `regional_benchmark: false`, pronostica directamente cada serie de mediana regional y
   evalúa en backtest el de abajo hacia arriba, el directo y el ingenuo. Es solo referencia
   (`add_regional_benchmark`, vea [CONFIG.md](CONFIG.md#regional_benchmark)).
6. Para IPC con `scenarios` configurado, recalcula las medianas regionales con las trayectorias de
   país de cada escenario (`add_scenarios`, vea [CONFIG.md](CONFIG.md#scenarios)).
7. Escribe el informe y el volcado en Excel.

**Lee:** `paths.data` y `exog.exog_data_path`, más la API DataMapper del FMI para el WEO. Para IPC
lee también las columnas `md_*`, pero **solo para informar** cuán lejos está nuestra mediana
observada de la publicada por la CEPAL (`md_check`).

**Escribe:** `<paths.diag_dir>/<AAAA-MM-DD_HHMM>/`: `<cpi|gdp>_report_<fecha>.html`,
`<cpi|gdp>_forecast_tables_<fecha>.xlsx`, `forecasts.xlsx` (nombre fijo, lo leen los scripts),
`results.pkl`. Una segunda corrida en el mismo minuto recibe el sufijo `_2` en vez de sobrescribir.

**Notas:**
- El indicador del WEO viene de `target.weo_indicator`: `PCPIPCH` para IPC y `NGDP_RPCH` para PIB.
- La salida de la consola es extensa. `run_round.py` la guarda en `round.log`. Si corre
  `pipeline.py` directamente, rediríjala a algún lugar que git ignore, por ejemplo
  `> outputs/diagnostics/cpi_run.log 2>&1`.

---

## `passthrough.py`

Estima cuánto mueve la inflación del IPC una subida duradera del petróleo o una depreciación de la
moneda, con una regresión (un ARDL) por país, y escribe su propio informe. Es independiente del
pronóstico y no lo modifica.

```bash
python passthrough.py --config configs/cpi.yaml
python passthrough.py --config configs/cpi.yaml --countries BRA CHL MEX
python passthrough.py --config configs/cpi.yaml --oil-shock 30 --fx-shock 15
python passthrough.py --config configs/cpi.yaml --forecast-run outputs/diagnostics/cpi/2026-10-27_1557
```

| Opción | Valor por defecto | Significado |
|---|---|---|
| `--config` | obligatoria | Configuración de IPC (la de PIB se rechaza) |
| `--countries` | todos los de la configuración | Subconjunto a estimar |
| `--oil-shock` | `20` | Variación porcentual del Brent, mantenida desde el mes 1 |
| `--fx-shock` | `10` | Depreciación porcentual frente al USD, mantenida desde el mes 1 |
| `--forecast-run` | la corrida `<diag_dir>/<AAAA-MM-DD_HHMM>` más reciente con `results.pkl` | Corrida de pronóstico cuyos pronósticos publicados desplazan las cifras regionales |

**Lee:** `paths.data` (IPC interanual), `global_M_raw` (Brent, DXY, VIX, alimentos) y `{ISO}_M_raw`
(`er`) del libro de exógenas, y el `results.pkl` de la corrida de pronóstico. No estima los países de
`force_naive` ni los de inflación media superior a `passthrough.max_mean_inflation` (ARG, CUB, HTI,
SUR) ([CONFIG.md](CONFIG.md#passthrough)); aplica `truncate_from`. Las monedas cuya variación a 12
meses tiene una DE menor de 2 pp se tratan como de paridad fija y no reciben choque cambiario.

**Cifras regionales**: el pronóstico publicado desplazado por la trayectoria del efecto de cada
país, luego la misma mediana de abajo hacia arriba del pronóstico, menos la mediana publicada. Se
usa la estimación propia del país aunque no sea confiable (cero si apunta en la dirección
contraria); las monedas que se mueven demasiado poco para medirse reciben cero; los países de
alta inflación no estimados toman la trayectoria típica, que nunca cambia una mediana regional. El rango del 80% de cada cifra regional (en `results.pkl`,
y dibujado como bigotes en el gráfico regional del informe) repite el cálculo con 200 extracciones de coeficientes por país.

**Escribe** `<paths.diag_dir>/passthrough_<AAAA-MM-DD_HHMM>/`: `cpi_passthrough_<fecha>.html`
(un resumen breve, un gráfico regional, gráficos de petróleo y de moneda, y un anexo plegado: cifras
por país, qué estimaciones son confiables y por qué, comparación con estudios publicados, método), `passthrough.xlsx` (hojas `passthrough`, `paths`, `regional`) y
`results.pkl`. Tarda unos minutos para todos los países. El modelo y las tres pruebas detrás de la
calificación están en [ARQUITECTURA.md](ARQUITECTURA.md) y en el docstring de `src/passthrough.py`.

---

## `scripts/rebuild_report.py`

Reconstruye el informe y las tablas de pronóstico (`<cpi|gdp>_report_<fecha>.html`,
`<cpi|gdp>_forecast_tables_<fecha>.xlsx`) de una corrida existente a partir de su `results.pkl`, sin
volver a pronosticar. Úselo después de cambiar el diseño del informe.

```bash
python scripts/rebuild_report.py outputs/diagnostics/cpi/2026-10-15_0930
```

Sin argumento, usa la corrida más reciente que tenga `results.pkl`. Las corridas anteriores al
2026-10-15 no lo tienen; vuelva a pronosticarlas una vez con `run_round.py --skip-data`.

---

## `scripts/refresh_hub.py`

Actualiza las cachés de DDE-Data-Hub que este flujo lee, y **solo cuando están desactualizadas**,
para no gastar descargas de Alphacast en datos que no pueden haber cambiado. Llama directamente a las
funciones de descarga del propio Hub. **Nunca corre `report.py` y nunca envía correo**: como
protección, reemplaza los módulos de correo del Hub por versiones vacías que lanzan un error si algo
las llama. El Hub debe compartir este entorno de Python (el base de Miniconda).

```bash
python scripts/refresh_hub.py --dry-run
```

| Opción | Por defecto | Significado |
|---|---|---|
| `--dry-run` | no | Imprime el plan y `Alphacast downloads planned: N`; no llama a ninguna API paga ni escribe nada |
| `--min-age-days N` | `3` | Nunca vuelve a descargar una caché con menos de esta antigüedad |
| `--max-age-days N` | `7` | Vuelve a descargar una caché desactualizada como máximo con esta frecuencia |
| `--force` | no | Ignora las reglas de antigüedad (la caché de 1 día del propio Hub para el IPC sigue vigente) |
| `--hub-root RUTA` | `$DDE_HUB_ROOT`, si no `C:/DS_ML/CEPAL/DDE-Data-Hub` | Copia del Hub |

| Caché del Hub | Costo | Se descarga cuando |
|---|---|---|
| IPC, Alphacast 46004 | 1 descarga | La caché tiene al menos `--min-age-days` **y**, o bien tiene al menos `--max-age-days`, o CEPALSTAT (gratis) ya tiene un mes más nuevo para algún país |
| Expectativas COL 6355, MEX 37017, PER 5977 | 1 descarga cada una | El último mes de la caché es anterior al mes calendario anterior **y** la caché tiene al menos `--max-age-days`. Si un conjunto sigue atrasado justo después de descargarlo, es Alphacast el que está atrasado, así que se reintenta cada semana y no en cada corrida |
| Expectativas BRA (Focus del BCB), CHL (BCCh) | gratis | En cada corrida |

Después de descargar, vuelve a curar `data/curated/expectations_12m.parquet` a partir de las cachés.
Una descarga fallida se informa, y siguen en uso los valores anteriores en caché (código de salida 2).

**Escribe (en DDE-Data-Hub):**
- `data/cache/46004_LAC_5/…` y `data/cache/{6355,37017,5977,bcb_focus_exp12m,bcch_exp12m}/…`;
- `data/curated/expectations_12m.{parquet,csv}`.

---

## `scripts/refresh_cpi_from_sources.py`

Actualiza las 33 columnas de país de `data/lac_cpi.xlsx` (inflación IPC, % interanual) desde dos
fuentes:

| Fuente | Rol | Notas |
|---|---|---|
| Tabla de IPC de **DDE-Data-Hub** (`PRE_IPC_M` en `data/curated/master_long.parquet`) | **Últimos 24 meses**, y todo mes más nuevo que CEPALSTAT | La jerarquía de fuentes del propio Hub: el dato del banco central o de la oficina de estadística donde el Hub lo descarga (BRA, CHL, CRI, MEX, PER, SLV), Alphacast 46004 para el resto. Los datos oficiales más nuevos llegan al pronóstico en cuanto el Hub los tiene |
| **CEPALSTAT** indicador 365 (`api-cepalstat.cepal.org`) | **Historia**, y los meses que le faltan al Hub | El *índice* mensual de precios al consumidor publicado por la CEPAL, desde 1981; la tasa interanual se calcula después de reparar los cambios de base conocidos |

La corrida imprime los meses más nuevos del Hub por país y marca con `*` las fuentes oficiales.

```bash
python scripts/refresh_cpi_from_sources.py --dry-run
```

| Opción | Por defecto | Significado |
|---|---|---|
| `--config RUTA` | `configs/cpi.yaml` | Ruta de datos, hoja, columna de fecha, lista de países |
| `--dry-run` | no | Imprime qué cambiaría sin escribir nada |
| `--max-age-days N` | `35` | Avisa si la tabla del Hub tiene más de N días (`run_round.py` lo convierte en una detención) |
| `--hub-root RUTA` | `$DDE_HUB_ROOT`, si no `C:/DS_ML/CEPAL/DDE-Data-Hub` | Copia de DDE-Data-Hub |
| `--hub-wins-months N` | `24` | Ventana final en la que el Hub manda sobre CEPALSTAT |

**Precedencia por país-mes:**
- En la ventana final: Hub, luego CEPALSTAT, luego el valor existente en el archivo.
- En la historia: CEPALSTAT, luego Hub, luego el valor existente en el archivo.

El valor existente sobrevive solo donde **ninguna** fuente tiene el mes. A 2026-10 son 55 celdas:
BLZ 48, BRB 2, CUB 3, SUR 2. El script las lista en cada corrida.

**Cambios de base.** CEPALSTAT empalma los cambios de base dentro del nivel del índice, así que un
cambio de base parece un salto de un mes que corrompe los 12 valores interanuales que lo abarcan. Un
choque real se ve igual: la unificación monetaria de Cuba en 2021-01 muestra +36,5% en un mes. Por
eso los quiebres **no se corrigen automáticamente**:
- **Los quiebres verificados están listados** en `KNOWN_REBASES` (CHL, GTM, MEX, GUY en 2010-01) y se
  reparan encadenando. Eso redujo los errores interanuales de 2010 de 25–55pp a menos de 1,3pp,
  verificado contra la antigua copia de trabajo de la CEPAL.
- **Cualquier otro salto de enero** mayor a 15% con meses vecinos tranquilos se imprime como
  `[review] unlisted January jumps`. Hoy solo aparece CUB 2021-01, y es real. Si aparece uno nuevo,
  revíselo; si es un cambio de base, agréguelo a `KNOWN_REBASES`.

**Salida que hay que leer:**
- meses nuevos;
- países con observaciones nuevas;
- valores cambiados;
- celdas conservadas del archivo viejo;
- saltos `[review]`.

La primera corrida después de cambiar a CEPALSTAT modifica unos 700 valores históricos en 26 países
(SUR, HND, DMA, HTI, CUB, LCA, BRB, BHS y otros). Son revisiones más meses que el archivo viejo no
tenía.

**Toca:** solo las columnas de país. El índice de fechas se extiende hacia adelante hasta el mes más
nuevo que tenga alguna fuente, y nunca se recorta. `md_*`, `R01…R07` y `PMC_*` se conservan tal cual;
están congelados, porque su única fuente era la copia de trabajo borrada.

**Lee:** CEPALSTAT, más `<hub>/data/curated/master_long.parquet` (su fecha de archivo es la
antigüedad de la tabla). **Escribe:** `data/backups/lac_cpi_<marca de tiempo>.xlsx`, y luego
`data/lac_cpi.xlsx`.

La tabla del Hub la reconstruye el ETL del Hub (`python -m src.etl.run_etl --no-email --no-load`,
en la copia de DDE-Data-Hub), que `run_round.py` corre antes de este script cuando la tabla tiene
más de 12 horas. [`scripts/refresh_hub.py`](#scriptsrefresh_hubpy) solo actualiza las cachés en bruto.

**El cambio a la tabla del Hub (2026-10-29)** agregó septiembre de 2026 para BRA, CHL, CRI, MEX, PER y
SLV, y julio–septiembre para CRI, que la caché en bruto de Alphacast no tenía. También cambió valores
recientes donde la fuente oficial del Hub o su serie depurada difiere: CHL por redondeo (≤ 0,07 pp),
PER de 2024-08 a 2024-12 en unos +0,4 pp (BCRP), LCA y VCT en 2025 (el Hub descarta una serie
duplicada de Alphacast que quedó congelada).

---

## `scripts/refresh_gdp_from_sources.py`

Reconstruye `data/lac_gdp.xlsx` (niveles del PIB real trimestral) a partir de fuentes públicas.
**Toda serie de salida está desestacionalizada.**

```bash
python scripts/refresh_gdp_from_sources.py --dry-run
```

| Opción | Por defecto | Significado |
|---|---|---|
| `--config RUTA` | `configs/gdp.yaml` | Países, alias, ruta de datos |
| `--dry-run` | no | Imprime la tabla de fuentes por país sin escribir |
| `--min-corr X` | `0.8` | Rechaza una fuente cuyo crecimiento interanual tenga una correlación menor que X con el archivo existente (superposición anterior a 2020) |

**Elección de fuente por país.** Gana la fuente más reciente que pase los controles. En caso de
empate, el orden es FMI desestacionalizado, luego FMI sin ajustar, luego CEPALSTAT.

| Fuente | Punto de acceso | Tratamiento |
|---|---|---|
| QNEA del FMI, desestacionalizado | `api.imf.org` `QNEA/{c}.B1GQ.Q.SA.XDC.Q` | Se usa tal cual. Si la serie "SA" sigue siendo estacional (p. ej. DOM), se ajusta con STL |
| QNEA del FMI, sin ajustar | `QNEA/{c}.B1GQ.Q.NSA.XDC.Q` | Ajustado con STL (statsmodels, periodo 4, robusto) |
| CEPALSTAT 286 | `api-cepalstat.cepal.org` indicador 286, miembro PIB 21046 | Las vintages de año base se encadenan hacia atrás por crecimiento y luego se ajustan con STL |

**Controles**, por fuente:
1. Ningún |interanual| mayor a 40pp fuera de 2020–21. Un salto mayor es un quiebre de unidades o de
   año base dentro de la serie, como se encontró en FMI JAM, FMI SLV y CEPALSTAT TTO y GUY.
2. Correlación interanual de al menos `--min-corr` con el archivo existente. Se usa la tasa
   interanual y no el crecimiento trimestral porque no depende del método de desestacionalización.
3. La fuente no termina antes que el archivo. Una respuesta parcial o atrasada nunca puede acortar
   una serie; la nota dice `ends …, before the file`.

Una fuente que falla pasa a la siguiente. Si ninguna pasa, el país queda sin cambios y se marca, y
una columna conservada con |interanual| mayor a 40pp fuera de 2020–21 se imprime como `[review]`.

**Cuando el archivo es el valor atípico.** Si todas las fuentes fallan *solo* el control 2, pero dos
fuentes coinciden entre sí (correlación interanual ≥ 0,95, `AGREE_CORR`), se juzga que el archivo
está mal. La fuente más reciente reemplaza entonces la columna completa, sin completar con la
historia del archivo. La nota dice `file outvoted`. Así se obtiene BHS: la vieja columna manual
oscilaba entre −25% y +29% interanual en 2015–19 y cambió de unidades unas 75 veces en 2024T2,
mientras que CEPALSTAT y el FMI coinciden con una correlación de 1,00.

**CEPALSTAT truncado.** Desde el 2026-10-19 la API devuelve solo 19 de sus 72 series país-vintage,
en orden alfabético de Argentina a Costa Rica, y las solicitudes de los países siguientes vuelven
vacías. Cuando llegan menos de 15 países (`CEPAL_MIN_COUNTRIES`), el script imprime `[WARN]
CEPALSTAT returned only N countries` y sale con código 2. Los países que faltan recurren al FMI o
conservan sus valores. La falla es de CEPAL (verificado el 2026-10-27): sus propios metadatos marcan
las otras 53 series como sin datos, una solicitud por país no devuelve nada y los parámetros de
paginación se ignoran. La API además se detiene en silencio a las 10.000 filas por respuesta; si la
solicitud del PIB llega a ese tope, el script vuelve a pedir una serie país-vintage a la vez
(`CEPAL_ROW_CAP`).

**Armado:**
- La serie es el nivel logarítmico desestacionalizado de la fuente.
- Los trimestres anteriores al inicio de la fuente se completan con el crecimiento del propio
  archivo, ajustado primero con STL si la columna del archivo no estaba ajustada.
- El resultado se reescala al nivel del archivo en el último trimestre común. La escala no importa
  para el modelo, que trabaja en diferencias logarítmicas.

**Cobertura al 2026-10-26** (con CEPALSTAT truncado):

| Estado | Países |
|---|---|
| Actualizados, 18 | BRA, CHL, COL, CRI, MEX, HND (FMI desestacionalizado); PRY, PER, URY, GTM, NIC, TTO, VCT (FMI sin ajustar + STL); DOM (rotulado SA por error, + STL); ARG, BOL, BLZ (CEPALSTAT + STL); BHS (CEPALSTAT + STL, archivo descartado por las fuentes) |
| Se conservan, las fuentes terminan antes (antes los entregaba CEPALSTAT) | ECU, LCA |
| Se conservan, todas las fuentes rechazadas | SLV (el FMI sin ajustar tiene un quiebre de 407pp), JAM (el FMI sin ajustar no coincide con el archivo; el FMI desestacionalizado tiene un quiebre) |
| Sin ninguna fuente | PAN, HTI, ATG, BRB, DMA, GRD, GUY |

VCT se actualiza, pero sus datos siguen terminando en 2022T4, así que el flujo lo omite por
desactualizado (`max_stale_periods`, vea [CONFIG.md](CONFIG.md#parameters)).

---

## `scripts/refresh_expectations_from_hub.py`

Escribe las expectativas de inflación a 12 meses (`cpi_exp`) de BRA, CHL, COL, MEX y PER en las
hojas `{ISO}_M` de `data/lac_exog.xlsx`, a partir del panel curado del Hub.

```bash
python scripts/refresh_expectations_from_hub.py --dry-run
```

| Opción | Por defecto | Significado |
|---|---|---|
| `--config RUTA` | `configs/cpi.yaml` | De dónde salen `exog.exog_data_path` y `exog.date_col` |
| `--dry-run` | no | Solo vista previa |

Respeta `DDE_HUB_ROOT`. **Precedencia:** el Hub gana donde se superponen, y se conserva el valor del
archivo donde el Hub tiene un vacío. **Lee:** `<hub>/data/curated/expectations_12m.parquet`. Si no
existe, corra `python -m workflows.expectations` en DDE-Data-Hub.

---

## `scripts/fetch_er_yoy.py`

Descarga los tipos de cambio bilaterales (moneda local por USD) desde Yahoo Finance, calcula la
variación % en 12 meses como `er_yoy` y la combina en cada hoja `{ISO}_M`.

```bash
python scripts/fetch_er_yoy.py --dry-run --existing-only
```

| Opción | Por defecto | Significado |
|---|---|---|
| `--dry-run` | no | Descarga e informa los cambios por hoja sin escribir |
| `--existing-only` | no | Actualiza solo las hojas que ya existen; no crea hojas `{ISO}_M` nuevas |

- Las escrituras pasan por la función auxiliar que combina sin borrar: conserva todas las demás
  columnas y hojas y respalda antes.
- `er_yoy` se **extiende hasta el último mes**. La escritura vieja realineaba los datos nuevos sobre
  las fechas existentes de la hoja, así que `er_yoy` nunca ganaba meses.
- El nivel del tipo de cambio también se escribe en `{ISO}_M_raw` como `er`; el PIB lo usa como
  variación trimestral (`er_qoq`). Se omiten las monedas con paridad fija (desviación estándar < 1e-4).
- Desde el 2026-10-27 CHL se calcula como los demás países. Hasta entonces se conservaba un `er_yoy`
  curado a mano; no venía de ningún script, terminaba en 2026-05 y difería de la serie de Yahoo en
  2,8pp en promedio (correlación 0,95).
- `--existing-only` también rige para las hojas `*_raw`: solo se actualizan las columnas que ya están.
- La barra mensual de Yahoo para el mes en curso es parcial.

---

## `scripts/fetch_global_exog.py`

Descarga las covariables globales y transforma cada una (`none`, `log_diff` o `diff`):
- **Mensuales:** FEDFUNDS, Brent, alimentos, metales, cobre e IPC de EE. UU. desde FRED, más el GSCPI
  desde la Fed de Nueva York.
- **Diarias, promediadas al mes:** VIX, UST10Y, DXY y la curva 10 años–2 años.
- **Trimestrales:** PIB de EE. UU.

```bash
python scripts/fetch_global_exog.py --dry-run
```

| Opción | Por defecto | Significado |
|---|---|---|
| `--dry-run` | no | Descarga e imprime los cambios de columnas por hoja, no escribe nada |
| `--existing-only` | no | Actualiza solo las columnas que ya existen en el libro; nunca agrega hojas ni columnas |

La ruta de salida viene de `exog.exog_data_path` en `configs/gdp.yaml` (el mismo archivo para ambos
objetivos). Hojas: `global_M`, `global_M_raw`, `global_Q`, `global_Q_raw`.

**Escritura sin borrar** (`scripts/_exog_io.py`):
- Las columnas descargadas reemplazan a las columnas del mismo nombre. Se reemplaza la columna
  entera, así que las fechas que la descarga no cubre quedan vacías.
- Todo lo demás se conserva, y antes se guarda un respaldo en `data/backups/`.

**Adoptar covariables nuevas** (sin `--existing-only`) agrega `METALS`, `COPPER`, `US_CPI` y
`global_Q` (`US_GDP`). Eso cambia el conjunto de covariables candidatas de todos los países, así que
hágalo de forma deliberada con `run_round.py --adopt-new-covariates` y compare con la ronda anterior.

**Problema conocido (2026-10):** la descarga del GSCPI falla (`Excel file format cannot be
determined`); cambió el archivo de la Fed de Nueva York en esa URL. Las demás series se siguen
descargando.

Si falla la descarga de una covariable que el libro contiene, el script sale con código 2 (WARN en
`run_round.py`): esa covariable conserva sus valores anteriores y se proyecta desde su último mes.
Con `--existing-only`, las fallas de candidatas nunca adoptadas (GSCPI) no generan aviso. Lo mismo
vale para `fetch_country_exog.py`.

---

## `scripts/fetch_country_exog.py`

Descarga covariables de país y las combina en `{ISO}_M` / `{ISO}_M_raw`:
- **FRED:** BRL/USD y mineral de hierro para BRA, MXN/USD para MEX, cobre para CHL.
- **API SDMX del FMI** (`api.imf.org`): una solicitud por serie que cubre los 32 países de ALC. La
  vieja API IFS fue retirada, así que las series IFS antiguas se corresponden con nuevos dataflows:

| Rótulo | Dataflow | Clave de serie | Id IFS antiguo | Nota |
|---|---|---|---|---|
| `FX_USD` | `ER` | `XDC_USD.PA_RT` | `ENDA_XDC_USD_RATE` | Moneda local por USD, promedio del periodo |
| `POLICY_RATE` | `MFS_IR` | `MFS166_RT_PT_A_PT` | `FPOLM_PA` | Tasa vinculada a la política monetaria |
| `LENDING_RATE` | `MFS_IR` | `MFS162_RT_PT_A_PT` | `FILR_PA` | Tasa activa en moneda nacional |
| `MONEY_BASE` | `MFS_CBS` | `S121_L_MB_CBS.XDC` | `FMB_USD` | **Ahora en moneda nacional, no en USD** |
| `IND_PROD` | `PI` | `IND.IX` | `AIP_IX` | Poca cobertura en ALC |

```bash
python scripts/fetch_country_exog.py --dry-run
```

| Opción | Por defecto | Significado |
|---|---|---|
| `--dry-run` | no | Descarga e imprime los cambios de columnas por hoja, no escribe nada |
| `--existing-only` | no | Actualiza solo las columnas que ya existen en el libro |

**Adoptar covariables nuevas** agrega de 2 a 7 covariables por hoja `{ISO}_M`. También crea hojas
`_M` para ECU, SLV, PAN, JAM, KNA, LCA, VCT, SUR y VEN, que hoy corren solo con covariables globales.
Es un cambio de metodología, así que compare una ronda completa antes y después.

---

## `scripts/weo_scatter_report.py`

Gráfico de dispersión de nuestro pronóstico anual principal frente al WEO del FMI, por país-año para
2026 y 2027. Lee un `forecasts.xlsx` existente. Los ejes usan una escala logarítmica simétrica, y se
marcan las brechas mayores a 2pp.

```bash
python scripts/weo_scatter_report.py outputs/diagnostics/cpi/2026-07-01_1721/forecasts.xlsx
```

| Argumento | Por defecto | Significado |
|---|---|---|
| `[xlsx]` (posicional) | el `outputs/diagnostics/cpi/*/forecasts.xlsx` más reciente | Corrida que se compara |

Escribe `weo_comparison.html` junto al archivo de entrada. Solo IPC.

---

## Variables de entorno

| Variable | La usa | Por defecto |
|---|---|---|
| `DDE_HUB_ROOT` | `refresh_*_from_hub.py`, controles previos de `run_round.py` | `C:/DS_ML/CEPAL/DDE-Data-Hub` |
