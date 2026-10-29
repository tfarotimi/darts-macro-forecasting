# darts-macro-forecasting

> Traducción al español de [README.md](../../README.md). La versión en inglés es la de referencia:
> si las dos difieren, vale la inglesa.

Flujo de pronóstico con origen móvil (*rolling origin*) para el panel macro de América Latina y el
Caribe de la CEPAL. Para cada país (33 para IPC, 29 para PIB):

1. carga la serie objetivo (inflación IPC interanual mensual, o PIB real trimestral);
2. carga y proyecta las covariables exógenas (globales y propias de cada país);
3. evalúa un conjunto de modelos de [`darts`](https://unit8co.github.io/darts/) en 5 ventanas
   expansivas (*backtest*);
4. conserva solo los modelos que superan a un benchmark ingenuo (paseo aleatorio) y pasan los
   controles de sensatez;
5. combina los sobrevivientes en un ensamble y pronostica cada país hasta una fecha final común
   (diciembre de 2027 para IPC);
6. para cada región (R01, R02, SUR10, CEN09, CEN10, CAR13, R07), toma la **mediana de los
   pronósticos de los países miembros** (de abajo hacia arriba). En paralelo se evalúa un pronóstico
   directo de la serie regional, solo como referencia;
7. escribe un informe HTML y un volcado en Excel.

Cada insumo se actualiza desde su fuente (DDE-Data-Hub, FMI, CEPALSTAT, FRED, Yahoo Finance) con un
solo comando, `run_round.py`.

![Diagrama del flujo](../../darts_forecast_pipeline.svg)

*(Diagrama generado en junio de 2026 a partir de `darts_forecast_pipeline.gv`; el mapa de módulos de
referencia está en [ARQUITECTURA.md](ARQUITECTURA.md).)*

## Preparación

Use el **entorno base de Miniconda**. Al entorno conda `cepal` le falta `statsforecast`, que
`darts.models.AutoARIMA` necesita, y la corrida falla al construir los modelos con un `ImportError`.

```bash
pip install -r requirements.txt
```

Las versiones de `requirements.txt` están fijadas al entorno en que se verificó el flujo (julio de
2026). `pandas-datareader` y `yfinance` solo los usan los descargadores `scripts/fetch_*.py`.

Algunos scripts de datos leen del repositorio hermano **DDE-Data-Hub**, que se espera en
`C:/DS_ML/CEPAL/DDE-Data-Hub`. En otro equipo, defina `DDE_HUB_ROOT` con la ruta de su copia.

## Inicio rápido: un comando por ronda

Corra desde la raíz del repositorio (todas las rutas de las configuraciones son relativas a ella).
Primero, una vista previa:

```bash
python run_round.py --config configs/cpi.yaml --dry-run
```

Después, la ronda real:

```bash
python run_round.py --config configs/cpi.yaml
```

```bash
python run_round.py --config configs/gdp.yaml
```

Una ronda ejecuta estos pasos:
1. **Controles previos:** ningún libro de insumos abierto en Excel.
   Para IPC, la ronda actualiza luego por sí misma las cachés de **DDE-Data-Hub**, solo si están
   desactualizadas (sin gastar descargas de Alphacast), y nunca envía correos. No hay que correr
   nada en el Hub antes.
2. **Actualizar cada insumo desde su fuente:** IPC desde CEPALSTAT (historia) y el Hub (meses
   recientes), o PIB desde FMI/CEPALSTAT; expectativas, tipos de cambio y covariables globales y de
   país.
3. **Pronosticar.**
4. **Comparar con el WEO del FMI** (solo IPC).
5. **Instantánea:** los libros de insumos exactos y un `manifest.json` se guardan en la carpeta de
   la corrida.

Si falla un paso esencial, como la actualización de la serie objetivo o una caché del Hub
desactualizada, la ronda se detiene antes de pronosticar.

Los descargadores de covariables solo actualizan columnas que ya existen en `data/lac_exog.xlsx`.
Pase `--adopt-new-covariates` para permitirles agregar nuevas; eso es un cambio deliberado de los
insumos del modelo. Use `--skip-data` para pronosticar con los datos que ya están en `data/`. Todas
las opciones están en [CLI.md](CLI.md).

Cada ronda escribe `<diag_dir>/<AAAA-MM-DD_HHMM>/`:

| Archivo | Contenido |
|---|---|
| `<cpi|gdp>_report_<fecha>.html` | El informe, en orden de lectura: un resumen de cinco puntos (calculado a partir de los resultados, sin texto de IA; señala cualquier región cuya mediana queda plana por un solo país), cifras regionales clave con calificación de confiabilidad, gráficos regionales (un panel por región con su propia escala, coloreado según la confiabilidad, con 12 meses de historia más el pronóstico la mitad central de los países miembros sombreada y la cifra de diciembre del WEO del FMI para cada año de pronóstico como círculos grises), la tabla de pronóstico regional, plegada (Copiar para Excel / Descargar CSV), países frente al FMI, detalles por país desplegables y un **anexo** plegado con la tabla de cifras, los determinantes, el benchmark, el método, los diagnósticos de los modelos y (IPC) los escenarios de petróleo y tipo de cambio |
| `<cpi|gdp>_forecast_tables_<fecha>.xlsx` | **Las cifras para análisis**, en hojas limpias con formato: regional anual, regional mensual (solo pronóstico), país anual (con FMI y brechas), país mensual, notas |
| `forecasts.xlsx` | Volcado técnico en bruto: los pronósticos de cada modelo, la tabla de posiciones, diagnósticos, `regional_benchmark`, `regional_lines`, `scenarios` (IPC) |
| `results.pkl` | Resultados guardados, para reconstruir el informe sin volver a pronosticar (`python scripts/rebuild_report.py <carpeta de la corrida>`) |
| `weo_comparison.html` | Gráfico de dispersión de nuestro pronóstico frente al WEO del FMI (IPC) |
| `inputs/`, `manifest.json`, `round.log` | Insumos exactos, commit de git, sumas de verificación de los insumos, estado de cada paso, registro completo de la consola |

Las corridas van a `outputs/diagnostics/cpi/` y `outputs/diagnostics/gdp/` (`paths.diag_dir`). La
fecha en los nombres de archivo es la de la corrida. `python pipeline.py --config …` sigue
funcionando para pronosticar solamente.

Una ronda completa de IPC toma tiempo: 7 modelos × 5 ventanas × 33 países, más el benchmark
regional (`regional_benchmark: false` lo omite). Mientras prueba un cambio, corra un subconjunto
pequeño de países (vea [CONFIG.md](CONFIG.md#ejecutar-un-subconjunto)). Los controles antes de
compartir están en [RUNBOOK.md](RUNBOOK.md).

## Estructura del repositorio

```text
run_round.py             UN COMANDO: controles -> actualizar todos los datos -> pronóstico -> comparación WEO -> instantánea
pipeline.py              solo pronóstico: recorre países, medianas regionales + benchmark, escribe informe + Excel
passthrough.py           traspaso del petróleo / tipo de cambio al IPC, un ARDL por país, su propio informe
configs/
  cpi.yaml               corrida de IPC: 33 países, mensual, horizonte hasta 2027-12
  gdp.yaml               corrida de PIB: 29 países, trimestral, objetivo en diferencias logarítmicas
src/
  data.py                carga objetivo + exógenas, transformaciones, proyección de covariables, descarga del WEO
  forecast.py            forecast_series: compartido por los países y el benchmark regional directo
  models.py              registro de modelos (build_models), fit_predict, benchmark AO
  evaluation.py          backtest con origen móvil -> tabla de posiciones
  ensemble.py            reajuste con la serie completa, filtro de elegibilidad, ensamble, determinantes
  global_model.py        un modelo entrenado con todos los países, mezclado en cada ensamble (IPC)
  metrics.py             U2 de Theil, skill score, Diebold-Mariano, IC bootstrap
  output.py              medianas regionales de abajo hacia arriba
  regional.py            benchmark regional (directo + ingenuo frente a abajo hacia arriba) y control md_
  report.py              informe HTML y volcado en Excel
  passthrough.py         ARDL de traspaso, respuestas a choques y pruebas
  passthrough_report.py  informe HTML y Excel del traspaso
scripts/                 un actualizador/descargador por fuente de datos + la comparación WEO independiente
data/                    libros de insumos (vea DATA.md); data/backups/ lo ignora git
outputs/                 resultados de las corridas (git ignora diagnostics/)
docs/                    referencias de CLI, datos, configuración y operación; notas de investigación
docs/es/                 esta traducción
```

## Orden de lectura

¿Recién llega al proyecto? Lea los documentos en este orden:

1. **Este README:** qué hace el flujo, la preparación y el comando único de cada ronda.
2. **[RUNBOOK.md](RUNBOOK.md):** correr una ronda de principio a fin, revisar el informe antes de
   compartirlo y resolver las fallas comunes.
3. **[ARQUITECTURA.md](ARQUITECTURA.md):** por qué el código está hecho así y las decisiones que
   mueven las cifras. Léalo antes de cambiar cualquier cosa que afecte los pronósticos.
4. **[DATA.md](DATA.md):** qué hay en cada libro, de dónde viene y los problemas de datos abiertos.
5. **[CONFIG.md](CONFIG.md):** cada clave de `configs/*.yaml`, para cuando cambie países, regiones,
   modelos o umbrales.
6. **[CLI.md](CLI.md):** una referencia de consulta: cada comando, cada opción y los archivos que
   lee o escribe.
7. **[docs/research/](../research/)** (opcional, en inglés): los hallazgos de la curva de Phillips
   y la retrospectiva del proyecto.

## Documentación

| Documento | Léalo cuando quiera… |
|---|---|
| [ARQUITECTURA.md](ARQUITECTURA.md) | entender *por qué* el código está hecho así: mapa de módulos, las ~10 decisiones metodológicas que mueven las cifras, defectos conocidos |
| [CLI.md](CLI.md) | consultar cualquier comando, sus opciones y qué lee y escribe |
| [DATA.md](DATA.md) | saber qué hay en cada libro de `data/`, las convenciones de las hojas y qué se actualiza solo y qué a mano |
| [CONFIG.md](CONFIG.md) | cambiar países, regiones, horizonte, modelos o metas en `configs/*.yaml` |
| [RUNBOOK.md](RUNBOOK.md) | hacer una corrida de producción de principio a fin, revisar el resultado y resolver fallas comunes |
| [docs/research/](../research/) | leer los hallazgos de la curva de Phillips y la retrospectiva del proyecto (en inglés) |

## Validación

Todavía no hay pruebas automatizadas. Para validar un cambio, corra el flujo con un subconjunto
pequeño de `countries` en una copia de la configuración y revise el `*_report_<fecha>.html`
resultante (vea la lista de control del RUNBOOK).

## Licencia

Vea [LICENSE](../../LICENSE).
