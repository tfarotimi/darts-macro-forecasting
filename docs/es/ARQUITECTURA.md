# Arquitectura y guía de lectura

> Traducción al español de [ARCHITECTURE.md](../../ARCHITECTURE.md). La versión en inglés es la de
> referencia: si las dos difieren, vale la inglesa.

---

## 1. Qué hace el flujo, en pocas palabras

Para cada uno de los 33 países de ALC:
* carga la serie de inflación IPC interanual;
* construye y proyecta las variables exógenas (covariables);
* evalúa distintos modelos con origen móvil;
* conserva los que superan al benchmark ingenuo (paseo aleatorio) y pasan los controles de sensatez;
* pronostica hasta un horizonte común;
* por región, toma la mediana de los pronósticos de los países miembros (de abajo hacia arriba). En
  paralelo se evalúa un pronóstico directo de la serie de la mediana regional, solo como referencia;
* genera el informe HTML.

Todos los insumos vienen de fuentes: CEPALSTAT + DDE-Data-Hub (IPC), el Hub (expectativas), FMI /
CEPALSTAT (PIB) y FRED / FMI / Yahoo (covariables). `run_round.py` los actualiza y corre el
pronóstico con un solo comando.

## 2. Mapa de módulos (flujo de datos)

```
run_round.py           un comando: controles → actualizar/descargar datos → pipeline → comparación WEO → instantánea
pipeline.py            recorre países, llama a las etapas, medianas regionales + benchmark, escribe el informe
   │
   ├─ src/data.py       carga series + exógenas, transforma, proyecta covariables
   ├─ src/forecast.py   forecast_series: horizonte → covariables → backtest → ensamble (países Y regiones)
   ├─ src/models.py     registro de modelos (build_models) + fit_predict + el benchmark AO
   ├─ src/evaluation.py backtest con origen móvil → tabla de posiciones (RMSE, skill, DM)
   ├─ src/ensemble.py   reajuste final con la serie completa, filtro de elegibilidad, ensamble, determinantes
   ├─ src/global_model.py  un LightGBM entre todos los países (escalado por serie), mezclado 50/50 en cada ensamble
   ├─ src/metrics.py    U2 de Theil, skill score, Diebold-Mariano, IC bootstrap
   ├─ src/output.py     aggregate_regions → medianas regionales de abajo hacia arriba
   ├─ src/regional.py   benchmark regional: directo + ingenuo frente a abajo hacia arriba, control md_
   └─ src/report.py     informe HTML + Excel (sobre todo presentación, poca metodología)
passthrough.py         estudio de traspaso del petróleo / tipo de cambio (IPC), su propio informe
   ├─ src/passthrough.py        un ARDL por país, respuestas a choques, pruebas de estabilidad y de pronóstico
   └─ src/passthrough_report.py HTML + Excel del estudio
scripts/               un actualizador/descargador por fuente; toda escritura combina sin borrar y respalda antes
```

`run_country` ([pipeline.py](../../pipeline.py)) llama a `load_country` → `apply_transform` →
`forecast_series` (`build_future_covariates` → `evaluate_models` → `ensemble`) y devuelve un
diccionario de resultados. `main` recorre todos los países y luego corre `apply_global` (IPC) → `aggregate_regions` →
`add_regional_benchmark` → `add_scenarios` → `build_html_report`.

## 3. Las decisiones que de verdad mueven las cifras

Son los ~10 lugares donde una elección no obvia cambia los resultados. Esta es la superficie que vale
la pena entender a fondo; lo demás es fontanería.

| Decisión | Dónde | Por qué importa |
|---|---|---|
| **Horizonte dinámico**: todos los países pronostican hasta un diciembre de 2027 común | [pipeline.py:65](../../pipeline.py) | Con finales de datos desiguales, la composición de las medianas regionales cambiaría a mitad del pronóstico |
| **Manejo de vacíos**: se interpolan los NaN internos para *ajustar*, pero la serie con vacíos se conserva para la *mediana* | [pipeline.py:59](../../pipeline.py), [ensemble.py:~350](../../src/ensemble.py) | Los modelos fallan con NaN; pero la mediana debe seguir excluyendo los NaN para coincidir con `md_*` |
| **`force_naive`**: Venezuela se pronostica solo con el ingenuo | [pipeline.py:34](../../pipeline.py) | La hiperinflación no se puede modelar; y de todos modos siempre queda en el extremo de la mediana |
| **Las covariables toman la forma del objetivo** (`exog.price_covariates`, 2026-10-26) | [data.py](../../src/data.py) `match_target_form` | Las covariables de precios entran como la misma variación que el objetivo: en 12 meses para IPC (interanual), trimestral para PIB. Las tasas y diferenciales entran como nivel. Antes, el petróleo y los alimentos entraban como la variación de un mes frente a una inflación a 12 meses, así que casi nunca importaban |
| **Proyección de covariables**: ARIMA(1,d,0), con la prueba ADF eligiendo d∈{0,1} por serie | [data.py](../../src/data.py) `project_covariate` | Los determinantes estacionarios (VIX) revierten a la media (d=0); los no estacionarios llevan d=1. **Solo desde el 2026-10-26:** antes, un argumento obsoleto `fit(disp=False)` hacía fallar en silencio toda proyección y repetir el último valor, así que todas las covariables quedaban planas en el pronóstico |
| **Precios de mercado fijos en su último nivel** (`exog.hold_level`, 2026-10-27) | [data.py](../../src/data.py) `project_held_level` | El petróleo, los alimentos, el índice del dólar y el tipo de cambio se mantienen en su último nivel en el pronóstico, y su variación se recalcula a partir de él, así que un alza pasada sale de la variación a 12 meses al cabo de un año. Es el supuesto habitual de precios y tipos de cambio sin cambio. Proyectar la propia variación a 12 meses con ARIMA suponía que el alza seguía: el petróleo, +41% interanual en sep 2026, seguía en +17% en dic 2027. La inflación de EE. UU., las tasas, el VIX y las expectativas mantienen la proyección ARIMA |
| **Los rezagos de las covariables miran hacia atrás** (2026-10-27) | [models.py](../../src/models.py) `build_models` | `linreg`/`random_forest` usan cada covariable en el período y en los `lags`−1 anteriores. En darts, los rezagos no negativos de covariables futuras son períodos *futuros*: el viejo `range(lags)` explicaba el IPC de este mes con las covariables de los 11 meses siguientes, así que en el pronóstico un valor de diciembre de 2027 dependía de covariables proyectadas hasta fines de 2028 |
| **Sin componente estacional en ETS ni theta** (2026-10-27) | [models.py](../../src/models.py) `build_models` | Los objetivos no lo tienen (IPC interanual, PIB desestacionalizado). Por defecto ETS ajustaba una estación de 12 meses y una tendencia sin amortiguar (una recta en todo el horizonte; ahora amortiguada), y theta buscaba una "estación" de hasta la mitad de la muestra: encontraba ciclos de inflación de 30 a 87 meses y repetía el último hacia adelante como un patrón de calendario (Brasil: un ciclo de 75 meses, 4,2% → 7,9%) |
| **Poda de covariables por VIF y significancia** | [data.py](../../src/data.py) `prune_vif`, [ensemble.py](../../src/ensemble.py) `select_exog` | Elimina las exógenas multicolineales (VIF ≥ 5) y, para AutoARIMA, las no significativas (p > 0,10). El VIF se calcula **con intercepto**; antes del 2026-10-14 no era así, lo que inflaba el VIF de toda serie con media distinta de cero, de modo que `cpi_exp` (VIF ~10–16 en vez de ~1,5) y a menudo el VIX siempre se descartaban |
| **Backtest con origen móvil**: 5 ventanas expansivas, paso = horizonte, errores agrupados | [evaluation.py](../../src/evaluation.py) `evaluate_models` | Es el criterio de selección de modelos; las ventanas sin superposición mantienen los errores aproximadamente independientes |
| **Covariables ex ante en el backtest** (2026-10-27) | [ensemble.py](../../src/ensemble.py) `origin_covariates`, usado por [evaluation.py](../../src/evaluation.py) y [regional.py](../../src/regional.py) | En cada origen las covariables se reconstruyen con datos hasta ese origen: poda por VIF, filtro de significancia, estandarización y proyección ARIMA(1,d,0). Antes, todos los orígenes usaban los valores futuros **reales** de las covariables (petróleo, tipo de cambio en la ventana de prueba), lo que favorecía a todo modelo con covariables frente al ingenuo. La selección de producción ahora usa la serie completa (desapareció la reserva `parameters.test`) |
| **Períodos COVID fuera de la evaluación** (`evaluation.exclude_periods`, 2026-10-27) | [evaluation.py](../../src/evaluation.py) `scored_mask`, [regional.py](../../src/regional.py) | Los períodos excluidos se siguen pronosticando y mostrando (columnas "incl. COVID"), pero no cuentan en el RMSE que decide si se supera al ingenuo, la entrada al ensamble y la confiabilidad. Principio: dejar fuera lo que dominan el choque del confinamiento y su rebote mecánico. PIB: 2020T1–2021T4 (las tasas interanuales de 2021 se comparan con los trimestres deprimidos de 2020). IPC: nada, porque la inflación de ALC no se dislocó así y el repunte de 2021–22 debe contar |
| **Diebold-Mariano con el horizonte como rezago** (2026-10-27) | [metrics.py](../../src/metrics.py) `diebold_mariano` | Los errores de una misma trayectoria a h pasos están autocorrelacionados hasta el rezago h−1; la varianza de largo plazo ahora suma esas autocovarianzas (pesos de Bartlett). Antes, todas las llamadas usaban h=1, lo que los trataba como independientes y daba valores p demasiado pequeños. Con unas 4–5 ventanas independientes, pocas ganancias resultan ahora significativas |
| **Control de degeneración**: marca los pronósticos de árboles (random forest) que colapsan a un punto fijo; los benchmarks y ARIMA/ETS, que se aplanan legítimamente, no se revisan (corregido el 2026-10-15) | [ensemble.py:11](../../src/ensemble.py) | Los modelos de árboles agotan sus hojas más allá de `lags` y se aplanan |
| **Benchmark ingenuo = paseo aleatorio** (`NaiveSeasonal(K=1)`, 2026-10-15) | [models.py](../../src/models.py) | Las series objetivo no tienen estacionalidad (el IPC es interanual, el PIB es crecimiento desestacionalizado). El viejo ingenuo estacional K=12/4 repetía el nivel del año anterior y saltaba en el origen (JAM 7,9% → 2,1%), y era a la vez el filtro que todos debían superar y el pronóstico de respaldo. Un paseo aleatorio sobre la tasa interanual equivale a Atkeson-Ohanian |
| **Candidato de convergencia a la meta** `target_ar` (2026-10-15) | [models.py](../../src/models.py), [forecast.py](../../src/forecast.py) | AR(1) sobre (inflación − meta oficial): el único modelo anclado a la política monetaria. Compite en el backtest como cualquier otro, así que entra al ensamble de un país solo si allí supera al "sin cambio". Se construye para los países de IPC en `country_target` o, sin meta formal, en `implied_anchor`: economías dolarizadas y con paridad fija al dólar en 2% (inflación de EE. UU.), y NIC en 3% (deslizamiento del córdoba de 0% más la inflación internacional, la proyección del BCN). Las anclas se rotulan "ancla implícita", nunca "meta" |
| **Banda de dispersión regional y nota de mediana plana** (2026-10-15) | [report.py](../../src/report.py) | Una mediana solo se mueve cuando se mueve su país central. Cuando ese país tiene un pronóstico plano de "sin cambio", la línea regional queda plana (en CEN09 era el 3,65% de Nicaragua). El gráfico muestra la banda del percentil 25 al 75 de los pronósticos de los miembros, y el resumen nombra al país que mantiene plana la mediana, para que el lector lo vea |
| **Exclusión por salto en el origen**: se descartan los modelos cuyo primer paso queda a más de max(2pp, 5× el cambio mensual típico) del último dato observado (2026-10-15) | [ensemble.py](../../src/ensemble.py) | Atrapa errores de nivel que igual ganan el backtest porque los errores de todos los modelos eran enormes (theta: ARG 33,7% → 59,5%, SUR 8,0% → 25,3%) |
| **Exclusión por deflación sostenida**: se descartan los modelos que implican 3+ meses por debajo de −2% | [ensemble.py:35](../../src/ensemble.py) | Ruptura de la extrapolación; nunca observada en ALC |
| **Pronóstico publicado de IPC = ½ ensamble del país + ½ modelo global** (2026-10-29) | [global_model.py](../../src/global_model.py), [pipeline.py](../../pipeline.py) | Un LightGBM entrenado con todos los países (cada uno escalado por su media/DE, covariables ex ante, países de alta inflación fuera del entrenamiento) aprovecha la información de muestras cortas y ruidosas. En el experimento del 2026-10-29 (`scripts/experiment_global_model.py`; prueba en tiempo real, miembros elegidos solo con ventanas anteriores) el país mediano pasó de 0% a +21% de mejora frente al sin cambio y todas las regiones mejoraron (Caribe −9% → +18%). Peso fijo en 0,5, sin ajustar. El backtest de cada país y el benchmark regional se recalculan para la mezcla, así que las calificaciones describen lo publicado. No se aplica donde no hay ensamble (casi empate / sin cambio): el modelo global fue peor que el sin cambio en los seis países |
| **Filtro de elegibilidad**: una sola regla rige TANTO el "mejor" modelo como la pertenencia al ensamble: superar al ingenuo (regla de entrada de abajo) + no degenerado + sin deflación + sin salto en el origen | [ensemble.py](../../src/ensemble.py) `ensemble` | Así "mejor" y "ensamble" nunca pueden contradecirse. Si nada califica, se publica el modelo más cercano dentro de `ensemble.near_tie` (2%) del error del ingenuo en el backtest, con confiabilidad baja (2026-10-29: una línea plana no es un pronóstico útil y el backtest no los distingue); el ingenuo solo si ninguno está tan cerca |
| **Regla de entrada al ensamble: cualquier modelo que supere al ingenuo, pesos iguales** | [ensemble.py](../../src/ensemble.py) `rule_members` | Existen umbrales opcionales (`ensemble.min_skill`, `max_gap_to_best`) pero están desactivados: probados el 2026-10-27 eligiendo los miembros solo con ventanas anteriores, un mínimo de 10% de skill dejó al IPC 5% *menos* preciso que el ingenuo en vez de 6% más, y empeoró al país típico del PIB. Con pocas ventanas la selección es ruidosa y promediar ampliamente gana; los pesos estimados se descartaron por la misma razón (CONFIG.md#ensemble) |
| **Mediana regional observada calculada a partir de los datos de los países** (reemplazó el empalme `md_`, 2026-10) | [output.py](../../src/output.py), [regional.py](../../src/regional.py) | Mediana entre países que omite los NaN, la misma regla que los `md_*` de la CEPAL. Con los datos de país de la copia de trabajo reproduce `md_*` en el 99,6–100% de los meses. `md_*` ahora es solo un control (`md_check` en el informe y el Excel); cualquier brecha refleja la **vintage de los datos de país** (Hub frente a copia de trabajo), no el método |
| **Pronóstico regional = mediana de abajo hacia arriba de los pronósticos de país** (2026-10) | [output.py](../../src/output.py), [regional.py](../../src/regional.py) | Coherente con las cifras de país del mismo informe, el mismo estadístico que la historia de la mediana publicada por la CEPAL, robusto a los valores extremos de VEN/ARG. Un pronóstico directo de la serie de la mediana y el ingenuo se evalúan en los mismos orígenes **solo como benchmark** (`regional_benchmark`); la cifra publicada nunca se reemplaza |
| **Efectos del petróleo / tipo de cambio con un ARDL propio por país, no con el ensamble del pronóstico** (2026-10-28/29) | [passthrough.py](../../src/passthrough.py) | El ensamble se elige por precisión y no responde "qué hace un choque": los árboles no extrapolan, los miembros univariados no ven el choque y SARIMAX es solo contemporáneo. Un ARDL lineal en variaciones a 12 meses (el IPC solo trae tasas interanuales): rezagos de inflación 1, 2, 12, 13 (12/13 recogen el efecto base), rezagos 0-12 de petróleo y tipo de cambio, DXY y VIX como confusores; expectativas y alimentos quedan fuera como mediadores, así que el efecto es total. País por país, sin agrupar. Los países de alta inflación (media > `passthrough.max_mean_inflation`) no se estiman. Calificación: confiable cuando el efecto tiene el signo esperado, está lejos de cero, es estable en muestras anteriores y el choque está dentro de 3 DE de su historia; la ganancia de pronóstico es solo informativa (puede fallar con un efecto real). Las cifras regionales usan la estimación propia de cada país, confiable o no (cero si tiene el signo contrario): en la mayoría de los países débiles su propio rango del 80% excluye el efecto típico, así que tomarlo contradiría sus datos. Cifras regionales = pronósticos publicados desplazados por el efecto de cada país y luego la mediana publicada de abajo hacia arriba (`regional_effects`), no la mediana de los efectos. El informe solo presenta resultados propios de este estudio |
| **Escenarios de IPC = el mismo ensamble ajustado, vuelto a predecir con un nivel mantenido desplazado** (2026-10-28) | [ensemble.py](../../src/ensemble.py), [output.py](../../src/output.py) `add_scenarios` | Petróleo ±20% y una depreciación de 1 DE (config `scenarios`) desplazan el nivel mantenido desde el primer mes de pronóstico; los miembros vuelven a predecir sin reajuste, así que la diferencia aísla el canal de la covariable. Las diferencias regionales son el cambio de la mediana de abajo hacia arriba, así que una región cuyo país mediano es sin cambio, o no tiene la covariable, muestra ~0. El choque cambiario se mide en la DE de cada país, para no llevar las paridades fijas muy fuera de su historia. Son sensibilidades de los modelos, no traspaso estructural |
| **Composición de las regiones**: a partir de los códigos `Cod3reg` de la fuente, validados frente a `md_*` | `configs/cpi.yaml` | R01=33, R02=19 (sin DOM), CAR13=13, SUR10=10 (con VEN), etc. |
| **Todos los insumos de PIB están desestacionalizados** | [refresh_gdp_from_sources.py](../../scripts/refresh_gdp_from_sources.py) | Desestacionalización oficial cuando el FMI la tiene; si no, STL. El viejo archivo manual mezclaba series con y sin ajuste (GTM/JAM/NIC sin ajustar), que los modelos no estacionales ajustan mal |
| **Reglas de fuentes del PIB: nunca acortar una serie; dos fuentes que coinciden se imponen al archivo** (2026-10-26) | [refresh_gdp_from_sources.py](../../scripts/refresh_gdp_from_sources.py) | Se rechaza una fuente que termina antes que el archivo, para que una respuesta parcial (CEPALSTAT está truncado desde el 2026-10-19) no le quite trimestres a una serie. Cuando todas las fuentes fallan solo el control de correlación pero dos de ellas coinciden entre sí (corr. interanual ≥ 0,95), el archivo es el valor atípico y se reemplaza sin completar con su historia (BHS) |
| **Se omiten los países desactualizados** (`max_stale_periods`, PIB 8 trimestres) | [pipeline.py](../../pipeline.py) `_stale_countries` | Un modelo ajustado con datos de hace años pronostica sobre todo el pasado. Ese país (VCT, datos hasta 2022T4) se informa como desactualizado y queda fuera de las medianas, en vez de entrar con un pronóstico vacío o sin sentido |
| **Las hojas de brechas de la curva de Phillips no son insumos del flujo** | `data/phillips_curve_inputs.xlsx` | r\*, g, z y las brechas son resultados de modelos o series derivadas de un proyecto aparte. Antes se cargaban como covariables de IPC para BRA/CHL/COL/MEX/PER |

## 4. Patrones que vale la pena aprender (con nombre), y dónde están

Aprender patrones funciona mejor cuando se le pone nombre a código que uno ya entiende. Estos son
reales, transferibles y están presentes aquí:

- **Pipeline / etapas**: cada módulo es una etapa con un contrato claro de entrada→salida. Permite
  razonar sobre (y probar) una etapa a la vez. Todo el repositorio sigue este patrón.
- **La configuración como única fuente de verdad**: `configs/cpi.yaml` define países, regiones,
  horizonte, lista de modelos y `force_naive`. La política (qué correr) queda separada del mecanismo
  (cómo). Se cambia el comportamiento sin tocar el código.
- **Estrategia + registro**: `build_models` ([models.py:40](../../src/models.py)) asocia nombres con
  objetos de modelo; el resto del código solo recorre nombres. Agregar un modelo toca una sola
  función.
- **Adaptador**: `AtkesonOhanian` ([models.py:15](../../src/models.py)) envuelve un benchmark propio
  en la interfaz `LocalForecastingModel` de darts, para que entre en el mismo bucle que todo lo demás.
- **Cláusulas de guarda / continuar temprano**: el bucle de modelos abandona cada modelo por separado
  (`if degenerate: continue`) en vez de anidar. Mantiene plano el camino feliz.
- **Fallar suave / degradación gradual**: un `try/except` por país en `__main__` para que un país no
  pueda tumbar la corrida; retornos inicializados por defecto para que un país en que todo falla se
  degrade en vez de caerse.
- **Separar la vista de ajuste de la vista de presentación**: la corrección de vacíos
  ([pipeline.py:59](../../pipeline.py)) mantiene dos versiones de una serie: interpolada para el
  modelo, original para la mediana. Reconocer cuándo "la vista del modelo" ≠ "la vista de la
  presentación" es un instinto de verdad útil.
- **Empalme consciente de las vintages**: los actualizadores de IPC y PIB toman los periodos recientes
  de la fuente viva y conservan o encadenan la historia más antigua
  ([refresh_cpi_from_sources.py](../../scripts/refresh_cpi_from_sources.py),
  [refresh_gdp_from_sources.py](../../scripts/refresh_gdp_from_sources.py)). Una jugada general:
  fuente autorizada para lo que se tiene, una regla controlada donde las vintages no coinciden.
- **La misma evaluación para diseños en competencia**: los pronósticos regionales de abajo hacia
  arriba y directos se juzgan con orígenes, horizontes y datos observados idénticos
  ([regional.py](../../src/regional.py)). Cuando se elige entre dos arquitecturas, hay que
  compararlas con la misma prueba.
- **Funciones puras**: `apply_transform`, `reconstruct_levels` y todo `metrics.py` van de entrada a
  salida sin efectos secundarios. Fáciles de probar, fáciles de confiar.

## 5. Defectos: aprender la lección, no copiar el código

Este es código de investigación, no un modelo a seguir. Reconocer las asperezas también es aprender:

- **Excepciones tragadas**: `fit_predict` devuelve la excepción en vez de lanzarla, y quienes la
  llamaban la omitían en silencio. Eso ocultó un tiempo el error de los vacíos NaN: todo "corría" y
  nada funcionaba. El mismo patrón en `project_covariate` ocultó, hasta el 2026-10-26, que ninguna
  proyección de covariables había funcionado nunca. Desde el 2026-10-27 cada omisión imprime el
  motivo (`[backtest]`, `[regional backtest]`, `[fit-failed]`, `[projection failed]`). Lección:
  registrar *por qué* se omitió algo, no fallar en silencio.
- **Evaluar con información que el pronosticador no tenía**: hasta el 2026-10-27 el backtest les
  daba a los modelos con covariables la trayectoria futura real del petróleo, el tipo de cambio y
  demás, mientras que el pronóstico publicado usa proyecciones. Un backtest solo debe usar lo que
  se podía saber en cada origen, incluidos los pasos de selección. Lección: cuando un backtest
  favorece a un modelo, revisar qué se le permitió ver.
- **Inicialización dentro del bucle**: `annual_df`/`history` se asignaban solo dentro del bucle de
  modelos, así que un país en que todo fallaba llegaba al `return` con un `UnboundLocalError`.
  Lección: inicializar antes del bucle.
- **HTML en f-strings gigantes**: `report.py` arma ~900 líneas de marcado concatenando cadenas.
  Funciona, pero cambiarlo es penoso; una aplicación real usa un motor de plantillas (Jinja2).
  Lección: armar HTML con cadenas es mala señal pasado cierto tamaño.
- **`print` como registro**: está bien para un flujo de investigación que uno mira en vivo, pero no
  hay niveles ni estructura. El módulo `logging` permitiría regular el detalle.
- **Funciones largas**: `ensemble` y `aggregate_regions` hacen varias cosas cada una. Serían más
  claras divididas en pasos con nombre.

## 6. Aprender haciendo (lo que más enseña por hora)

Leer enseña a reconocer; cambiar enseña a entender. Ejercicios seguros y reveladores, de menor a
mayor dificultad:

1. **Seguir un país a mano.** Agregue `print` (o un punto de interrupción) en `run_country` y vea un
   solo país pasar por las etapas. Nada enseña la arquitectura más rápido.
2. **Agregar una métrica a la tabla de posiciones** (por ejemplo, MASE): implementarla en
   `metrics.py`, conectarla en `evaluate_models` y mostrarla en el informe. Es pequeño, toca tres
   capas y obliga a seguir los datos.
3. **Agregar un modelo** a `build_models` y a la lista `models` de la configuración. Lo verá aparecer
   en el backtest, en el filtro de elegibilidad y en el informe sin ningún otro cambio: esa es la
   ventaja del patrón de registro.
4. **Escribir pruebas** para las funciones puras (`apply_transform`, `reconstruct_levels`,
   `theil_u2`, `_rolling_origins`). Descubrirá sus contratos exactos y tendrá una red de seguridad
   para después.
5. **Refactorizar un defecto**: reemplazar la excepción tragada por una omisión registrada, o dividir
   `aggregate_regions` en funciones auxiliares con nombre. Refactorizar código que se sabe que
   funciona es la forma más segura de formar criterio.

> Consejo: `git diff` después de cada cambio, y mantenga las corridas reproducibles. Las decisiones
> metodológicas de la §3 son las que hay que poder *defender*; los patrones de la §4, los que hay que
> poder *reutilizar* en otros proyectos.
