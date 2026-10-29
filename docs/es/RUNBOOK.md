# Guía de operación (runbook)

> Traducción al español de [docs/RUNBOOK.md](../RUNBOOK.md). La versión en inglés es la de
> referencia: si las dos difieren, vale la inglesa.

Cómo producir y revisar una ronda de pronóstico. Para cada comando y sus opciones, vea
[CLI.md](CLI.md).

## La ronda: un comando

Abra una terminal **en la raíz del repositorio**, en el entorno **base de Miniconda** (no `cepal`).
Cierre los libros `data/*.xlsx` en Excel; los controles previos se detienen si alguno está abierto.

1. **Vista previa.** Cada paso de datos corre en modo de prueba; no se escribe nada y no se
   pronostica nada.

   ```bash
   python run_round.py --config configs/cpi.yaml --dry-run
   ```

   Lea el informe de cada paso:
   - IPC: meses nuevos, países revisados y países que le faltan al Hub.
   - PIB: la tabla de fuentes por país y las fuentes rechazadas.
   - Descargadores: `replaced / kept` por hoja. Una línea que dice **"NOT adopted: … new
     column(s)"** es normal. Lista covariables disponibles en la fuente que esta ronda no agregará.

2. **Corrida.**

   ```bash
   python run_round.py --config configs/cpi.yaml
   ```

   ```bash
   python run_round.py --config configs/gdp.yaml
   ```

   El resumen al final de la ronda lista cada paso con OK, WARN o FAIL. La carpeta de la corrida
   contiene `<cpi|gdp>_report_<fecha>.html`, `<cpi|gdp>_forecast_tables_<fecha>.xlsx`,
   `forecasts.xlsx`, `weo_comparison.html` (IPC), `round.log`, `inputs/` y `manifest.json`.

3. **Confirmar (commit) la vintage de datos.** El commit lo hace usted a mano:

   ```bash
   git add data/lac_cpi.xlsx data/lac_gdp.xlsx data/lac_exog.xlsx
   ```

4. **Revisar el informe** con la lista de control de abajo antes de compartirlo.

**No hace falta correr nada en DDE-Data-Hub antes.** El IPC reciente del pronóstico viene de la
tabla publicada del Hub (banco central primero, Alphacast para el resto). Para IPC, la ronda:
- actualiza las cachés en bruto de IPC y de expectativas del Hub (`refresh_hub.py`);
- después reconstruye la tabla del Hub con su ETL (`python -m src.etl.run_etl --no-email
  --no-load`) cuando tiene más de 12 horas. Escribe los archivos de `data/curated/` del Hub, pero no
  envía correo ni toca el libro de SharePoint.

La actualización de cachés:
- **Solo gasta descargas de Alphacast cuando los datos están desactualizados.** La vista previa
  imprime el plan y `Alphacast downloads planned: N`.
- **Nunca corre `report.py` y nunca envía correos.**

Las fuentes gratuitas de los bancos centrales (Focus del BCB de Brasil y el BCCh de Chile) se
actualizan en cada ronda. Para omitir el paso del Hub, pase `--no-hub-refresh`; para pasar por alto
las reglas de antigüedad, pase `--force-hub`. Si la tabla de IPC del Hub tiene más de 35 días, la
ronda se detiene; reconstrúyala, o pase `--allow-stale-hub` para pronosticar de todos modos.

**Adoptar covariables nuevas.** Es una decisión puntual, no parte de la ronda de rutina:
1. Corra `python run_round.py --config configs/cpi.yaml --adopt-new-covariates`.
2. Compare sus tablas de posiciones y líneas regionales con la carpeta de la ronda anterior.
3. Haga el commit si la conserva.

Las rondas siguientes actualizan las columnas nuevas automáticamente.

## Lista de control antes de compartir

**Resumen de la ronda / `round.log`:**
- [ ] Ningún `FAIL`. Todo `WARN` se entiende: una descarga fallida significa que esa covariable
      conservó los valores de la ronda anterior.
- [ ] `forecast` no lista países fallidos. Un país fallido **falta en todas las medianas
      regionales**; busque `Traceback` en `round.log`.
- [ ] No aparece `[WEO] fetch failed`. Si aparece, el informe no tiene comparación con el FMI.

**Parte superior del informe (`*_report_<fecha>.html`):**
- [ ] **Cifras clave:** el último dato observado de cada región es el mes esperado, y los años de
      pronóstico se ven plausibles junto a la columna del FMI.
- [ ] **Gráfico de países frente al FMI:** mire los países con las líneas más largas (las mayores
      brechas).

**Anexo C (benchmark regional), en el informe:**
- [ ] El RMSE del pronóstico publicado (de abajo hacia arriba) supera al ingenuo en todas las
      regiones. Si el directo es mucho mejor *y* el valor p de DM es bajo (< 0,05) en una región,
      anótelo; es una señal para el modelado, aunque la cifra publicada sigue siendo la de abajo
      hacia arriba.
- [ ] **`md_ check`**: nuestra mediana observada frente al `md_*` publicado por la CEPAL en los
      últimos 24 meses. Menos de ~0,3pp es un matiz de vintage. Un salto respecto de la ronda
      anterior significa que cambiaron los datos de origen de un país; vea
      [DATA.md](DATA.md#precedencia-y-vintages).
- [ ] La línea regional se une al pronóstico sin un escalón visible. Un escalón suele indicar que
      falló un país miembro.

**Anexo F (escenarios de IPC), en el informe:**
- [ ] Petróleo +20% y la depreciación suben la inflación regional, y petróleo −20% la baja. Una
      región con el signo contrario, o un país con un cambio grande de signo contrario en la tabla
      por país, apunta a un coeficiente espurio de la covariable en los modelos de ese país.
- [ ] Una región con ~0 suele tener como país mediano uno sin cambio o sin covariables. Es lo
      esperado, no un error ([CONFIG.md](CONFIG.md#scenarios)).

**Detalles por país (y anexo E para el detalle de los modelos):**
- [ ] El último dato observado de cada país es el periodo esperado. Para PIB, compárelo con la tabla
      de actualización.
- [ ] Anote qué países recurrieron al **ingenuo**. Un salto repentino de ese número respecto de la
      ronda anterior es una señal.
- [ ] Ningún pronóstico se aplana (árboles degenerados) ni muestra deflación inverosímil. El filtro
      ya debería excluir ambos casos.
- [ ] VEN es ingenuo por diseño (`force_naive`).
- [ ] PIB: la línea "Not forecast, data too old" del encabezado del informe nombra solo los países
      esperados (hoy VCT).

**Frente al WEO:**
- [ ] En `weo_comparison.html`, investigue cualquier país a más de 2pp del WEO. Las causas
      habituales son un error de datos o un último dato desactualizado.

## Comparar con corridas anteriores

- **Las corridas anteriores al 2026-10-27 16:00** proyectaban el petróleo y los demás precios de
  mercado extrapolando su variación a 12 meses (un alza pasada seguía), dejaban que
  `linreg`/`random_forest` usaran las covariables de los 11 meses siguientes, y dejaban que theta y
  ETS ajustaran patrones estacionales que la inflación a 12 meses no tiene. Corregido todo junto
  (ARQUITECTURA.md): la precisión del backtest no cambia (mediana 2,00 → 2,03pp sin ARG, VEN, HTI,
  SUR), pero los pronósticos ya no suben a lo largo de 2027 (R01 dic 2027 4,26 → 3,94%; Brasil 2027
  6,2 → 3,7%).
- **Las corridas anteriores al 2026-10-27** evaluaban el backtest con los valores futuros reales de
  las covariables, así que los modelos con covariables parecían mejores de lo que pueden ser en
  tiempo real, y calculaban los valores p de DM como si los errores a varios pasos fueran
  independientes. Desde el 2026-10-27: error mediano del backtest del IPC 1,92 → 2,16pp,
  calificaciones de confiabilidad 9/18/6 → 2/22/9 (alta/media/baja). Los backtests del PIB además
  dejan fuera de los puntajes 2020T1–2021T4 (se muestran aparte), así que los RMSE del PIB no son
  comparables antes y después de esa fecha. Los niveles pronosticados cambiaron poco salvo donde
  cambió la composición del ensamble (IPC R01 2027 4,04 → 4,24%).
- **Las corridas de PIB anteriores al 2026-10-14** calculaban el horizonte en meses y lo aplicaban a
  pasos trimestrales, con lo que pronosticaban unas 3 veces más lejos. Sus cifras del "WEO del FMI"
  eran de inflación, y sus insumos mezclaban series con y sin ajuste estacional. No las compare con
  las corridas actuales.
- **Las corridas anteriores al 2026-10-26** mantenían planas todas las covariables en su último
  valor durante el pronóstico (la proyección ARIMA siempre fallaba en silencio), y usaban el petróleo, los alimentos y el DXY como la
  variación de un mes, y UST10Y como variación mensual. Desde el 2026-10-26 toman la forma del
  objetivo (DATA.md), lo que cambia qué covariables pasan los filtros y los pronósticos que las usan.
- **Las corridas de PIB anteriores al 2026-10-26** armaban las medianas regionales con el último
  modelo ajustado de cada país en vez de su pronóstico publicado (el ensamble), con diferencias de
  hasta 1,2pp. Las cifras por país eran correctas; no use las cifras regionales de PIB de esas
  corridas. Las corridas de IPC no se vieron afectadas.
- **Las corridas de IPC anteriores al 2026-10-14** empalmaban los `md_*` de la CEPAL en la historia
  regional observada, usaban las hojas de brechas de la curva de Phillips como covariables para
  BRA/CHL/COL/MEX/PER y las hojas manuales de ARG para ARG. Las líneas regionales pueden diferir por
  cualquiera de esas razones.

## Solución de problemas

| Síntoma | Causa | Solución |
|---|---|---|
| `ImportError … statsforecast` | Corriendo en el entorno `cepal` | Cambie al base de Miniconda; `pip install -r requirements.txt` |
| Controles previos: `open in Excel` | Un libro está abierto | Ciérrelo y vuelva a correr |
| Paso `hub cache age`: `hub cache is N days old and was not refreshed` | Falló el paso de actualización del Hub (vea su salida: claves de Alphacast agotadas, red) | Corrija y vuelva a correr, o use `--allow-stale-hub` |
| El paso del Hub planea 0 descargas pero el IPC sigue atrasado | La caché se descargó hace poco y Alphacast todavía no publicó meses nuevos | Esperado; reintenta a los 7 días. `--force-hub` para descargar igual |
| `DDE-Data-Hub not found` / `Hub cache not found` | `DDE_HUB_ROOT` incorrecto | Defina `DDE_HUB_ROOT` con la ruta de la copia del Hub |
| `Hub expectations panel not found` | El flujo de expectativas del Hub nunca se corrió | `python -m workflows.expectations` en DDE-Data-Hub |
| Actualización de PIB: `UNCHANGED, all sources rejected` | La fuente no coincide con el archivo, o tiene un quiebre | Esperado para SLV y JAM, y para ECU y LCA mientras CEPALSTAT esté truncado (vea [DATA.md](DATA.md#problemas-de-datos-abiertos)) |
| Actualización de PIB: un país antes automatizado ahora se rechaza | La fuente revisó o quebró su serie | Revise esa fuente; mientras tanto el archivo conserva sus últimos valores |
| `WARN` en la actualización de PIB: `CEPALSTAT returned only N countries` | La API de CEPALSTAT devuelve una respuesta truncada (desde el 2026-10-19 se corta en Costa Rica) | No es fatal. Los países que faltan recurren al FMI o conservan sus valores; ninguna serie se acorta. Vuelva a correr cuando CEPALSTAT entregue el conjunto completo |
| Actualización de PIB: `ends …, before the file` | La fuente va atrasada respecto de los datos del archivo | Esperado; el archivo conserva sus datos más nuevos |
| `[stale] … skipped` / `skipped, data too old to forecast` | Los datos de un país terminan más de `max_stale_periods` detrás del panel (VCT) | Esperado. Se nombra en el encabezado del informe y queda fuera de las medianas |
| Un paso de descarga da `WARN` con `request failed` | API caída o con límite de solicitudes | No es fatal; vuelva a correr más tarde, o solo ese script |
| `GSCPI failed: Excel file format cannot be determined` | Cambió el archivo de la Fed de Nueva York en esa URL | No es fatal; actualice `EXTERNAL` en `fetch_global_exog.py` |
| El benchmark de una región muestra `direct forecast failed` | Serie regional demasiado corta o error de ajuste | Solo es referencia; la mediana publicada de abajo hacia arriba no se ve afectada. Vea `round.log` |
| Un país vuelve todo NaN, o desaparece de las medianas | Una larga racha de NaN al final, o una celda no numérica en su columna objetivo | Revise la columna en el libro objetivo |
| `[backtest] <modelo> failed at origin <AAAA-MM>: …` | El modelo no pudo ajustarse en ese origen del backtest | Se evalúa con sus demás ventanas (se descarta si no tiene ninguna). Lea el mensaje; para ver la traza, vuelva a correr ese país en una configuración de desarrollo con `debug=True` en `fit_predict` |
| `[backtest] covariates failed at origin …` / `[regional backtest] …` | Falló la reconstrucción de las covariables con datos hasta ese origen | Los modelos con covariables fallan en ese origen y se evalúan con los demás. Lea el mensaje |
| `[fit-failed] <modelo>: …` | Falló el reajuste final con la serie completa | El modelo queda fuera del pronóstico y aparece con el motivo en el anexo E |
| Un paso de descarga da `WARN` con `[warn] not refreshed (pipeline covariates): …` | No se pudo descargar una covariable que usa el flujo | Conserva sus valores anteriores y se proyecta desde su último mes. Vuelva a correr ese script cuando la fuente vuelva |
| `[projection failed for <covariable> …; carrying last value]` | La proyección ARIMA de la covariable lanzó un error | Esa covariable queda plana para ese país. Revise el mensaje; suele ser un cambio de biblioteca |
| `KeyError: '<ISO>'` en `load_country` | El país está en la configuración pero no tiene columna de datos (p. ej. HTI para PIB) | Esperado para países sin fuente; o agregue una entrada en `country_aliases` |

## Mantenimiento

- Las carpetas de corridas viejas en `outputs/diagnostics/` se pueden borrar cuando quiera. Cada una
  es autónoma, con su propio `inputs/`.
- `data/backups/` crece en un archivo por cada paso de actualización. Pódelo de vez en cuando; el
  historial de git es el respaldo a largo plazo.
