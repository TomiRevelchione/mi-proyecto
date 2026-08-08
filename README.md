# Monitor de vuelos — Japón 2027

Script que consulta diariamente el precio de dos tramos (Buenos Aires ⇄ Roma y
Roma ⇄ Tokio, abril 2027) vía [SerpApi](https://serpapi.com/google-flights-api)
(motor `google_flights`) y manda un mail con el resumen y la variación
histórica. Pensado para llegar a la ventana de compra (septiembre-noviembre
2026 para un vuelo de abril 2027) sabiendo cuál es el precio bueno.

Solo usa la librería estándar de Python 3.11+ (nada que instalar).

## ⚠️ Limitación importante: equipaje despachado

**SerpApi no tiene un filtro de valija despachada.** Se verificó la
documentación oficial antes de escribir el código:

- El único parámetro de equipaje, `bags`, es de **equipaje de mano**, no de
  valija despachada.
- Existe un campo `baggage_prices` con precios reales de valija, pero **no
  viene en la búsqueda principal**: hay que hacer una consulta aparte pasando
  `booking_token`. Como el itinerario completo (ver más abajo) ya necesita
  2 consultas por ruta, sumar esta sería una tercera — **triplicaría** el
  consumo de cuota en vez de duplicarlo. No se usa por eso.

**Lo que el script hace en su lugar** (en este orden, tal como quedó
diseñado):

1. Revisa el campo `extensions` de cada opción de vuelo que devuelve Google.
   Cuando una tarifa es Basic/Light, Google suele avisarlo ahí
   (`"Checked baggage for a fee"`, `"Basic Economy"`, etc.). Esas opciones se
   descartan.
2. Sobre la opción más barata que queda, **igual se suma un recargo
   configurable** (`suplemento_valija` en `RUTAS`, dentro de
   `flight_monitor.py`), porque la ausencia del aviso NO es una confirmación
   positiva de que la valija esté incluida — es solo que Google no marcó nada.
3. El mail **siempre** muestra el precio base y el precio con recargo por
   separado, y una frase explícita con el método usado (no queda escondido en
   un comentario del código).

En criollo: el número final es una **estimación conservadora**, no un precio
de compra confirmado. Antes de pagar, siempre conviene abrir el link de
Google Flights o el sitio de la aerolínea y confirmar que la tarifa incluye
valija despachada.

## Por qué cada ruta gasta 2 consultas (ida + vuelta)

Para una búsqueda ida y vuelta, `google_flights` no devuelve el viaje
completo en una sola llamada: la primera respuesta solo trae **opciones de
ida**, cada una con un `departure_token`. Para obtener las opciones de
**vuelta** que matchean (y el precio total combinado) hay que repetir la
consulta agregando ese `departure_token`. `flight_monitor.py` hace esto
automáticamente (`obtener_respuesta_ida` + `obtener_respuesta_vuelta` en el
código) para poder mostrar horarios y escalas de los dos tramos — es lo que
permite que el mail tenga el detalle completo que pediste (hora de salida y
llegada, fechas, aeropuerto de escala y cuánto dura cada una).

La consecuencia directa es que **cada ruta consume 2 consultas por corrida**,
no 1 — ver la sección de presupuesto más abajo, porque con 2 rutas eso ya
roza el límite del plan gratuito de SerpApi.

## Por qué la ruta a Tokio usa `NRT,HND` y no `TYO`

En la primera corrida real, la ruta Roma→Tokio devolvía "sin resultados" con
`arrival_id=TYO` (el código metropolitano), aunque la misma búsqueda sí
mostraba vuelos en el sitio de Google Flights. La documentación de SerpApi
solo confirma soporte explícito para **códigos de aeropuerto individuales,
separados por coma**, no para códigos de ciudad/metro como TYO. Por eso la
ruta B busca `NRT,HND` (Narita + Haneda) en vez de depender de `TYO`. Si en
el futuro sumás otro hub con código metropolitano (por ejemplo `LON` para
Londres), mejor listar los aeropuertos individuales a mano por la misma
razón.

## Filtro de escalas y duración (no negociable)

El objetivo es el vuelo más barato, pero no cualquiera: antes de mirar el
precio, el script descarta las opciones que no cumplan **todo** esto:

- Como máximo **1 escala**.
- Como máximo **25 horas** en total (vuelo + escala incluida, sin contar el
  tiempo ya en destino).
- Como máximo **3 horas de espera en la escala** (si hay 2 tramos con más
  tiempo muerto que eso en el medio, se descarta aunque el total de arriba
  todavía entre en las 25hs).

Configurable en `MAX_ESCALAS_POR_TRAMO`, `MAX_DURACION_HORAS_POR_TRAMO` y
`MAX_ESPERA_ESCALA_HORAS`, arriba de `flight_monitor.py`.

Este filtro se aplica **por tramo**: la ida y la vuelta se evalúan cada una
por separado (una vuelta con 2 escalas descarta la vuelta aunque la ida sea
directa). Recién sobre las opciones que pasan el filtro se aplica la
heurística de precio/equipaje de la sección anterior.

Si para una fecha **ninguna** opción cumple el filtro, la ruta se reporta
como fallida ese día (mismo tratamiento que "Google no devolvió resultados"
— ver "Manejo de errores" más abajo): no se inventa ni se relaja el límite
para forzar un resultado, y no se guarda nada en `prices.json`.

## Otra ambigüedad a verificar una vez a mano: ¿el precio ya es total para 2?

La documentación de SerpApi tampoco aclara si el campo `price`, cuando se
pide `adults=2`, ya es el **total para las 2 personas** o el precio **por
pasajero**. El script asume que ya es el total
(`PRECIO_YA_ES_TOTAL_PARA_TODOS_LOS_PASAJEROS = True` en
`flight_monitor.py`), que es el comportamiento más reportado para búsquedas
de ida y vuelta con más de un pasajero.

**Verificalo una sola vez** antes de confiar en los números: agarrá una de
las rutas y fechas, buscala manualmente en
[google.com/flights](https://www.google.com/flights) con 2 adultos, y
compará el precio que ves ahí contra el que te llegó por mail (restando el
recargo por valija, que es un agregado del script). Si en el sitio ves la
mitad del número del mail, cambiá el flag a `False` en la línea marcada como
`PRECIO_YA_ES_TOTAL_PARA_TODOS_LOS_PASAJEROS`.

## 1. Conseguir la API key de SerpApi

1. Creá una cuenta en [serpapi.com](https://serpapi.com/users/sign_up).
2. El plan gratuito da 100 búsquedas/mes — leé la sección de presupuesto más
   abajo antes de activar el cron diario: con 2 rutas y detalle de ida+vuelta
   ya son 120/mes, por encima del plan gratis (hay que correr día por medio
   o pasar a un plan pago).
3. Copiá la API key desde el [dashboard](https://serpapi.com/manage-api-key).

## 2. Generar el app password de Gmail

El envío usa SMTP de Gmail con app password (no la contraseña normal de la
cuenta):

1. Activá la verificación en dos pasos en tu cuenta de Google, si no la
   tenés: [myaccount.google.com/security](https://myaccount.google.com/security).
2. Andá a [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
3. Creá una app password nueva (nombre libre, por ejemplo "monitor-vuelos").
4. Google te muestra una contraseña de 16 caracteres una sola vez — esa es
   `SMTP_PASS`.

## 3. Cargar los 4 secrets en GitHub

En el repo: **Settings → Secrets and variables → Actions → New repository
secret**, y cargar:

| Secret | Valor |
|---|---|
| `SERPAPI_KEY` | La API key de SerpApi |
| `SMTP_USER` | Tu dirección de Gmail completa |
| `SMTP_PASS` | El app password de 16 caracteres (paso anterior) |
| `MAIL_TO` | La dirección a la que querés que llegue el mail (puede ser la misma) |

El workflow (`.github/workflows/monitor.yml`) los lee como variables de
entorno; nunca están hardcodeados en el código.

## 4. Probarlo sin gastar cuota

```bash
# 1. Genera preview.html usando los fixtures de fixtures/, sin llamar a la API
python flight_monitor.py --dry-run --no-mail

# 2. Abrí preview.html en el navegador y revisá que el diseño te sirva
```

Para probar el path de error (una ruta sin resultados, esperable al
principio porque abril 2027 todavía no está cargado), editá momentáneamente
el `"fixture"` de una ruta en `RUTAS` para que apunte a
`fixtures/route_sin_resultados.json`, corré de nuevo con `--dry-run
--no-mail` y confirmá que el mail describe el error en vez de romper.

Cuando el HTML te convenza, probá el envío real de una vez (sigue sin gastar
cuota de SerpApi porque `--dry-run` se mantiene):

```bash
python flight_monitor.py --dry-run
```

Recién cuando quieras consultar precios reales, sacá `--dry-run`:

```bash
python flight_monitor.py
```

Las variables de entorno (`SERPAPI_KEY`, `SMTP_USER`, `SMTP_PASS`,
`MAIL_TO`) tienen que estar seteadas en la terminal para una corrida real,
por ejemplo con un archivo `.env` cargado a mano o exportándolas antes de
correr el script (no se commitea ningún secret; `.env` está en
`.gitignore`).

Para dispararlo manualmente en GitHub Actions sin esperar al cron: pestaña
**Actions → Monitor de vuelos Japon 2027 → Run workflow**.

## 5. Agregar más rutas / comparar otros hubs de escala

`RUTAS`, arriba de `flight_monitor.py`, es una lista de diccionarios. Para
sumar un hub alternativo (por ejemplo Madrid en vez de Roma), agregá un
elemento nuevo con un `"codigo"` único:

```python
{
    "codigo": "B_MAD",
    "nombre": "Madrid (MAD) - Tokio (NRT/HND)",
    "origen": "MAD",
    "destino": "NRT,HND",  # aeropuertos individuales, no el codigo metropolitano TYO (ver mas arriba)
    "ida": "2027-04-12",
    "vuelta": "2027-04-24",
    "suplemento_valija": 140,
    "fixture": DIRECTORIO_BASE / "fixtures" / "route_b.json",
    "fixture_vuelta": DIRECTORIO_BASE / "fixtures" / "route_b_vuelta.json",
},
```

Ya hay 3 hubs alternativos (MAD, IST, DOH) comentados al final de `RUTAS`,
listos para descomentar. **Ojo con la cuota**: cada ruta nueva son ~60
consultas más por mes si corre todos los días (2 por corrida, ver abajo).

El total del viaje que se calcula en el mail siempre es la suma de **todas**
las rutas que tengan éxito ese día — si comparás varios hubs a la vez, vas a
querer mirar cada tarjeta por separado en vez del bloque de total, o ajustar
`RUTAS` para dejar activa una sola combinación por vez.

## Presupuesto de consultas a SerpApi

El plan gratuito de SerpApi da 100 búsquedas/mes. Cada ruta gasta **2
consultas por corrida** (ida + vuelta, ver más arriba). Con el cron diario:

- 2 rutas × 2 consultas × ~30 días = **120 consultas/mes** — ya supera el
  plan gratuito de 100/mes.
- Cada ruta adicional (MAD, IST, DOH...) suma ~60 consultas más por mes.

Opciones si te pasás de cuota:

1. **Correr día por medio** (más simple, gratis): baja las 2 rutas actuales
   a ~60 consultas/mes, con margen para sumar algún hub más adelante. En
   `.github/workflows/monitor.yml`, cambiar:

```yaml
- cron: "0 12 * * *"        # todos los días a las 12:00 UTC
```

por:

```yaml
- cron: "0 12 */2 * *"      # día por medio
```

2. **Pasar a un plan pago de SerpApi**: si preferís mantener la corrida
   diaria con las 2 rutas (o sumar hubs), el primer escalón pago (5.000
   búsquedas/mes) sobra de sobra. Frente al costo de los pasajes, suele ser
   la opción más simple.

## Manejo de errores

Abril 2027 está lejos: las aerolíneas suelen cargar la malla de horarios
recién ~360 días antes de la fecha de vuelo, así que al principio es
esperable que alguna ruta devuelva vacío.

- Si una ruta falla (sin resultados, error de red, error de SerpApi), el
  mail se manda igual con las rutas que sí funcionaron; la que falló aparece
  con el motivo del error a la vista, no oculto en logs.
- Nunca se escribe un precio nulo o inválido en `prices.json` — solo se
  persisten resultados exitosos.
- El script no crashea por una ruta caída: `flight_monitor.py` sale con
  código 0 si el mail se pudo mandar (o el archivo local se pudo escribir en
  `--no-mail`), aunque alguna ruta individual haya fallado. Solo sale con
  código distinto de 0 si el envío del mail en sí mismo falla.

## Estructura del repo

```
flight_monitor.py              # script principal, toda la config arriba del archivo
.github/workflows/monitor.yml  # cron diario 09:00 ARG + workflow_dispatch
fixtures/                      # respuestas de ejemplo de SerpApi, para --dry-run
  route_a.json                 # EZE-FCO, tramo de ida: una tarifa basica (se descarta) y una normal
  route_a_vuelta.json          # EZE-FCO, tramo de vuelta (respuesta simulada tras el departure_token)
  route_b.json                 # FCO-NRT/HND, tramo de ida, mismo patron
  route_b_vuelta.json          # FCO-NRT/HND, tramo de vuelta
  route_sin_resultados.json    # simula "Google no devolvio resultados" para probar errores
preview.html                   # ejemplo del mail generado con --dry-run --no-mail
prices.json                    # historico, se crea y commitea solo, no tocar a mano
```

## Notas de diseño (por si hay que retocar algo)

- El texto de `extensions` que usa el heurístico de equipaje viene en inglés
  a propósito (`hl=en`); si se cambia el idioma de resultados hay que
  actualizar `PALABRAS_CLAVE_SIN_VALIJA` a juego. El heurístico se aplica por
  separado al tramo de ida y al de vuelta, porque Google puede marcarlos
  distinto.
- El historial (`prices.json`) solo se actualiza en corridas reales
  (sin `--dry-run`), para que los datos de los fixtures nunca contaminen el
  histórico real de precios. Solo guarda el resumen (precio, aerolínea,
  escalas, duración) — el detalle de horarios/escalas de cada tramo se arma
  al vuelo para el mail y no se persiste, para no hacer crecer el archivo
  todos los días.
- Si se corre el script dos veces el mismo día (por ejemplo, cron +
  `workflow_dispatch` manual), la segunda corrida **reemplaza** la entrada
  del día en vez de duplicarla, así el mínimo histórico y la variación
  "vs. ayer" no se distorsionan.
- El precio final que se guarda y se muestra sale de la respuesta del
  **segundo** llamado (la de la vuelta, ya con el `departure_token`), porque
  esa es la que reflejaría el total combinado ida+vuelta. La estructura
  exacta de esa segunda respuesta no está 100% documentada por SerpApi; se
  asumió por simetría con la primera (mismo formato `best_flights`/
  `other_flights`/`price_insights`), y quedó validada contra una corrida real
  antes de darla por buena.
