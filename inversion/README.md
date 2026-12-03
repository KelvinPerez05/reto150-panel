# Bot de inversión (ETFs + acciones UE/EE. UU.) · coste cero

> Aviso: el repositorio y el panel son públicos (aunque no indexados). Mientras sea simulación da igual; con dinero real, los importes se verían.

Bot automático que **lee el mercado y decide con lógica** sobre unos 90 candidatos: ETFs UCITS y grandes acciones europeas y americanas. Se ejecuta solo en GitHub Actions de lunes a viernes y te explica cada decisión por Telegram.

```
Yahoo (gratis) → régimen de mercado → puntuación multifactor → cartera con límites
              → reglas de riesgo → órdenes (Trading 212) → registro → Telegram con motivos
```

> Arranca en **dry_run con simulación propia**: lleva una cartera ficticia de 1.000 € en `state/state.json` y la gestiona como si fuera real, sin bróker ni dinero. Es paper trading gratis desde el primer día.

## Cómo decide

**1. Régimen de mercado** (`bot/regime.py`). Cuatro señales, cada una suma +1, 0 o −1:

| Señal | Qué mira |
|---|---|
| Tendencia | MSCI World (EUNL) sobre su media de 200, y media de 50 por encima de la de 200 |
| Amplitud | % de candidatos por encima de su media de 200 |
| VIX | el nivel de miedo del mercado |
| Momentum | rentabilidad de 6 meses del MSCI World |

Puntuación ≥ 2 → **alcista** (95 % en bolsa). ≤ −1 → **riesgo** (25 %). En medio, **neutral** (60 %). El resto va a bonos si están en tendencia; si no, a un ETF monetario.

**2. Filtros** (`bot/brain.py`). Se descarta lo que no tiene histórico suficiente, tiene datos viejos, poca liquidez, no está en Trading 212, cotiza por debajo de su media de 200, o va a presentar resultados en los próximos 5 días (esto último solo para compras nuevas).

**3. Nota multifactor.** Se calcula por percentiles dentro de los candidatos:
- momentum de 12 meses sin el último mes (35 %);
- momentum de 6 meses (20 %);
- fuerza relativa frente al mercado (15 %);
- calidad de la tendencia (10 %);
- baja volatilidad (10 %);
- baja caída reciente (10 %).

En las acciones, un 25 % de la nota sale de los fundamentales: rentabilidad sobre el capital (ROE), márgenes, deuda y PER futuro. Lo que cotiza en USD tiene una pequeña penalización por el coste de cambio.

**4. Cartera.**
- Entran los 6 mejores (configurable).
- Freno de rotación: lo que ya tienes se mantiene mientras siga en el top 12.
- Máximo 2 valores por sector.
- No entran dos valores con correlación superior a 0,85.
- Pesos según nota y volatilidad, con tope del 15 % por acción y del 30 % por ETF.

**5. Cuándo opera.** Rebalanceo completo una vez al mes. Entre medias, solo si el régimen empeora, y siempre para reducir riesgo.

Todos los umbrales están en `config.yaml`. Los candidatos están en `universe.csv`: añade o quita filas libremente. Lo que no tenga datos o no esté en Trading 212 se descarta solo y lo verás en el informe.

## Estructura

| Archivo | Qué hace |
|---|---|
| `config.yaml` | Todos los parámetros |
| `universe.csv` | Candidatos: ticker de Yahoo, tipo, región, sector, divisa, ISIN, símbolo en Trading 212 y papel (equity/bond/cash) |
| `bot/data.py` | Precios, VIX y EUR/USD desde Yahoo; fundamentales con caché semanal |
| `bot/features.py` | Indicadores por valor (en EUR) |
| `bot/regime.py` | Lectura del mercado |
| `bot/brain.py` | Filtra, puntúa, elige, pondera y explica |
| `bot/risk.py` | De pesos a órdenes: topes, colchón, tolerancia, regla de los dos meses e interruptor por drawdown |
| `bot/broker_t212.py` | Trading 212: localiza cada valor por ISIN o por símbolo + divisa; nunca reintenta órdenes |
| `bot/main.py` | Orquesta todo y simula la cartera cuando aún no hay bróker |
| `backtest.py` | Prueba el mismo cerebro sobre ~15 años |
| `tests/` | 16 pruebas; se ejecutan antes de cada pasada y, si alguna falla, el bot no opera |

## Puesta en marcha

Vive dentro del repositorio del panel (`reto150-panel`):
- código en `inversion/`
- workflow en `.github/workflows/inversion.yml`
- estado y datos del panel en la rama **`datos-inversion`**, que se crea sola en la primera ejecución y no dispara compilaciones de Pages

### 1. Primera ejecución
Ve a **Actions → bot-inversion → Run workflow**. En el log verás el régimen, el top 5 y las compras simuladas. Al terminar, la sección "Bot de inversión" del panel se llena sola (puede tardar unos 5 minutos por la caché de GitHub). Después se ejecuta solo cada día laborable.

### 2. Para probar en local
```bash
cd inversion
pip install -r requirements.txt
python -m pytest -q
python -m bot.main          # deja el estado en inversion/state/
```

### 3. Telegram (gratis)
1. En Telegram, habla con **@BotFather**, escribe `/newbot` y copia el token.
2. Escribe algo a tu bot y abre `https://api.telegram.org/bot<TOKEN>/getUpdates` para ver el `chat.id`.
3. Guárdalos como secrets `TELEGRAM_TOKEN` y `TELEGRAM_CHAT_ID`.

### 4. Healthchecks.io (gratis)
Crea un check diario y guarda su URL de ping como `HEALTHCHECK_URL`. Si un día el bot no se ejecuta, te avisa.

### 5. Trading 212 (más adelante)
1. Abre una cuenta **Invest en EUR**, pasa al modo **Práctica** y genera la API key y el secret.
2. Guárdalos como `T212_API_KEY` y `T212_API_SECRET`.
3. Crea la variable `BOT_MODE=demo`.

Al conectar, el bot localiza cada candidato en Trading 212. Si un símbolo es ambiguo (por ejemplo, SAN es a la vez Santander y Sanofi), lo descarta y te pide que añadas el ISIN en `universe.csv`.

### Claves
Repositorio → **Settings → Secrets and variables → Actions**:
- **Secrets**: `T212_API_KEY`, `T212_API_SECRET`, `ALLOW_LIVE`, `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `HEALTHCHECK_URL`.
- **Variables**: `BOT_MODE` = `dry_run` | `demo` | `live`.

## Seguridad
- `live` exige **dos** llaves: `BOT_MODE=live` y el secret `ALLOW_LIVE=yes`.
- Solo toca los valores de `universe.csv`; el resto de posiciones de la cuenta se ignoran.
- Si la cartera cae más del 25 % desde su máximo, se detiene. Se reactiva a mano: pon `"halted": false` en `state.json` de la rama `datos-inversion`.
- Nunca duplica ni reintenta una orden.
- Regla de los dos meses: no recompra en 61 días lo vendido con pérdida.

## Backtest
```bash
pip install -r requirements.txt
python backtest.py --years 15
```
Compara el bot con mantener el MSCI World: rentabilidad anual (CAGR), volatilidad, caída máxima, Sharpe y rotación. **Ojo:** el universo de acciones es el de hoy, lleno de empresas que salieron bien (sesgo de supervivencia). Los resultados de las acciones saldrán inflados. Los de ETFs y régimen son más fiables.

## Costes
Todo es gratis: Yahoo, GitHub Actions (2.000 min/mes en repos privados), Telegram, Healthchecks y Trading 212 sin comisión. Lo único que se paga es el 0,15 % de cambio en las acciones en USD y el spread de cada operación.

## Pendiente
- [ ] Primera ejecución en GitHub: comprobar que Yahoo devuelve los datos.
- [ ] Backtest y ajuste de parámetros.
- [ ] Unas semanas de simulación propia.
- [ ] Trading 212 en demo (de 1 a 3 meses) y revisión de los candidatos que no encuentre.
- [ ] Capa de IA supervisora (Claude revisa el plan y las noticias, y puede vetar operaciones).
