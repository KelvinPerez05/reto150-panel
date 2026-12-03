# reto150-panel

Panel en GitHub Pages: https://kelvinperez05.github.io/reto150-panel/

- **Bots cripto A–D**: los datos los sube el portátil a la rama `datos` (`datos.json`).
- **Bot de inversión (ETFs + acciones)**: código en `inversion/`; lo ejecuta GitHub Actions (`.github/workflows/inversion.yml`) cada día laborable y publica `inversion.json` en la rama `datos-inversion`. Más detalles en `inversion/README.md`.
- **Reto Lucid MNQ (pestaña `lucid.html`)**: ocho bots en paper contra las reglas de la LucidFlex 50K. Las tareas diarias de Claude aplican sus operaciones con `lucid/publicar.sh ops.json`, que actualiza `lucid.json` en la rama `datos-lucid`.
