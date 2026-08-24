# IG Forensic Exporter

Aplicación de escritorio para Windows que exporta seguidores y seguidos de un
perfil de Instagram a CSV/XLSX usando una sesión persistente de Chromium
controlada por Playwright.

La autenticación se realiza manualmente dentro del navegador visible. La app no
guarda usuario ni contraseña.

## Instalación

1. Instala Python 3.11 o superior desde python.org.
   Durante la instalación, marca "Add Python to PATH".
2. Descomprime esta carpeta.
3. Ejecuta `INSTALAR.bat`.
4. Ejecuta `EJECUTAR.bat`.

`INSTALAR.bat` instala las dependencias Python y descarga Chromium para
Playwright con:

`python -m playwright install chromium`

## Login

1. Pulsa `Abrir Instagram / Iniciar sesión`.
2. Se abrirá una ventana Chromium administrada por Playwright.
3. Inicia sesión manualmente en Instagram.
4. Completa manualmente cualquier 2FA, CAPTCHA, checkpoint o aviso de seguridad.
5. Cuando puedas navegar normalmente en Instagram, vuelve a la app.
6. Pulsa `Verificar sesión`.
7. La interfaz mostrará uno de estos estados:
   - `Sesión activa`
   - `Sesión no autenticada`
   - `Sesión expirada`

La sesión queda guardada en el perfil persistente local de Chromium:

`%APPDATA%\IGForensicExporter\browser_profile\`

Ese perfil contiene cookies sensibles y debe tratarse como una credencial.

## Cambiar cuenta o borrar sesión local

Pulsa `Cambiar cuenta / Cerrar sesión local`. La app pedirá confirmación antes
de borrar el perfil persistente local.

Esto no cierra sesiones de Instagram en Chrome, Edge, teléfono u otros
dispositivos. Solo borra la sesión local usada por esta herramienta.

## Exportación

1. Verifica que el estado sea `Sesión activa`.
2. Escribe el perfil objetivo sin `@`.
3. Elige carpeta de salida.
4. Usa:
   - `Exportar seguidores`
   - `Exportar seguidos`
   - `Exportar ambos + análisis`

La app obtiene solamente información que la cuenta autenticada puede ver
normalmente. Si el perfil es privado y la cuenta no tiene acceso, se mostrará un
error y la adquisición se detendrá.

## Archivos generados

Con `Exportar ambos + análisis`:

- `followers.csv`
- `following.csv`
- `mutuos.csv`
- `no_lo_siguen.csv`
- `solo_seguidores.csv`
- `ig_forensic_export.xlsx`
- `metadata.json`
- `hashes_sha256.txt`

Los CSV se escriben con UTF-8 BOM para abrirlos cómodamente en Excel.

## Nota forense importante

El SHA-256 acredita que un archivo no ha cambiado desde que fue hasheado. No
acredita que Instagram haya entregado el 100 % de la lista.

Instagram puede aplicar:

- rate limiting;
- checkpoints;
- bloqueos temporales;
- restricciones sobre perfiles privados;
- cambios en endpoints internos o respuestas de red.

Si aparece `429 Too Many Requests` o un aviso de espera, detén los intentos y
revisa Instagram manualmente desde el Chromium de la app o desde el teléfono de
la cuenta. Si hubo varios intentos seguidos, puede requerir esperar antes de
volver a probar.

La herramienta no implementa bypasses de CAPTCHA, 2FA, checkpoints, rate limits,
fingerprinting, proxies ni mecanismos para ocultar automatización.

Conserva el directorio original como RAW y analiza una copia.

## Opcional: crear un .EXE

Ejecuta `CREAR_EXE.bat`.

El resultado quedará en:

`dist\IG_Forensic_Exporter.exe`

Playwright necesita Chromium instalado en la máquina donde se ejecute. En un
equipo nuevo, antes de abrir el EXE instala Chromium con:

`python -m playwright install chromium`

Si prefieres evitar ese paso, ejecuta la aplicación con `EJECUTAR.bat` después
de correr `INSTALAR.bat` en la misma carpeta.
