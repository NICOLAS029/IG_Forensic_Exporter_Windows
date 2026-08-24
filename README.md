# IG Forensic Exporter

Aplicación de escritorio para Windows que usa **Instaloader** para exportar listas
de seguidores y seguidos de un perfil de Instagram al que la sesión autenticada
pueda acceder.

## Instalación

1. Instala Python 3.11 o superior desde python.org.
   Durante la instalación, marca "Add Python to PATH".
2. Descomprime esta carpeta.
3. Ejecuta `INSTALAR.bat`.
4. Ejecuta `EJECUTAR.bat`.

## Uso

1. Escribe tu nombre de usuario de Instagram sin `@` y tu contraseña.
   No uses el correo electrónico en el campo de usuario.
2. Pulsa "Iniciar sesión".
   - Si tienes 2FA, la aplicación solicitará el código.
   - La contraseña NO se guarda.
   - Si dejas marcada la opción de sesión, se guarda una cookie de sesión local.
3. Si Instagram pide checkpoint o bloquea el login:
   - pulsa "Crear sesión desde navegador";
   - indica el navegador que usarás, por ejemplo `chrome`;
   - si aún no iniciaste sesión, responde "No" para abrir Instagram;
   - inicia sesión manualmente y completa cualquier aviso de seguridad;
   - cierra todas las ventanas de ese navegador;
   - vuelve a pulsar "Crear sesión desde navegador";
   - indica el mismo navegador y responde "Sí" para importar la sesión.
4. Escribe el perfil objetivo sin @.
5. Elige carpeta de salida.
6. Usa:
   - Exportar seguidores
   - Exportar seguidos
   - Exportar ambos + análisis

## Archivos generados

Con "ambos + análisis":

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

El SHA-256 acredita que un archivo no ha cambiado desde que fue hasheado.
No acredita que Instagram haya entregado el 100 % de la lista.

Instagram puede aplicar:
- rate limiting;
- checkpoints;
- bloqueos temporales;
- restricciones sobre perfiles privados;
- cambios en endpoints internos.

Si aparece `401 Unauthorized` con `Please wait a few minutes before you try again`,
detén los intentos, espera 30-60 minutos y revisa Instagram desde el navegador o
teléfono de la cuenta para completar cualquier aviso de seguridad.

Si aparece `Checkpoint required`, completa la verificación oficial en Instagram
desde el navegador o teléfono. La app puede abrir el enlace y copiarlo al
portapapeles, pero la verificación debe completarse manualmente en Instagram.

Si aparece `429 Too Many Requests`, Instagram limitó temporalmente las consultas
desde esa cuenta, sesión o IP. Cierra la app y espera; si hubo varios intentos
seguidos, puede requerir 12-24 horas antes de volver a probar.

Conserva el directorio original como RAW y analiza una copia.

## Seguridad

El archivo de sesión se guarda en:

`%APPDATA%\IGForensicExporter\sessions\`

Ese archivo contiene cookies de autenticación. Debe tratarse como una credencial:
no lo envíes por correo, mensajería ni lo compartas con terceros.

## Uso autorizado

Utiliza la herramienta únicamente sobre cuentas/datos a los que tengas acceso
legítimo y conforme a la normativa y políticas aplicables.


## Opcional: crear un .EXE

Si prefieres usarlo como ejecutable independiente, después de instalar las
dependencias ejecuta `CREAR_EXE.bat`.

El resultado quedará en:

`dist\IG_Forensic_Exporter.exe`

PyInstaller compila el programa en tu propio equipo Windows; no necesitas
pagar ninguna licencia.
