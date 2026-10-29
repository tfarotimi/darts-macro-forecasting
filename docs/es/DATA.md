# Referencia de datos

> Traducción al español de [docs/DATA.md](../DATA.md). La versión en inglés es la de referencia: si
> las dos difieren, vale la inglesa.

Todos los insumos viven en `data/` como libros de Excel y están versionados en git. **Cada insumo
del pronóstico se actualiza desde una fuente con `run_round.py`; nada de lo que entra al pronóstico
se actualiza a mano.** Haga commit de los libros después de una ronda para conservar una vintage de
datos reproducible. Cada carpeta de corrida guarda además una copia exacta en `inputs/` y los MD5 en
`manifest.json`. Los respaldos de las actualizaciones van a `data/backups/`, que git ignora.

## De un vistazo

| Archivo | Lo usa | Frec. | Lo actualiza |
|---|---|---|---|
| `lac_cpi.xlsx` | Objetivo IPC | M | `refresh_cpi_from_sources.py` (tabla de IPC del Hub para meses recientes + historia de CEPALSTAT) |
| `lac_gdp.xlsx` | Objetivo PIB | T | `refresh_gdp_from_sources.py` (QNEA del FMI + CEPALSTAT) |
| `lac_exog.xlsx` | Covariables, ambos objetivos | M / T / D | `refresh_expectations_from_hub.py`, `fetch_er_yoy.py`, `fetch_global_exog.py`, `fetch_country_exog.py` |
| `phillips_curve_inputs.xlsx` | **No es del flujo.** Solo los cuadernos de la curva de Phillips | T | Proyecto aparte |
| `legacy/arg_manual_exog.xlsx` | No se lee. Series `ARG_Q`/`ARG_D` curadas a mano, retiradas del flujo en 2026-10 | T / D | — |
| `countries_exog.xlsx`, `scripts/data/global_exog*.xlsx` | No se leen (heredados) | — | — |

Cualquier `~$*.xlsx` en `data/` es un archivo de bloqueo de Excel. Git los ignora, y los controles
previos de `run_round.py` se detienen si un libro de insumos está de verdad abierto.

---

## `lac_cpi.xlsx`: objetivo IPC

Una hoja, `Sheet1`, con una columna `date` (inicio de mes, desde 2003-01).

| Columnas | Significado | Fuente |
|---|---|---|
| `ARG … TTO` (33 ISO-3) | Inflación IPC, **% interanual** | Últimos 24 meses: tabla de IPC de DDE-Data-Hub (banco central primero, luego Alphacast). Historia: CEPALSTAT 365 (vea la [precedencia](#precedencia-y-vintages)) |
| `md_R01 … md_CAR13` | Medianas regionales **publicadas** por la CEPAL, congeladas en 2026-03 | De la antigua copia de trabajo de la CEPAL (borrada en 2026-10). **No es un insumo**: solo se usa para comparar (`md_check`) |
| `R01 … CAR13`, `PMC_*` | Agregados y series auxiliares de la antigua copia de trabajo, congelados | No se leen |

Cómo los usa el flujo:
- `load_country` lee la columna de un país, aplica `truncate_from` y la lleva a inicio de mes.
- **Las medianas regionales se calculan a partir de las columnas de país**, como una mediana entre
  países que omite los NaN. Es la misma regla de los `md_*` de la CEPAL, y reprodujo `md_*` en el
  99,6–100% de los meses con los datos de país de la vieja copia de trabajo. Con las fuentes de hoy
  difiere; vea la [precedencia](#precedencia-y-vintages).
- `md_*` sigue en el archivo solo para que el informe muestre cuán lejos está nuestra mediana
  observada de la publicada.

## `lac_gdp.xlsx`: objetivo PIB

Una hoja, `Sheet1`. Cada fila es un trimestre:
- `date` (el último mes del trimestre, p. ej. 1990-03-01), más las columnas auxiliares `trim` y `año`;
- una columna por país con el **nivel del PIB real trimestral, desestacionalizado**;
- dos nombres de columna que no son ISO, `HON` y `BHM`, asociados mediante `country_aliases`.

El `transform: log` de la configuración lo convierte en diferencias logarítmicas.

La tabla de fuentes y los controles están en
[CLI.md](CLI.md#scriptsrefresh_gdp_from_sourcespy). Al 2026-10-26:
- **18 países se actualizan desde una fuente.** BHS se sumó: CEPALSTAT y el FMI coinciden entre sí
  y descartaron la vieja columna manual, que tenía un quiebre de unidades.
- **ECU y LCA** conservan los valores del archivo, que vinieron de CEPALSTAT en la vintage del
  2026-10-15. Mientras CEPALSTAT esté truncado, las series del FMI terminan antes, y nunca se usa
  una fuente que termina antes.
- **SLV y JAM** conservan los valores del archivo porque todas las fuentes fallan los controles.
- PAN, HTI, ATG, BRB, DMA, GRD y GUY no tienen fuente trimestral.
- VCT se actualiza, pero sus datos terminan en 2022T4, así que el flujo lo omite por desactualizado.

Vea los [problemas de datos abiertos](#problemas-de-datos-abiertos).

## `lac_exog.xlsx`: covariables

Un solo libro contiene las covariables globales y de país. **El nombre de la hoja es el contrato**:

| Hoja | La carga | Significado |
|---|---|---|
| `global_M`, `global_Q`, `global_D` | `load_global_exog`, todos los países | Determinantes globales, ya transformados |
| `{ISO}_M`, `{ISO}_Q`, `{ISO}_D` | `load_country_exog` | Determinantes del país |
| `global_M_raw` | `load_global_exog` | Niveles de las covariables de `global_M`. El flujo arma con ellos las covariables globales mensuales (ver abajo) |
| `{ISO}_M_raw` | `load_country_exog`, solo PIB | `er`: el nivel del tipo de cambio, que el PIB convierte en variación trimestral (`er_qoq`) |

**Las covariables toman la forma del objetivo** (2026-10-26, `exog.price_covariates`). Una
covariable debe medir lo mismo que el objetivo, así que el flujo arma las covariables globales
mensuales a partir de los niveles de `global_M_raw`:

| Tipo de covariable | IPC (objetivo: inflación interanual) | PIB (objetivo: crecimiento logarítmico trimestral) |
|---|---|---|
| Precios e índices (petróleo, alimentos, DXY; METALS, COPPER, US_CPI si se adoptan) | variación logarítmica en 12 meses, ×100 | promedio trimestral y luego variación logarítmica en 1 trimestre, ×100 |
| Tipo de cambio | `er_yoy`, la variación en 12 meses, tal como está guardada | `er_qoq`, a partir del nivel en `{ISO}_M_raw` |
| Tasas, diferenciales, riesgo (FEDFUNDS, UST10Y, YIELD_CURVE, VIX), expectativas | nivel | promedio trimestral del nivel |

Antes, el petróleo, los alimentos y el DXY entraban como la variación logarítmica de un solo mes, y
UST10Y como la variación de un mes, cualquiera fuera el objetivo. El movimiento de un mes del
petróleo casi no dice nada sobre una tasa de inflación a 12 meses, así que rara vez resultaban
significativos (el petróleo en 3 de 33 países, con signos negativos mínimos). **Qué** covariables
existen sigue definido por las columnas de `global_M`; la hoja raw solo aporta los niveles. Sin la
clave `price_covariates`, se usan las hojas ya transformadas, como antes.

Luego el flujo:
- las poda por VIF y significancia;
- las proyecta hacia adelante: los precios de mercado y los tipos de cambio (`exog.hold_level`)
  se mantienen en su último nivel, con la variación recalculada a partir de él; el resto con
  ARIMA(1,d,0).

**Contenido (2026-10-26).** 48 hojas: las de abajo, más `global_M_raw` y 23 hojas `{ISO}_M_raw` con el nivel del tipo de cambio.
- `global_M`: FEDFUNDS, POILBREUSDM, PFOODINDEXM, VIX, UST10Y, DXY, YIELD_CURVE.
- 23 hojas `{ISO}_M`: `er_yoy`, más `cpi_exp` para BRA, CHL, COL, MEX y PER.

No hay hojas de país para ECU, VEN, CUB, SLV, PAN, JAM, KNA, VCT, LCA ni SUR, así que esos países
corren solo con covariables globales. No quedan hojas `_Q` ni `_D`: las hojas de brechas se mudaron
(ver abajo), y `ARG_Q`/`ARG_D` se retiraron.

| Columna | La produce | Notas |
|---|---|---|
| `er_yoy` | `fetch_er_yoy.py` | Variación % en 12 meses, moneda local por USD (Yahoo). También CHL desde el 2026-10-27; su vieja serie curada a mano terminaba en 2026-05 |
| `cpi_exp` | `refresh_expectations_from_hub.py` | Expectativas a 12 meses, en porcentaje. Covariable candidata para BRA, CHL, COL, MEX y PER. Las corridas anteriores al 2026-10-14 siempre la descartaban por un error en el VIF |
| `global_*` | `fetch_global_exog.py` | `--adopt-new-covariates` agregaría METALS, COPPER, US_CPI, `global_Q` |
| `FX_USD, POLICY_RATE, LENDING_RATE, MONEY_BASE, IND_PROD` | `fetch_country_exog.py` | **Todavía no adoptadas**; solo se agregan con `--adopt-new-covariates` |

Todo script que escribe en este libro combina sin borrar (`scripts/_exog_io.py`) y respalda antes.
Las rondas de rutina pasan `--existing-only`, así que **una actualización puede cambiar valores pero
nunca qué covariables existen**. Agregar covariables es una ronda deliberada con
`--adopt-new-covariates`.

**Agregar una covariable a mano** ya no se recomienda, porque todo debería venir de una fuente.
Agregue la serie a uno de los descargadores y luego corra una ronda con `--adopt-new-covariates`.

## `phillips_curve_inputs.xlsx`: no es un insumo del flujo

`BRA_Q`, `CHL_Q`, `COL_Q`, `MEX_Q` y `PER_Q` contienen `rstar, g, z, output gap, real rate gap`: r\*,
el crecimiento tendencial y z son resultados de modelos, y las brechas son series derivadas.
Pertenecen al proyecto aparte de la curva de Phillips.

Hasta 2026-10 estaban en `lac_exog.xlsx`, así que el flujo de IPC las cargaba como covariables
candidatas para esos cinco países. Ahora los cuadernos las leen con
`load_country_exog(c, config, path="data/phillips_curve_inputs.xlsx")`.

---

## Precedencia y vintages

**IPC** (decidido en 2026-10):
- En los últimos 24 meses manda la tabla de IPC publicada por el Hub, y CEPALSTAT llena los vacíos.
  El Hub ordena sus propias fuentes: banco central u oficina de estadística primero, Alphacast para
  el resto (desde el 2026-10-29; antes, la caché en bruto de Alphacast, a la que le faltaban datos
  oficiales que el Hub sí tenía).
- Antes de eso manda CEPALSTAT, y el Hub llena los vacíos.
- El valor viejo del archivo sobrevive solo donde ninguna fuente tiene el mes (55 celdas: BLZ, BRB,
  CUB y SUR).
- La copia de trabajo de la CEPAL ya no se usa, y el archivo se borró.

**Por qué CEPALSTAT para la historia, y no solo el Hub.** Cada descarga de Alphacast devuelve solo
unos 18 meses, y la historia en caché del Hub tiene huecos: ARG empieza en 2017-12; VEN, PER, BRB y
BHS en 2011; CUB en 2025. CEPALSTAT es la base de datos publicada por la propia CEPAL. Está tan al día
como el Hub (el mismo último mes para todos los países) y llega hasta 1981.

**Qué cambió frente a la historia de la vieja copia de trabajo** (validado en 2026-10, antes de
borrar la copia):
- **Datos de país:** desde 2003, el 4,2% de los país-mes difieren en más de 0,05pp después de
  reparar los cambios de base. Son sobre todo revisiones de la propia CEPAL posteriores a la copia
  de trabajo: DMA 2020–25 (hasta 9pp), BRB 2023–24, LCA, CUB 2014–16, ECU 2005 y HTI.
- **Las medianas regionales ya no reproducen exactamente los `md_*` publicados por la CEPAL.** Dos
  causas: esas revisiones, y que CEPALSTAT tiene datos de países que la copia de trabajo dejaba en
  blanco en cerca del 30% de los meses, así que la mediana se toma sobre más países. Proporción de
  meses a menos de 0,25pp de `md_*`:

  | Región | A menos de 0,25pp | Mayor brecha |
  |---|---|---|
  | SUR10 | 98% | 1,7pp |
  | R02 | 85% | 1,4pp |
  | R01 | 81% | 1,0pp |
  | CEN09 | 80% | 1,7pp |
  | CEN10 | 75% | 2,5pp |
  | CAR13 / R07 | 64% | 2,7pp |

  El **método** de la mediana no cambió. La diferencia es entre los datos actuales de la CEPAL y una
  instantánea más vieja, y la columna `md_ check` del informe la muestra.

**PIB.** La historia de la fuente reemplaza a la del archivo, y el archivo solo se usa para
completar los trimestres anteriores al inicio de una fuente. Cada fuente debe coincidir con el
archivo en el crecimiento interanual (corr ≥ 0,8) para usarse.

## Respaldos

Todos los actualizadores y descargadores copian el libro a
`data/backups/<nombre>_<AAAAmmdd_HHMMSS>.xlsx` antes de escribir. Para volver atrás:
1. Copie el respaldo sobre el original.
2. O vuelva a la última vintage confirmada con `git checkout -- data/<archivo>`.

## Problemas de datos abiertos

Son los insumos que quedan sin automatizar o son dudosos, a 2026-10.

| Problema | Efecto | Solución |
|---|---|---|
| Las medianas regionales observadas difieren de los viejos `md_*` publicados por la CEPAL (revisiones de CEPALSTAT + mayor cobertura) | Hasta 2,7pp en algunos meses (CAR13) | Aceptado (decidido en 2026-10): datos actuales de la CEPAL en vez de una instantánea vieja. `md_check` le hace seguimiento |
| 55 celdas de IPC (BLZ 48, BRB 2, CUB 3, SUR 2) no existen en ninguna fuente | Se conservan del archivo viejo | Dejarlas, o vaciarlas si se quieren datos estrictamente con fuente |
| La API de PIB de CEPALSTAT devuelve una respuesta truncada (19 de 72 series, de Argentina a Costa Rica) desde el 2026-10-19 | ECU, LCA y SLV no se pueden actualizar; la ronda muestra WARN | Es del lado de la CEPAL (verificado el 2026-10-27: sus metadatos marcan las otras 53 series como vacías; la paginación y las solicitudes por país no ayudan). Esperar a que la CEPAL lo corrija, o avisarles. El actualizador los retoma cuando vuelva la respuesta completa, y pide país por país si se llega al tope de 10.000 filas |
| PIB de JAM: la serie del FMI sin ajustar no coincide con el archivo (corr. 0,26) y la desestacionalizada tiene un quiebre | Se mantienen los viejos valores manuales sin ajustar, con un salto en 2025T3. Pronóstico del 2026-10-27 para 2027: −5,4% (poco creíble) | Calificado con confiabilidad baja y fuera de los gráficos (`report.low_trust_countries`); en la mediana de CAR13 queda en el extremo. Verificar cuál serie es correcta |
| PIB de LCA: la fuente muestra un crecimiento de 2025 cercano a −3%, frente a +1–2% del FMI | Pronóstico incierto | Calificado con confiabilidad baja y fuera de los gráficos |
| El PIB de VCT termina en 2022T4 en todas las fuentes | Se omite por desactualizado (`max_stale_periods`) | Nada hasta que una fuente publique trimestres más nuevos |
| PIB de PAN, HTI, ATG, BRB, DMA, GRD, GUY: sin fuente trimestral | PAN conserva valores viejos; los demás no tienen columna | Solo hay datos anuales; haría falta desagregación temporal |
| El ensamble es un promedio simple de todo modelo que supera al sin cambio, aunque sea por muy poco | Un miembro casi ingenuo puede diluir a uno bueno (IPC CHL 2026-10-26) | Probado el 2026-10-27: un umbral de skill mínimo empeoró los pronósticos fuera de muestra (CONFIG.md#ensemble), así que la regla se mantiene. Revisar solo con más ventanas de backtest |
| Cambió la URL del GSCPI en la Fed de Nueva York | El GSCPI no se descarga | Actualizar `EXTERNAL` en `fetch_global_exog.py` |

## Salvedades conocidas del origen (DDE-Data-Hub)

- `download_data` de Alphacast devuelve solo unos 18 meses. El `upsert_cache()` del Hub combina las
  descargas nuevas sobre la historia en caché, así que nunca sobrescriba a ciegas el parquet de la
  caché 46004.
- Varios archivos Excel de bancos centrales en el Hub (CRI, NIC, PAN, PRY, SLV, URY) se actualizan a
  mano. Se encontró que el `pan.xlsx` del Hub era idéntico byte a byte a `ury.xlsx`.
