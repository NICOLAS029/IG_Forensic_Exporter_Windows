# -*- coding: utf-8 -*-
"""
IG Forensic Exporter
Interfaz gráfica para exportar seguidores/seguidos de Instagram usando Instaloader.

Uso responsable:
- Utiliza únicamente cuentas y datos a los que tengas acceso legítimo.
- Instagram puede aplicar rate limits/checkpoints.
- El archivo de sesión contiene cookies sensibles. Protégelo como una credencial.
"""

import csv
import contextlib
import hashlib
import io
import importlib.util
import json
import os
import queue
import re
import subprocess
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo
except ModuleNotFoundError:
    Workbook = None

try:
    import instaloader
    from instaloader import (
        Instaloader,
        Profile,
        TwoFactorAuthRequiredException,
        BadCredentialsException,
        LoginException,
        ConnectionException,
        TooManyRequestsException,
        QueryReturnedBadRequestException,
        PrivateProfileNotFollowedException,
        ProfileNotExistsException,
    )
    try:
        from instaloader.__main__ import import_session as import_browser_session
    except Exception:
        import_browser_session = None
except ModuleNotFoundError:
    raise SystemExit(
        "Falta Instaloader.\n"
        "Ejecuta: python -m pip install -r requirements.txt"
    )

APP_NAME = "IG Forensic Exporter"
APP_VERSION = "1.0.0"

PROFILE_FIELDS = [
    "acquisition_utc",
    "target_username",
    "user_id",
    "username",
    "full_name",
    "is_verified",
    "is_private",
    "profile_url",
]

def safe_name(value: str) -> str:
    return "".join(c for c in value if c.isalnum() or c in "._-").strip("._-") or "perfil"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_instagram_wait_error(error) -> bool:
    text = str(error).lower()
    return (
        "please wait a few minutes" in text
        or ("401 unauthorized" in text and "graphql/query" in text)
        or "429 too many requests" in text
        or ("web_profile_info" in text and "too many requests" in text)
    )


def checkpoint_url_from_error(error) -> str:
    text = str(error)
    if "checkpoint required" not in text.lower() and "challengepicker" not in text.lower():
        return ""
    match = re.search(r"https://www\.instagram\.com/[^\s]+", text)
    return match.group(0).rstrip(").,") if match else ""


def is_instagram_checkpoint_error(error) -> bool:
    text = str(error).lower()
    return "checkpoint required" in text or "challengepicker" in text


def is_browser_admin_cookie_error(error) -> bool:
    text = str(error).lower()
    return (
        "requires admin" in text
        or "run as admin" in text
        or "shadow" in text and "admin" in text
    )


def browser_process_names(browser: str) -> list[str]:
    mapping = {
        "chrome": ["chrome.exe"],
        "edge": ["msedge.exe"],
        "firefox": ["firefox.exe"],
        "brave": ["brave.exe"],
        "chromium": ["chromium.exe", "chrome.exe"],
        "opera": ["opera.exe"],
        "opera_gx": ["opera.exe"],
        "vivaldi": ["vivaldi.exe"],
    }
    return mapping.get(browser, [])


def running_browser_processes(browser: str) -> list[str]:
    names = browser_process_names(browser)
    if not names:
        return []
    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
    except Exception:
        return []
    output = result.stdout.lower()
    return [name for name in names if f'"{name.lower()}"' in output]


def browser_cookie_lock_message(browser: str, error=None) -> str:
    suffix = f"\n\nDetalle técnico:\n{error}" if error else ""
    return (
        f"No pude leer las cookies de {browser} porque el navegador todavía las tiene bloqueadas.\n\n"
        "Haz esto:\n"
        "1. Confirma que Instagram ya quedó iniciado en ese navegador.\n"
        "2. Cierra todas las ventanas de ese navegador.\n"
        "3. Abre el Administrador de tareas y verifica que no quede el proceso del navegador abierto.\n"
        "4. Vuelve a esta app y pulsa otra vez 'Crear sesión desde navegador'.\n\n"
        "No ejecutes como administrador salvo que sea estrictamente necesario; primero intenta cerrando el navegador."
        f"{suffix}"
    )


def instagram_wait_message(action: str, error) -> str:
    return (
        f"Instagram rechazó temporalmente la acción: {action}.\n\n"
        "Mensaje recibido:\n"
        f"{error}\n\n"
        "No sigas reintentando ahora. Cierra la app, espera al menos 30-60 minutos, "
        "abre Instagram en navegador o en el teléfono con esa misma cuenta y verifica "
        "si aparece un checkpoint, captcha, correo de seguridad o aviso de actividad. "
        "Si hubo muchos intentos seguidos, espera 12-24 horas. Cuando Instagram permita "
        "navegar normalmente, vuelve a intentar desde esta app."
    )


class IGExporterApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry("820x650")
        self.minsize(760, 590)

        self.loader = None
        self.logged_user = None
        self.busy = False
        self.cancel_event = threading.Event()
        self.ui_queue = queue.Queue()

        appdata = os.getenv("APPDATA")
        self.app_dir = (Path(appdata) if appdata else Path.home()) / "IGForensicExporter"
        self.session_dir = self.app_dir / "sessions"
        self.session_dir.mkdir(parents=True, exist_ok=True)

        self.output_dir = tk.StringVar(value=str(Path.home() / "Documents" / "IG_Forensic_Exports"))
        self.login_user = tk.StringVar()
        self.login_password = tk.StringVar()
        self.target_user = tk.StringVar()
        self.save_session = tk.BooleanVar(value=True)
        self.status_text = tk.StringVar(value="Sin sesión iniciada.")
        self.progress_text = tk.StringVar(value="")

        self._build_ui()
        self.after(100, self._poll_ui_queue)

    def _build_ui(self):
        pad = {"padx": 12, "pady": 8}

        title = ttk.Label(self, text="IG Forensic Exporter", font=("Segoe UI", 18, "bold"))
        title.pack(pady=(14, 4))
        ttk.Label(
            self,
            text="Exporta seguidores/seguidos a CSV y genera cruces + hashes SHA-256.",
            font=("Segoe UI", 10),
        ).pack(pady=(0, 10))

        login_box = ttk.LabelFrame(self, text="1. Sesión de Instagram")
        login_box.pack(fill="x", padx=16, pady=8)

        ttk.Label(login_box, text="Usuario:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(login_box, textvariable=self.login_user, width=30).grid(row=0, column=1, sticky="ew", **pad)

        ttk.Label(login_box, text="Contraseña:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(login_box, textvariable=self.login_password, show="●", width=30).grid(row=1, column=1, sticky="ew", **pad)

        ttk.Checkbutton(
            login_box,
            text="Guardar sesión local (cookie) para no volver a escribir la contraseña",
            variable=self.save_session,
        ).grid(row=2, column=1, sticky="w", padx=12, pady=(0, 8))

        btns = ttk.Frame(login_box)
        btns.grid(row=0, column=2, rowspan=3, sticky="ns", padx=12, pady=8)
        ttk.Button(btns, text="Iniciar sesión", command=self.login_with_password).pack(fill="x", pady=4)
        ttk.Button(btns, text="Crear sesión desde navegador", command=self.create_session_from_browser).pack(fill="x", pady=4)
        ttk.Button(btns, text="Usar sesión guardada", command=self.load_saved_session).pack(fill="x", pady=4)
        ttk.Button(btns, text="Cerrar sesión en la app", command=self.logout_local).pack(fill="x", pady=4)

        login_box.columnconfigure(1, weight=1)

        export_box = ttk.LabelFrame(self, text="2. Objetivo y carpeta de evidencia")
        export_box.pack(fill="x", padx=16, pady=8)

        ttk.Label(export_box, text="Perfil objetivo:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(export_box, textvariable=self.target_user).grid(row=0, column=1, sticky="ew", **pad)

        ttk.Label(export_box, text="Carpeta salida:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(export_box, textvariable=self.output_dir).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(export_box, text="Elegir...", command=self.choose_output).grid(row=1, column=2, padx=12, pady=8)

        export_box.columnconfigure(1, weight=1)

        action_box = ttk.LabelFrame(self, text="3. Adquisición")
        action_box.pack(fill="x", padx=16, pady=8)

        buttons = ttk.Frame(action_box)
        buttons.pack(fill="x", padx=10, pady=10)

        self.btn_followers = ttk.Button(buttons, text="Exportar seguidores", command=lambda: self.start_export("followers"))
        self.btn_followers.pack(side="left", padx=5)
        self.btn_following = ttk.Button(buttons, text="Exportar seguidos", command=lambda: self.start_export("following"))
        self.btn_following.pack(side="left", padx=5)
        self.btn_both = ttk.Button(buttons, text="Exportar ambos + análisis", command=lambda: self.start_export("both"))
        self.btn_both.pack(side="left", padx=5)
        self.btn_cancel = ttk.Button(buttons, text="Cancelar", command=self.cancel_export, state="disabled")
        self.btn_cancel.pack(side="right", padx=5)

        self.progress = ttk.Progressbar(action_box, mode="indeterminate")
        self.progress.pack(fill="x", padx=14, pady=(0, 5))
        ttk.Label(action_box, textvariable=self.progress_text).pack(anchor="w", padx=14, pady=(0, 10))

        log_box = ttk.LabelFrame(self, text="Registro")
        log_box.pack(fill="both", expand=True, padx=16, pady=8)

        self.log = tk.Text(log_box, height=12, wrap="word", state="disabled", font=("Consolas", 9))
        self.log.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        scroll = ttk.Scrollbar(log_box, command=self.log.yview)
        scroll.pack(side="right", fill="y", padx=(0, 8), pady=8)
        self.log.configure(yscrollcommand=scroll.set)

        footer = ttk.Frame(self)
        footer.pack(fill="x", padx=16, pady=(0, 12))
        ttk.Label(footer, textvariable=self.status_text).pack(side="left")
        ttk.Label(
            footer,
            text="La contraseña no se guarda. La sesión local sí contiene cookies sensibles.",
            foreground="#666666",
        ).pack(side="right")

    def _poll_ui_queue(self):
        try:
            while True:
                item = self.ui_queue.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._append_log(item[1])
                elif kind == "status":
                    self.status_text.set(item[1])
                elif kind == "progress":
                    self.progress_text.set(item[1])
                elif kind == "done":
                    self._finish_busy()
                    messagebox.showinfo("Terminado", item[1])
                elif kind == "error":
                    self._finish_busy()
                    messagebox.showerror("Error", item[1])
                elif kind == "checkpoint":
                    self._finish_busy()
                    self._show_checkpoint(item[1])
        except queue.Empty:
            pass
        self.after(100, self._poll_ui_queue)

    def _show_checkpoint(self, error_text):
        url = checkpoint_url_from_error(error_text)
        opened = False
        copied = False

        if url:
            try:
                opened = bool(webbrowser.open(url))
            except Exception:
                opened = False
            try:
                self.clipboard_clear()
                self.clipboard_append(url)
                copied = True
            except tk.TclError:
                copied = False

        self._append_log("Instagram solicitó checkpoint de seguridad.")
        if opened:
            self._append_log("Se abrió el enlace oficial de verificación en el navegador.")
        if copied:
            self._append_log("El enlace de verificación quedó copiado al portapapeles.")

        details = []
        if opened:
            details.append("Abrí el enlace oficial de Instagram en tu navegador.")
        if copied:
            details.append("También copié el enlace al portapapeles.")
        if not url:
            details.append("Abre Instagram manualmente en navegador o teléfono con esa cuenta.")

        message = (
            "Instagram pidió una verificación de seguridad antes de permitir el login.\n\n"
            + "\n".join(details)
            + "\n\nCompleta el checkpoint en Instagram. Cuando puedas navegar normalmente "
            "con la cuenta, vuelve a esta app e inicia sesión otra vez."
        )
        messagebox.showwarning("Checkpoint de Instagram", message)

    def _append_log(self, text):
        self.log.configure(state="normal")
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.insert("end", f"[{stamp}] {text}\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _qlog(self, text):
        self.ui_queue.put(("log", text))

    def _qstatus(self, text):
        self.ui_queue.put(("status", text))

    def _qprogress(self, text):
        self.ui_queue.put(("progress", text))

    def _open_instagram_login_page(self):
        url = "https://www.instagram.com/accounts/login/"
        opened = False
        try:
            opened = bool(webbrowser.open_new(url))
        except Exception:
            opened = False
        if not opened:
            try:
                os.startfile(url)
                opened = True
            except OSError:
                opened = False
        try:
            self.clipboard_clear()
            self.clipboard_append(url)
        except tk.TclError:
            pass
        return opened, url

    def choose_output(self):
        path = filedialog.askdirectory(initialdir=self.output_dir.get())
        if path:
            self.output_dir.set(path)

    def session_path(self, username):
        return self.session_dir / f"session-{safe_name(username.lower())}"

    def _new_loader(self):
        return Instaloader(
            download_pictures=False,
            download_videos=False,
            download_video_thumbnails=False,
            download_geotags=False,
            download_comments=False,
            save_metadata=False,
            compress_json=False,
            max_connection_attempts=1,
        )

    def login_with_password(self):
        if self.busy:
            return
        user = self.login_user.get().strip().lstrip("@")
        password = self.login_password.get()
        if not user or not password:
            messagebox.showwarning("Faltan datos", "Ingresa usuario y contraseña.")
            return
        if "@" in user:
            messagebox.showwarning(
                "Usa el nombre de usuario",
                "Ingresa el nombre de usuario de Instagram sin @, no el correo.",
            )
            return

        save_session = bool(self.save_session.get())
        self._set_busy(login_only=True)
        threading.Thread(
            target=self._login_worker,
            args=(user, password, save_session),
            daemon=True
        ).start()

    def create_session_from_browser(self):
        if self.busy:
            return
        user = self.login_user.get().strip().lstrip("@")
        if not user:
            messagebox.showwarning("Falta usuario", "Escribe tu nombre de usuario de Instagram sin @.")
            return
        if "@" in user:
            messagebox.showwarning(
                "Usa el nombre de usuario",
                "Ingresa el nombre de usuario de Instagram sin @, no el correo.",
            )
            return
        if importlib.util.find_spec("browser_cookie3") is None:
            messagebox.showerror(
                "Falta dependencia",
                "Falta browser_cookie3. Ejecuta INSTALAR.bat y vuelve a abrir la app.",
            )
            return

        browser = simpledialog.askstring(
            "Navegador",
            "Navegador para usar con Instagram:\n"
            "chrome, edge, firefox, brave, chromium, opera, vivaldi",
            parent=self,
            initialvalue="chrome",
        )
        if not browser:
            return
        browser = browser.strip().lower()
        allowed = {"arc", "brave", "chrome", "chromium", "edge", "firefox", "librewolf", "opera", "opera_gx", "safari", "vivaldi"}
        if browser not in allowed:
            messagebox.showwarning("Navegador no soportado", f"Navegador no soportado: {browser}")
            return

        running = running_browser_processes(browser)
        if running:
            messagebox.showwarning(
                "Cierra el navegador",
                f"Detecté que {browser} sigue abierto.\n\n"
                "Si todavía no iniciaste sesión en Instagram, complétalo ahí primero. "
                "Luego cierra todas las ventanas del navegador y vuelve a pulsar "
                "'Crear sesión desde navegador'.\n\n"
                "Mientras el navegador esté abierto, Windows puede bloquear el archivo de cookies.",
            )
            return

        ready = messagebox.askyesno(
            "Importar sesión",
            f"¿Ya iniciaste sesión en Instagram desde {browser}, completaste cualquier checkpoint "
            "y cerraste completamente ese navegador?\n\n"
            "Sí: importar sesión ahora.\n"
            "No: abrir Instagram para iniciar sesión.",
        )
        if not ready:
            opened, url = self._open_instagram_login_page()
            if opened:
                messagebox.showinfo(
                    "Instagram abierto",
                    "Abrí Instagram en el navegador.\n\n"
                    "Inicia sesión, completa el checkpoint si aparece, cierra todas las ventanas del navegador "
                    "y luego vuelve a pulsar 'Crear sesión desde navegador'.",
                )
            else:
                messagebox.showwarning(
                    "No pude abrir Instagram",
                    f"No pude abrir el navegador automáticamente. Copié este enlace al portapapeles:\n\n{url}",
                )
            return

        ok = messagebox.askyesno(
            "Crear sesión desde navegador",
            f"Voy a leer la cookie local de Instagram desde {browser}.\n\n"
            "La app leerá la cookie local de Instagram para crear un archivo de sesión de Instaloader. "
            "No compartas ese archivo: equivale a una credencial.\n\n"
            "¿Continuar?",
        )
        if not ok:
            return

        self._set_busy(login_only=True)
        threading.Thread(
            target=self._browser_session_worker,
            args=(user, browser),
            daemon=True,
        ).start()

    def _browser_session_worker(self, user, browser):
        try:
            if import_browser_session is None:
                raise LoginException("Esta versión de Instaloader no expone importación de sesiones desde navegador.")

            self._qlog(f"Creando sesión desde navegador {browser} para @{user}...")
            loader = self._new_loader()
            captured = io.StringIO()

            with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
                import_browser_session(browser, loader, None)

            output = captured.getvalue().strip()
            actual_user = getattr(loader.context, "username", None) or user
            if user.lower() != actual_user.lower():
                self._qlog(f"El navegador tiene sesión de @{actual_user}; se usará ese usuario.")
                user = actual_user

            session_path = self.session_path(user)
            loader.save_session_to_file(str(session_path))
            loader.load_session_from_file(user, str(session_path))
            self.loader = loader
            self.logged_user = user
            self.after(0, lambda: (self.login_user.set(user), self.login_password.set("")))

            if output:
                self._qlog(output[-2000:])
            self._qstatus(f"Sesión activa: @{user}")
            self._qlog(f"Sesión creada y cargada para @{user}.")
            self.ui_queue.put(("done", f"Sesión creada desde {browser} y cargada como @{user}."))
        except Exception as e:
            if is_instagram_checkpoint_error(e):
                self.ui_queue.put(("checkpoint", str(e)))
            elif is_browser_admin_cookie_error(e):
                self.ui_queue.put(("error", browser_cookie_lock_message(browser, e)))
            elif is_instagram_wait_error(e):
                self.ui_queue.put(("error", instagram_wait_message("creación de sesión desde navegador", e)))
            else:
                self.ui_queue.put(("error", f"No fue posible crear la sesión desde navegador:\n{e}"))

    def _ask_2fa_threadsafe(self):
        result = {"code": None}
        event = threading.Event()

        def prompt():
            result["code"] = simpledialog.askstring(
                "Autenticación de dos factores",
                "Ingresa el código 2FA de Instagram:",
                parent=self,
            )
            event.set()

        self.after(0, prompt)
        event.wait()
        return result["code"]

    def _login_worker(self, user, password, save_session):
        try:
            loader = self._new_loader()
            self._qlog(f"Iniciando sesión como @{user}...")
            try:
                loader.login(user, password)
            except TwoFactorAuthRequiredException:
                self._qlog("Instagram solicitó autenticación de dos factores.")
                code = self._ask_2fa_threadsafe()
                if not code:
                    raise LoginException("Autenticación 2FA cancelada.")
                loader.two_factor_login(code.strip())

            self.loader = loader
            self.logged_user = user
            self.after(0, lambda: self.login_password.set(""))

            if save_session:
                path = self.session_path(user)
                loader.save_session_to_file(str(path))
                self._qlog(f"Sesión guardada localmente para @{user}.")

            self._qstatus(f"Sesión activa: @{user}")
            self._qlog("Sesión iniciada correctamente.")
            self.ui_queue.put(("done", f"Sesión iniciada como @{user}."))
        except BadCredentialsException:
            self.ui_queue.put(("error", "Usuario o contraseña incorrectos."))
        except (LoginException, ConnectionException, TooManyRequestsException, QueryReturnedBadRequestException) as e:
            if is_instagram_checkpoint_error(e):
                self.ui_queue.put(("checkpoint", str(e)))
            elif is_instagram_wait_error(e):
                self.ui_queue.put(("error", instagram_wait_message("inicio de sesión", e)))
            else:
                self.ui_queue.put(("error", f"No fue posible iniciar sesión:\n{e}"))
        except Exception as e:
            if is_instagram_checkpoint_error(e):
                self.ui_queue.put(("checkpoint", str(e)))
            else:
                self.ui_queue.put(("error", f"No fue posible iniciar sesión:\n{e}"))

    def load_saved_session(self):
        if self.busy:
            return
        user = self.login_user.get().strip().lstrip("@")
        if not user:
            messagebox.showwarning("Falta usuario", "Escribe el usuario cuya sesión guardaste.")
            return
        if "@" in user:
            messagebox.showwarning(
                "Usa el nombre de usuario",
                "Ingresa el nombre de usuario de Instagram sin @, no el correo.",
            )
            return
        path = self.session_path(user)
        if not path.exists():
            messagebox.showwarning("No encontrada", f"No existe una sesión guardada para @{user}.")
            return

        self._set_busy(login_only=True)
        threading.Thread(target=self._session_worker, args=(user, path), daemon=True).start()

    def _session_worker(self, user, path):
        try:
            loader = self._new_loader()
            loader.load_session_from_file(user, str(path))
            self.loader = loader
            self.logged_user = user
            self._qstatus(f"Sesión activa: @{user}")
            self._qlog(f"Sesión local cargada para @{user}.")
            self.ui_queue.put(("done", f"Sesión cargada como @{user}."))
        except Exception as e:
            if is_instagram_checkpoint_error(e):
                self.ui_queue.put(("checkpoint", str(e)))
            elif is_instagram_wait_error(e):
                self.ui_queue.put(("error", instagram_wait_message("validación de sesión guardada", e)))
            else:
                self.ui_queue.put(("error", f"No fue posible cargar la sesión:\n{e}"))

    def logout_local(self):
        self.loader = None
        self.logged_user = None
        self.login_password.set("")
        self.status_text.set("Sin sesión iniciada.")
        self._append_log("Sesión cerrada dentro de la aplicación. El archivo local no fue eliminado.")

    def _set_busy(self, login_only=False):
        self.busy = True
        self.progress.start(10)
        self.progress_text.set("Procesando...")
        self.btn_followers.configure(state="disabled")
        self.btn_following.configure(state="disabled")
        self.btn_both.configure(state="disabled")
        self.btn_cancel.configure(state="disabled" if login_only else "normal")

    def _finish_busy(self):
        self.busy = False
        self.progress.stop()
        self.progress_text.set("")
        self.btn_followers.configure(state="normal")
        self.btn_following.configure(state="normal")
        self.btn_both.configure(state="normal")
        self.btn_cancel.configure(state="disabled")

    def cancel_export(self):
        self.cancel_event.set()
        self._qlog("Cancelación solicitada. Se detendrá al terminar la solicitud actual.")

    def start_export(self, mode):
        if self.busy:
            return
        if not self.loader or not self.logged_user:
            messagebox.showwarning("Sin sesión", "Primero inicia sesión en Instagram.")
            return

        target = self.target_user.get().strip().lstrip("@")
        if not target:
            messagebox.showwarning("Falta objetivo", "Ingresa el perfil objetivo.")
            return

        out = Path(self.output_dir.get()).expanduser()
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Carpeta inválida", str(e))
            return

        self.cancel_event.clear()
        self._set_busy(login_only=False)
        threading.Thread(target=self._export_worker, args=(target, out, mode), daemon=True).start()

    def _profile_row(self, p, acquired_at, target):
        return {
            "acquisition_utc": acquired_at,
            "target_username": target,
            "user_id": p.userid,
            "username": p.username,
            "full_name": p.full_name,
            "is_verified": p.is_verified,
            "is_private": p.is_private,
            "profile_url": f"https://www.instagram.com/{p.username}/",
        }

    @staticmethod
    def _target_row(profile, acquired_at):
        return {
            "acquisition_utc": acquired_at,
            "target_username": profile.username,
            "user_id": profile.userid,
            "username": profile.username,
            "full_name": profile.full_name,
            "is_verified": profile.is_verified,
            "is_private": profile.is_private,
            "profile_url": f"https://www.instagram.com/{profile.username}/",
        }

    def _collect(self, iterator, label, acquired_at, target):
        rows = []
        for i, p in enumerate(iterator, start=1):
            if self.cancel_event.is_set():
                raise InterruptedError("Exportación cancelada por el usuario.")
            rows.append(self._profile_row(p, acquired_at, target))
            if i == 1 or i % 25 == 0:
                self._qprogress(f"{label}: {i:,} cuentas obtenidas...")
        self._qprogress(f"{label}: {len(rows):,} cuentas obtenidas.")
        return rows

    @staticmethod
    def _write_csv(path, rows, fields=PROFILE_FIELDS):
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

    @staticmethod
    def _by_id(rows):
        return {str(r["user_id"]): r for r in rows}

    @staticmethod
    def _write_xlsx(path, sheets):
        if Workbook is None:
            return False

        workbook = Workbook()
        default = workbook.active
        workbook.remove(default)

        header_fill = PatternFill("solid", fgColor="1F4E78")
        header_font = Font(color="FFFFFF", bold=True)
        wrap = Alignment(wrap_text=True, vertical="top")

        for sheet_name, payload in sheets:
            fields, rows = payload
            worksheet = workbook.create_sheet(title=sheet_name[:31])
            worksheet.append(fields)
            for row in rows:
                worksheet.append([row.get(field, "") for field in fields])

            for cell in worksheet[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = wrap

            for row in worksheet.iter_rows(min_row=2):
                for cell in row:
                    cell.alignment = wrap

            worksheet.freeze_panes = "A2"
            worksheet.auto_filter.ref = worksheet.dimensions

            if rows:
                table_name = "".join(c for c in sheet_name if c.isalnum())[:20] or "Table"
                table = Table(displayName=f"{table_name}Table", ref=worksheet.dimensions)
                table.tableStyleInfo = TableStyleInfo(
                    name="TableStyleMedium2",
                    showFirstColumn=False,
                    showLastColumn=False,
                    showRowStripes=True,
                    showColumnStripes=False,
                )
                worksheet.add_table(table)

            for col_idx, field in enumerate(fields, start=1):
                max_len = len(str(field))
                for values in worksheet.iter_cols(
                    min_col=col_idx,
                    max_col=col_idx,
                    min_row=2,
                    max_row=min(worksheet.max_row, 250),
                    values_only=True,
                ):
                    for value in values:
                        max_len = max(max_len, len(str(value or "")))
                worksheet.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 2, 12), 52)

        workbook.save(path)
        return True

    def _export_worker(self, target, root_out, mode):
        acquired_at = utc_now_iso()
        folder = root_out / f"{safe_name(target)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        folder.mkdir(parents=True, exist_ok=True)
        created_files = []

        try:
            self._qlog(f"Consultando perfil objetivo @{target}...")
            profile = Profile.from_username(self.loader.context, target)

            self._qlog(
                f"Perfil encontrado. Instagram informa {profile.followers:,} seguidores "
                f"y {profile.followees:,} seguidos."
            )

            followers = None
            following = None

            if mode in ("followers", "both"):
                self._qlog("Adquiriendo seguidores...")
                followers = self._collect(profile.get_followers(), "Seguidores", acquired_at, target)
                p = folder / "followers.csv"
                self._write_csv(p, followers)
                created_files.append(p)
                self._qlog(f"followers.csv: {len(followers):,} registros.")

            if mode in ("following", "both"):
                self._qlog("Adquiriendo seguidos...")
                following = self._collect(profile.get_followees(), "Seguidos", acquired_at, target)
                p = folder / "following.csv"
                self._write_csv(p, following)
                created_files.append(p)
                self._qlog(f"following.csv: {len(following):,} registros.")

            analysis_counts = {}

            if mode == "both" and followers is not None and following is not None:
                f_by_id = self._by_id(followers)
                g_by_id = self._by_id(following)

                ids_f = set(f_by_id)
                ids_g = set(g_by_id)

                mutual = [f_by_id[i] for i in sorted(ids_f & ids_g, key=lambda x: f_by_id[x]["username"].lower())]
                not_follow_back = [g_by_id[i] for i in sorted(ids_g - ids_f, key=lambda x: g_by_id[x]["username"].lower())]
                followers_only = [f_by_id[i] for i in sorted(ids_f - ids_g, key=lambda x: f_by_id[x]["username"].lower())]

                for name, rows in (
                    ("mutuos.csv", mutual),
                    ("no_lo_siguen.csv", not_follow_back),
                    ("solo_seguidores.csv", followers_only),
                ):
                    p = folder / name
                    self._write_csv(p, rows)
                    created_files.append(p)

                analysis_counts = {
                    "mutual": len(mutual),
                    "target_follows_but_not_followed_back": len(not_follow_back),
                    "followers_not_followed_by_target": len(followers_only),
                }
                self._qlog(
                    f"Análisis: {len(mutual):,} mutuos; "
                    f"{len(not_follow_back):,} no siguen de vuelta; "
                    f"{len(followers_only):,} solo seguidores."
                )

            summary_rows = [
                {"Metric": "Tool", "Value": APP_NAME},
                {"Metric": "Tool version", "Value": APP_VERSION},
                {"Metric": "Instaloader version", "Value": getattr(instaloader, "__version__", "desconocida")},
                {"Metric": "Acquisition UTC", "Value": acquired_at},
                {"Metric": "Authenticated as", "Value": self.logged_user},
                {"Metric": "Target username", "Value": profile.username},
                {"Metric": "Target user ID", "Value": profile.userid},
                {"Metric": "Instagram reported followers", "Value": profile.followers},
                {"Metric": "Instagram reported following", "Value": profile.followees},
                {"Metric": "Exported followers", "Value": len(followers) if followers is not None else ""},
                {"Metric": "Exported following", "Value": len(following) if following is not None else ""},
                {"Metric": "Mutual", "Value": analysis_counts.get("mutual", "")},
                {
                    "Metric": "Target follows but not followed back",
                    "Value": analysis_counts.get("target_follows_but_not_followed_back", ""),
                },
                {
                    "Metric": "Followers not followed by target",
                    "Value": analysis_counts.get("followers_not_followed_by_target", ""),
                },
            ]

            workbook_sheets = [
                ("Summary", (["Metric", "Value"], summary_rows)),
                ("Followers", (PROFILE_FIELDS, followers or [])),
                ("Following", (PROFILE_FIELDS, following or [])),
            ]
            if mode == "both" and followers is not None and following is not None:
                workbook_sheets.extend(
                    [
                        ("Mutuos", (PROFILE_FIELDS, mutual)),
                        ("No lo siguen", (PROFILE_FIELDS, not_follow_back)),
                        ("Solo seguidores", (PROFILE_FIELDS, followers_only)),
                    ]
                )

            xlsx_created = False
            xlsx_path = folder / "ig_forensic_export.xlsx"
            if self._write_xlsx(xlsx_path, workbook_sheets):
                created_files.append(xlsx_path)
                xlsx_created = True
                self._qlog("ig_forensic_export.xlsx generado.")
            else:
                self._qlog("No se genero XLSX porque falta openpyxl. Ejecuta INSTALAR.bat.")

            metadata = {
                "tool": APP_NAME,
                "tool_version": APP_VERSION,
                "instaloader_version": getattr(instaloader, "__version__", "desconocida"),
                "acquisition_utc": acquired_at,
                "authenticated_as": self.logged_user,
                "target_username": profile.username,
                "target_user_id": profile.userid,
                "target_is_private": profile.is_private,
                "target_is_verified": profile.is_verified,
                "instagram_reported_followers": profile.followers,
                "instagram_reported_followees": profile.followees,
                "mode": mode,
                "exported_followers": len(followers) if followers is not None else None,
                "exported_following": len(following) if following is not None else None,
                "xlsx_created": xlsx_created,
                "analysis": analysis_counts,
                "note": (
                    "La exhaustividad depende de los datos que Instagram entregue a la sesión "
                    "durante la adquisición. Un hash acredita integridad del archivo resultante, "
                    "no que Instagram haya entregado la totalidad de la lista."
                ),
            }
            metadata_path = folder / "metadata.json"
            metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            created_files.append(metadata_path)

            hashes_path = folder / "hashes_sha256.txt"
            hash_lines = []
            for p in created_files:
                hash_lines.append(f"{sha256_file(p)}  {p.name}")
            hashes_path.write_text("\n".join(hash_lines) + "\n", encoding="utf-8")
            created_files.append(hashes_path)

            self._qlog(f"Evidencia guardada en: {folder}")
            self._qlog("Hashes SHA-256 generados.")
            self.ui_queue.put((
                "done",
                f"Exportación terminada.\n\nCarpeta:\n{folder}\n\n"
                f"Archivos creados: {len(created_files)}"
            ))

        except InterruptedError as e:
            self.ui_queue.put(("error", str(e)))
        except PrivateProfileNotFollowedException:
            self.ui_queue.put((
                "error",
                "El perfil es privado y la cuenta autenticada no tiene acceso a su lista."
            ))
        except ProfileNotExistsException:
            self.ui_queue.put(("error", f"No se encontró el perfil @{target}."))
        except (LoginException, ConnectionException, TooManyRequestsException, QueryReturnedBadRequestException) as e:
            if is_instagram_checkpoint_error(e):
                self.ui_queue.put(("checkpoint", str(e)))
            elif is_instagram_wait_error(e):
                self.ui_queue.put(("error", instagram_wait_message("consulta o exportación", e)))
            else:
                self.ui_queue.put((
                    "error",
                    f"Instagram/Instaloader rechazó o interrumpió la consulta:\n{e}\n\n"
                    "Puede tratarse de sesión expirada, checkpoint o rate limiting."
                ))
        except Exception as e:
            if is_instagram_checkpoint_error(e):
                self.ui_queue.put(("checkpoint", str(e)))
            elif is_instagram_wait_error(e):
                self.ui_queue.put(("error", instagram_wait_message("consulta o exportación", e)))
            else:
                self.ui_queue.put(("error", f"Error durante la exportación:\n{type(e).__name__}: {e}"))


if __name__ == "__main__":
    app = IGExporterApp()
    app.mainloop()
