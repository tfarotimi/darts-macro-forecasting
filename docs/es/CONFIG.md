# Referencia de configuración

> Traducción al español de [docs/CONFIG.md](../CONFIG.md). La versión en inglés es la de referencia:
> si las dos difieren, vale la inglesa.

`configs/cpi.yaml` y `configs/gdp.yaml` son la única fuente de verdad de lo que hace una corrida.
Definen los países, las regiones, el horizonte, la lista de modelos y los países con tratamiento
especial. Es preferible cambiar el comportamiento aquí antes que fijarlo en el código Python.

Las claves aparecen en el orden del archivo. **La lee** nombra el código que usa cada clave. Una clave
marcada *sin uso* está en el YAML, pero hoy nada la lee.

## `project_name`

Un rótulo de texto libre. *Sin uso.*

## `paths`

| Clave | IPC | PIB | La lee | Significado |
|---|---|---|---|---|
| `data` | `data/lac_cpi.xlsx` | `data/lac_gdp.xlsx` | `data.load_country`, `output._load_published_medians`, `refresh_cpi_from_sources` | Libro objetivo |
| `sheet` | `Sheet1` | `Sheet1` | ídem | Hoja dentro del libro |
| `date_col` | `date` | `date` | ídem | Nombre de la columna de fecha |
| `diag_dir` | `outputs/diagnostics/cpi/` | `outputs/diagnostics/gdp/` | `pipeline.py` | Carpeta madre de la carpeta de salida `<AAAA-MM-DD_HHMM>/` de cada corrida |

## `countries`

La lista de códigos ISO-3 que se corren, en orden. Cada país necesita una columna en `paths.data`;
para PIB se puede asociar un código a otra columna mediante `country_aliases`.

> **No quite países de una corrida de producción.** Una mediana regional solo es la mediana de la
> CEPAL cuando están todos los miembros. Un conjunto reducido desplaza tanto la mediana observada
> como la pronosticada.

### Ejecutar un subconjunto

Para validar rápido un cambio de código:

1. Copie la configuración, por ejemplo `configs/cpi.yaml` a `configs/cpi_dev.yaml`.
2. Ponga en `countries` de 2 a 4 países. Elija una mezcla como `[CHL, BRA, VEN, JAM]`: un caso
   limpio, un caso truncado, el caso de ingenuo forzado y un caso sin covariables de país.
3. Opcionalmente, apunte `paths.diag_dir` a `outputs/diagnostics/dev/` para que las corridas de
   desarrollo queden separadas de las de producción.
4. No toque `regions`. Los miembros que faltan en la corrida se omiten, y se descartan los años con
   menos de dos países.

```bash
python pipeline.py --config configs/cpi_dev.yaml
```

Para probar rápido el benchmark regional, reduzca también `regions` a una región cuyos miembros
estén en el subconjunto, p. ej. `SUR10` con `[ARG, BRA, CHL, COL, PER, URY, VEN]`. El pronóstico
directo y el backtest corren una vez por región.

## `country_aliases` (solo PIB)

Un mapa `{ISO: nombre_de_columna}` para columnas del libro que no usan códigos ISO. Hoy son
`HND: HON` y `BHS: BHM`. La lee `data.load_country`.

## `force_naive` (solo IPC)

Estos países se saltan la competencia de modelos y se pronostican solo con `naive_seasonal`. Hoy la
lista es `VEN`, porque la hiperinflación no se puede modelar. El país sigue en el panel para que la
mediana regional tenga el número correcto de miembros, y como VEN solo está en la cola de la
distribución, nunca mueve la mediana. Vea [ARQUITECTURA §3](ARQUITECTURA.md).

`BOL` se agregó el 2026-10-29. Después de su alza de 2025 (4% → 25% → 5% interanual), ningún modelo
superó al pronóstico sin cambio, y el respaldo por casi empate (auto_arima) convirtió la caída
puntual de julio de 2026, un efecto base, en un salto de +2,6 pp en julio de 2027. Ese salto subía
la mediana de América del Sur en unos 0,5 pp a fines de 2027. A diferencia de VEN, BOL puede quedar
en la mediana, así que su valor sin cambio (la última tasa interanual, mantenida) sí cuenta.
Revísese cuando haya un año de datos posteriores a la crisis. `passthrough.py` también omite los
países de `force_naive`.

## `regions`

Un mapa `{código_región: [ISO, …]}`. **El pronóstico regional publicado es la mediana de abajo hacia
arriba:** cada país miembro se pronostica por separado, y luego el flujo toma la **mediana no
ponderada entre países** de sus pronósticos principales (el ensamble si superó al ingenuo; si no, el
ingenuo). Se construye en `output.aggregate_regions`.

Por qué la mediana de los pronósticos de país, decidido en 2026-10:
- **Coherencia.** La cifra regional es siempre la mediana de las cifras de país del mismo informe.
- **El mismo estadístico que la historia.** La serie regional publicada por la CEPAL es una mediana,
  así que el pronóstico la continúa sin quiebre en la unión.
- **Robusta a valores extremos.** Una media quedaría dominada por la hiperinflación de VEN y por ARG.
- **No hay nada que modelar directamente.** Una serie de medianas no tiene un único proceso
  generador de datos, porque el país mediano cambia todo el tiempo.

### `regional_benchmark`

`regional_benchmark` es una clave de primer nivel, `true` por defecto. Cuando está activa, el flujo
pronostica además cada serie de mediana regional **directamente**, con el mismo conjunto de modelos,
las mismas covariables globales y el mismo filtro de elegibilidad que recibe un país. Luego evalúa el
de abajo hacia arriba, el directo y el ingenuo en un backtest común (`src/regional.py`):
1. `L` es el último periodo en que al menos la mitad de los miembros tiene datos observados. Los
   miembros cuyos datos terminan antes se completan con sus propios pronósticos en los periodos
   finales.
2. `H` es el número de pasos de `L` a `forecast_end`. Los orígenes son `T_k = L − k·H`, para
   k = 1…5.
3. En cada origen, cada método vuelve a ajustar sus modelos principales de producción con los datos
   ≤ `T_k`. Sus pronósticos hasta `T_k + H` se comparan con la mediana regional **observada**.

El informe y la hoja `regional_benchmark` del Excel muestran los tres RMSE y un valor p de
Diebold-Mariano (directo frente a abajo hacia arriba). **Es solo referencia; la cifra publicada nunca
se reemplaza.** Responde cuánta precisión, si alguna, cede la mediana coherente de abajo hacia
arriba. Ponga la clave en `false` para omitirlo, lo que ahorra cerca de un tercio del tiempo de una
ronda completa.

### `passthrough`

Solo la lee `passthrough.py` (el estudio de traspaso del petróleo / tipo de cambio); el pronóstico la ignora.

| Clave | Por defecto | Significado |
|---|---|---|
| `max_mean_inflation` | `10.0` | No se estiman los países cuya inflación interanual media en la muestra de estimación supera este valor (hoy ARG, CUB, HTI, SUR). El traspaso crece con el propio nivel de inflación, así que un coeficiente fijo no los describe; sus estimaciones eran inestables o explotaban |
| `fx_regime` | ECU/SLV/PAN dolarizados, ECCU + BHS/BRB/BLZ/TTO/GUY paridad fija, HND/NIC paridad móvil, GTM muy administrado | Solo etiquetas, para las tablas del informe: el régimen de cada moneda que el choque de depreciación deja fuera. Qué monedas quedan fuera lo deciden los datos (choque > 3 DE de las variaciones a 12 meses propias de la moneda, o DE < 2 pp); las no listadas muestran "no exchange-rate data" |

Una estimación es **confiable** cuando pasa cuatro pruebas, constantes en `src/passthrough.py`: la
dirección esperada, p < 0,10 con la banda del año 1 excluyendo el cero, la misma dirección en
muestras que terminan 2-8 años antes y un choque de como máximo 3 DE de las variaciones a 12 meses
propias de la variable. Si añadir la variable mejoró los pronósticos pasados se informa solo como
dato adicional.

### `scenarios`

**Desactivada desde el 2026-10-28** (comentada en `configs/cpi.yaml`): la respuesta del
ensamble a un choque se diluye por los miembros sin covariables, así que los efectos del petróleo y
del tipo de cambio se estiman con `passthrough.py` ([CLI.md](CLI.md#passthroughpy)). Lo que sigue
describe la clave si se vuelve a activar.

`scenarios` es una clave de primer nivel (solo IPC; el PIB la ignora). Cada entrada vuelve a
calcular el pronóstico principal con una covariable de nivel mantenido (`exog.hold_level`)
desplazada desde el primer mes de pronóstico, y el anexo F del informe muestra cuánto cambiarían
las cifras publicadas:

```yaml
scenarios:
  oil_up:   {label: "Oil +20%", shift: {POILBREUSDM: 20}}
  oil_down: {label: "Oil -20%", shift: {POILBREUSDM: -20}}
  fx_dep:   {label: "Currency depreciation (1 SD)", shift_sd: {er_yoy: 1.0}}
```

- `shift`: variación porcentual del nivel de la covariable (`+20` = 20% sobre su último valor).
- `shift_sd`: N desviaciones estándar de la variación a 12 meses de la covariable en ese país,
  sobre la ventana de la serie (`data.scenario_shocks`). En tipos de cambio, cada moneda recibe su
  propio movimiento típico, así que las monedas con paridad fija casi no se mueven. Los tipos están
  en moneda nacional por USD, así que positivo = depreciación.
- Solo se pueden chocar covariables de `hold_level`; las demás son proyecciones ARIMA sin nivel.

El escalón en el nivel hace saltar la variación a 12 meses durante un año y luego la devuelve, así
que los efectos tocan su máximo en el primer año. Los modelos finales no se reajustan: los miembros
del ensamble de cada país vuelven a predecir con las covariables chocadas, con pesos iguales como
antes. Los países cuyo pronóstico principal es el de sin cambio, o cuyos modelos no seleccionaron la
covariable chocada, mantienen su trayectoria base. Las cifras regionales son la mediana de abajo
hacia arriba recalculada con las trayectorias del escenario (`output.add_scenarios`), mostrada como
cambio frente a la mediana publicada. Petróleo ±20% equivale a unas 0,6 DE de la variación
logarítmica a 12 meses del Brent. Quite la clave para omitir los escenarios; cuestan solo una
predicción adicional por miembro del ensamble.

**Historia observada.** La parte observada de cada línea regional es nuestra propia mediana entre
países de los datos de los miembros. El `md_*` publicado por la CEPAL ya no se empalma, y solo se usa
para comparar (`md_check`); vea [DATA.md](DATA.md#precedencia-y-vintages).

Para IPC, la composición coincide exactamente con los códigos `Cod3reg` de la CEPAL. Con los datos de
país de la vieja copia de trabajo, nuestra mediana reproduce `md_*` en el 99,6–100% de los meses.

| Código | Miembros (IPC) | Nota |
|---|---|---|
| `R01` | los 33 | América Latina y el Caribe |
| `R02` | 19 | América Latina, **sin DOM** (definición de la CEPAL) |
| `SUR10` | 10 | América del Sur, con VEN |
| `CEN09` | 9 | Centroamérica con CUB y DOM, sin MEX |
| `CEN10` | 10 | CEN09 + MEX |
| `CAR13` / `R07` | 13 | El Caribe (dos códigos para el mismo conjunto) |

La composición para PIB es distinta: faltan VEN, CUB, KNA y SUR, y BLZ pasa a Centroamérica. Los
miembros listados sin columna de datos se omiten. Una región necesita al menos 2 miembros con
resultados. Una columna `md_<código>` es opcional y solo habilita la comparación `md_check`.

## `truncate_from`

Un mapa `{ISO: "AAAA-MM-DD"}`. Los datos anteriores a esta fecha se descartan para ese país; así se
excluyen los periodos de inflación crónica y otros periodos atípicos. Hoy contiene, para IPC, `ARG` y
`BRA` desde 2004, y para PIB, `ARG` desde 2003 y `BRA` desde 1995. La lee `data.load_country`. **La
clave debe existir**, aunque esté vacía.

## `regimes` (solo PIB)

`{ISO: [{name, start}, …]}` define variables escalón: 0 antes de `start`, 1 desde `start` en adelante.
Se agregan como covariables. Pasan por la poda de VIF y significancia como cualquier otra covariable,
así que solo sobreviven si los datos las respaldan. A diferencia de las demás covariables, las
variables escalón no se estandarizan, y se proyectan hacia adelante con su último valor en vez de con
ARIMA. Las columnas se llaman `regime_<name>`, y `report.py` guarda un rótulo legible para cada una.
Hoy: ARG `milei`, `covid` y `macri`. La lee `data.build_regime_dummies`.

## `target`

| Clave | IPC | PIB | Significado |
|---|---|---|---|
| `label` | `cpi_yoy` | `gdp_yoy` | Nombre de la serie. `gdp_yoy` además activa la reconstrucción de niveles del PIB (de pronósticos en diferencias logarítmicas a tasa interanual). Los pronósticos regionales directos de PIB corren sobre la serie de la mediana interanual y usan el rótulo interno `gdp_yoy_regional` |
| `frequency` | `M` | `Q` | Define la conversión de frecuencia, el periodo estacional (12 o 4) y la alineación de covariables |
| `transform` | `none` | `log` | Uno de `none`, `log` o `yoy_pct`. Con `log`, el flujo aplica luego `diff()` para modelar el crecimiento logarítmico |
| `weo_indicator` | `PCPIPCH` | `NGDP_RPCH` | Código DataMapper del WEO del FMI para la comparación del informe (inflación y crecimiento del PIB real, respectivamente). Por defecto `PCPIPCH`. La lee `pipeline.py` |
| `weo_eop_indicator` | `PCPIEPCH` | — | Inflación diciembre a diciembre del WEO del FMI, dibujada como puntos en cada diciembre en los gráficos regionales (directamente comparable con el pronóstico mensual). Sin ella, los gráficos muestran `weo_indicator` como un escalón anual. La leen `pipeline.py` y `scripts/rebuild_report.py` |

## `country_target`

`{ISO: float}`. Metas de inflación **oficiales** de los bancos centrales (IPC), o un crecimiento
potencial aproximado (PIB).

Se usa en dos lugares:
- **Gráficos:** una línea de referencia punteada rotulada "meta" en cada gráfico de país.
- **Modelo:** el nivel al que revierte el modelo de convergencia (`target_ar`).

Liste solo los países con meta formal. La leen `forecast.py` y `report.py`. Se sigue aceptando el
nombre antiguo de la clave, `inflation_target`.

A 2026-10, 14 países tienen meta: BRA, CHL, COL, PER, MEX, URY, PRY, GTM, HND, DOM, CRI, JAM, TTO y
GUY. **Nicaragua se quitó**: su viejo valor de 7% era una aproximación de la época del deslizamiento
de 5%, no una meta.

## `implied_anchor` (solo IPC)

`{ISO: float}`. El ancla de inflación implícita en el régimen monetario de una economía, para países
**sin** meta formal. Alimenta el modelo de convergencia igual que `country_target`, pero los gráficos
y las tablas la rotulan **"ancla implícita"**, nunca "meta".

| Países | Ancla | Por qué |
|---|---|---|
| ECU, SLV, PAN (dolarizados) | 2,0% | Al usar el dólar, los precios de los transables siguen la inflación de EE. UU. |
| BHS, BLZ, BRB; ATG, DMA, GRD, KNA, LCA, VCT (Unión Monetaria del Caribe Oriental) (todos con paridad fija al USD) | 2,0% | Fijos al dólar, así que vale la misma lógica |
| NIC | 3,0% | El Banco Central de Nicaragua ancla los precios con el deslizamiento del córdoba: **0% desde enero de 2024, mantenido en 0% para 2026**. Los precios siguen el deslizamiento más la inflación internacional, y el BCN proyecta 2,5–3,5% |

**Salvedad:** en economías pequeñas con paridad fija, los precios de los no transables no siguen de
cerca la inflación de EE. UU., así que un ancla de 2% es un supuesto más laxo que una meta oficial.
Por eso es un *candidato*: `target_ar` solo entra al ensamble de un país si supera al "sin cambio" en
el backtest.

Los países sin meta ni ancla son ARG, BOL, VEN, HTI, SUR y CUB. No reciben `target_ar`.

## `exog`

| Clave | Valor | Significado |
|---|---|---|
| `exog_data_path` | `data/lac_exog.xlsx` | Libro de covariables (convenciones de las hojas en [DATA.md](DATA.md#lac_exogxlsx-covariables)) |
| `date_col` | `date` | Columna de fecha en cada hoja |
| `price_covariates` | `[POILBREUSDM, PFOODINDEXM, DXY, METALS, COPPER, US_CPI, PALLFNFINDEXM]` | Covariables que toman la forma del objetivo a partir de sus niveles: variación logarítmica en 12 meses para IPC, trimestral para PIB. Las demás entran como nivel. Listar una covariable que no existe no tiene efecto. Quite la clave para usar las hojas ya transformadas. Vea [DATA.md](DATA.md#lac_exogxlsx-covariables). La leen `data.load_global_exog` y `data.load_country_exog` |
| `hold_level` | IPC `[POILBREUSDM, PFOODINDEXM, DXY, METALS, COPPER, PALLFNFINDEXM, er_yoy]`; PIB igual con `er_qoq` | Covariables que se mantienen en su último NIVEL en el pronóstico, con la variación recalculada a partir de él (supuesto sin cambio para precios de mercado y tipos de cambio). Las demás se proyectan con ARIMA(1,d,0). Sin la clave, todas usan ARIMA. La lee `data.held_level_inputs` |

## `parameters`

| Clave | IPC | PIB | Significado |
|---|---|---|---|
| `lags` | 12 | 8 | Rezagos del objetivo para `linreg`/`random_forest`, y sus rezagos de covariables: el período actual y los `lags`−1 anteriores. También fija el largo mínimo de entrenamiento |
| `horizon` | 21 | 8 | **Solo de respaldo.** Para cada país lo reemplaza el horizonte dinámico hasta `forecast_end`, y solo se usa si la serie ya pasa de `forecast_end` |
| `forecast_end` | `2027-12-01` | *(ausente → por defecto `2027-12-01`)* | Fecha final común del pronóstico de todos los países, para que las medianas regionales mantengan la misma composición en toda la ventana de pronóstico |
| `seed` | 0 | 0 | `random_state` para `random_forest` |
| `max_stale_periods` | *(ausente: sin control)* | 8 | Omite cualquier país cuyo último dato esté más de este número de periodos detrás del país más reciente. Se informa como **desactualizado** (consola, resumen de la ronda y encabezado del informe), no como fallido, y queda fuera de todas las medianas regionales. PIB: VCT, cuyos datos terminan en 2022T4. La lee `pipeline.py` |

El horizonte de un país es el número de pasos desde su última observación hasta `forecast_end`,
contado en la frecuencia propia del objetivo: meses para IPC, trimestres para PIB. Una serie de IPC
que termina en 2026-05 pronostica 19 meses. Una serie de PIB que termina en 2025T4 pronostica 8
trimestres. El backtest usa ese mismo horizonte: hasta 5 ventanas expansivas sin superposición con
paso igual al horizonte (`evaluation.MAX_ORIGINS`). En cada origen las covariables se reconstruyen
con los datos disponibles entonces (ARQUITECTURA §3, "Covariables ex ante en el backtest").

`parameters.test` se eliminó el 2026-10-27. Reservaba los últimos 12 (IPC) u 8 (PIB) períodos fuera
de la selección de covariables, un resabio de una partición fija entre entrenamiento y prueba; la
selección ahora usa la serie completa en producción y los datos del origen en el backtest. Una
configuración antigua que todavía la tenga corre igual.

Las corridas de PIB anteriores al 2026-10-14 contaban meses también para los datos trimestrales, lo
que triplicaba el horizonte. Vea [RUNBOOK.md](RUNBOOK.md#comparar-con-corridas-anteriores).

## `evaluation`

| Clave | IPC | PIB | Significado |
|---|---|---|---|
| `exclude_periods` | `[]` | `[["2020-01-01", "2021-12-31"]]` | Lista de rangos `[inicio, fin]` que quedan fuera de la **evaluación** del backtest. Esos períodos se siguen pronosticando y se muestran en las columnas "incl. COVID" del informe y `*_incl_2020_21` del Excel, pero no cuentan en el RMSE, el skill ni la prueba DM que deciden si se supera al ingenuo, la entrada al ensamble y la confiabilidad, para países y regiones por igual. La lee `evaluation.scored_mask` |

El principio: dejar fuera los períodos que dominan el choque del confinamiento por COVID y su
rebote mecánico. Ningún modelo podía pronosticarlos, y errores al cuadrado de ese tamaño decidirían
por sí solos el orden. Para el PIB es 2020T1–2021T4: el derrumbe de 2020 y luego las tasas
interanuales de 2021, medidas contra los trimestres deprimidos de 2020 (Chile 2021T3, cerca de
+17%). La inflación de ALC no se dislocó así: sus meses de 2020–21 estuvieron entre los más fáciles
de pronosticar, y el repunte de 2021–22 es un episodio inflacionario real con el que hay que juzgar
a los modelos, así que para el IPC no se excluye nada.

## `ensemble`

**Solo `near_tie` está definida** (ambas configuraciones, `0.02`). Por lo demás, entra al ensamble
cualquier modelo con RMSE del backtest menor que el del ingenuo, por pequeño que sea el margen, y los
miembros se promedian con pesos iguales.

| Clave | Por defecto | Significado |
|---|---|---|
| `min_skill` | 0 | Un modelo entra solo si su RMSE del backtest es al menos esta proporción menor que el del ingenuo (0.10: RMSE ≤ 0,9 × ingenuo) |
| `max_gap_to_best` | ninguno | …y está a menos de esta proporción del RMSE del mejor modelo (0.25: RMSE ≤ 1,25 × mejor) |
| `near_tie` | 0 (desactivada); fijada en `0.02` | Solo cuando **ningún** modelo supera al ingenuo: se publica el modelo más cercano cuyo RMSE del backtest está a menos de esta proporción del ingenuo (0.02: ≤ 1,02 × ingenuo) y que pasa las pruebas del pronóstico, en lugar de una línea plana sin cambio, con confiabilidad baja. Añadida el 2026-10-29: cinco de los seis países de IPC sin cambio tenían un modelo a 1,00-1,01 × ingenuo. La lee `ensemble.ensemble` |

Por qué está desactivada: los umbrales buscaban evitar que un modelo casi ingenuo diluyera a uno
claramente mejor (IPC Chile, 2026-10-26: AutoARIMA solo 2,28pp, promediado 3,09pp). Probados el
2026-10-27 de forma honesta, eligiendo los miembros de cada ventana del backtest solo con las
ventanas anteriores, funcionaron peor. IPC (29 países, sin ARG, VEN, HTI, SUR): la regla anterior
fue 6% más precisa que el ingenuo; con `min_skill: 0.10, max_gap_to_best: 0.25`, 5% menos precisa.
PIB: más o menos igual en promedio (25% frente a 27% mejor que el ingenuo) pero peor para el país
típico (error mediano 2,73 frente a 3,02pp). Con pocas ventanas la selección es ruidosa y promediar
ampliamente con pesos iguales gana (el "enigma de la combinación de pronósticos"). Los pesos
estimados se descartaron por la misma razón. La lee `ensemble.rule_members`.

## `global_model`

Solo IPC (`gdp.yaml` fija `enabled: false`; solo se probó con IPC). Un LightGBM entrenado con todos
los países a la vez (`src/global_model.py`), con la serie de cada país escalada por su propia media y
DE. Donde el pronóstico principal de un país es un ensamble, el pronóstico publicado pasa a ser
`weight × global + (1 − weight) × ensamble`, y su backtest (RMSE, mejora, DM) y el benchmark regional
se recalculan para esa mezcla. Los países con el modelo de casi empate o sin cambio, y los de
`exclude`, conservan su pronóstico.

| Clave | IPC | Significado |
|---|---|---|
| `enabled` | `true` | Activa la etapa global |
| `weight` | `0.5` | Peso del modelo global en el pronóstico publicado. Fijado de antemano, sin ajustar |
| `exclude` | `[VEN, ARG, CUB, HTI, SUR]` | Fuera del entrenamiento (la alta inflación o hiperinflación dominaría el ajuste conjunto) y nunca mezclados |
| `covariates` | `[POILBREUSDM, PFOODINDEXM, DXY, FEDFUNDS, VIX, er_yoy]` | Un único conjunto para todos los países (un modelo conjunto necesita las mismas entradas), construido ex ante; la columna que falta en un país vale cero |

Evidencia (2026-10-29, `scripts/experiment_global_model.py`, prueba en tiempo real): el país mediano
pasó de 0% a +21% de mejora frente al sin cambio; todas las regiones mejoraron, el Caribe de −9% a
+18%. El modelo global solo fue peor que el sin cambio en los seis países sin cambio, de ahí la exclusión.

## `models`

Los nombres de los modelos que se corren, buscados en `models.build_models`:

| Nombre | Modelo de darts | Covariables | Rol |
|---|---|---|---|
| `naive_seasonal` | `NaiveSeasonal(K=1)`, un paseo aleatorio: el último valor repetido hacia adelante (el nombre es histórico) | ninguna | Benchmark y respaldo; nunca en el ensamble |
| `ao_benchmark` | `AtkesonOhanian` (propio) | ninguna | Benchmark; nunca en el ensamble |
| `ets` | `ExponentialSmoothing`, tendencia aditiva amortiguada, sin estación | ninguna | Candidato |
| `theta` | `Theta`, sin estación | ninguna | Candidato |
| `auto_arima` | `AutoARIMA(max_p=3, max_q=3, max_order=5)` | subconjunto elegido por ARIMA | Candidato |
| `linreg` | `LinearRegressionModel` | todo el conjunto podado | Candidato |
| `random_forest` | `RandomForestModel(400 árboles, profundidad 6)` | todo el conjunto podado | Candidato |
| `target_ar` | `TargetConvergence` (propio): AR(1) sobre la brecha respecto de la meta oficial o el ancla implícita; el pronóstico cierra (1 − φ) de la brecha cada mes | ninguna | Candidato, **solo para países de IPC en `country_target` o `implied_anchor`**. Su nivel de largo plazo es la meta o el ancla, no una media estimada |

El filtro de elegibilidad decide qué candidatos entran al ensamble. Un modelo debe:
- superar al ingenuo en el backtest (o la regla más estricta de [`ensemble`](#ensemble), si está definida);
- no ser degenerado (aplanarse);
- no implicar deflación sostenida;
- no empezar a más de max(2pp, 5× el cambio mensual típico del país) del último dato observado.

Los modelos excluidos y sus motivos se listan en el anexo E del informe
([ARQUITECTURA §3](ARQUITECTURA.md)).

Para agregar un modelo:
1. Regístrelo en `build_models`.
2. Agregue su nombre aquí.

No hace falta conectar nada más.

## Salidas

No hay interruptores de salida. Cada corrida escribe `<cpi|gdp>_report_<fecha>.html`,
`<cpi|gdp>_forecast_tables_<fecha>.xlsx`, `forecasts.xlsx` y `results.pkl` en `diag_dir`.

### `report`

| Clave | IPC | PIB | Significado |
|---|---|---|---|
| `exclude_from_charts` | `[VEN, ARG, CUB, HTI, SUR]` | `[JAM, LCA]` | Países que quedan fuera **solo de los gráficos entre países**: el de países frente al FMI y la banda sombreada (mitad central de los países miembros) de los gráficos regionales. Cada gráfico lo indica dentro de la imagen, para que la nota se conserve al copiarlo. Siguen en todas las medianas regionales, en su detalle de país y en todas las tablas. Sus pronósticos extremos o poco confiables distorsionan la escala del gráfico |
| `low_trust_countries` | `[VEN, ARG, CUB, HTI, SUR]` | `[JAM, LCA]` | Siempre con confiabilidad **Baja**. PIB: JAM conserva una vieja serie manual sin ajuste estacional que ninguna fuente confirma; la fuente de LCA muestra un crecimiento de 2025 cercano a −3%, frente a +1–2% del FMI |
| `trust.high_skill`, `trust.high_p`, `trust.medium_skill` | `0.20`, `0.10`, `0.05` | ídem | País **Alta**: el pronóstico publicado es ≥ 20% más preciso que el benchmark sin cambio (paseo aleatorio) en el backtest, con p de DM < 0,10. **Media**: al menos 5% más preciso en otro caso. **Baja**: menos de 5% mejor, nada lo supera (el pronóstico publicado es entonces el paseo aleatorio plano), o el país está en `low_trust_countries` |
| `key_countries` | `[BRA, MEX, COL, CHL, PER, ARG]` | — | Economías que siempre se nombran en los puntos del resumen del informe |
| `trust.region_high_skill`, `trust.region_medium_skill` | `0.20`, `0.05` | ídem | Región: la ganancia de la mediana de abajo hacia arriba en el backtest frente al benchmark regional sin cambio. Requiere `regional_benchmark: true`; si no, la calificación sale de las de los miembros |

Las opciones fijas de diseño están en `src/report.py`: `REGION_HISTORY_MONTHS = 12` (gráfico
regional) y `COUNTRY_HISTORY_MONTHS = 24` (gráficos de país). El viejo bloque `output` (`html`,
`excel`, `pdf`, `save_params`) y `paths.output_dir` y `paths.artifacts_dir` se eliminaron el
2026-10-14 porque nada los leía.
