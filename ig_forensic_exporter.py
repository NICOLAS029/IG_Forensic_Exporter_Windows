# -*- coding: utf-8 -*-
"""
IG Forensic Exporter
Interfaz gráfica para exportar seguidores/seguidos de Instagram usando una
sesión persistente de Chromium controlada por Playwright.

Uso responsable:
- Utiliza únicamente cuentas y datos a los que tengas acceso legítimo.
- Instagram puede aplicar rate limits/checkpoints.
- El perfil persistente del navegador contiene cookies sensibles. Protégelo como
  una credencial.
"""

import csv
import hashlib
import json
import os
import queue
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo
except ModuleNotFoundError:
    Workbook = None

try:
    from instagram_browser import (
        SESSION_ACTIVE,
        SESSION_EXPIRED,
        SESSION_NOT_AUTHENTICATED,
        InstagramAuthError,
        InstagramBrowserClient,
        InstagramBrowserError,
        InstagramPrivateProfileError,
        InstagramProfileNotFoundError,
        InstagramRateLimitError,
        clean_username,
    )
except ModuleNotFoundError:
    raise SystemExit(
        "Falta Playwright.\n"
        "Ejecuta: python -m pip install -r requirements.txt"
    )

APP_NAME = "IG Forensic Exporter"
APP_VERSION = "1.1.4"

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


def instagram_rate_limit_message(error) -> str:
    return (
        "Instagram limitó temporalmente la adquisición.\n\n"
        f"Detalle:\n{error}\n\n"
        "Detén los intentos por ahora. Abre Instagram manualmente en el Chromium de la app "
        "o en el teléfono de la cuenta y revisa si hay avisos de seguridad. Si hubo varios "
        "intentos seguidos, espera antes de volver a probar."
    )


def instagram_session_message(error) -> str:
    return (
        "La sesión de Instagram no está activa o requiere verificación.\n\n"
        f"Detalle:\n{error}\n\n"
        "Pulsa 'Abrir Instagram / Iniciar sesión', completa manualmente cualquier login, "
        "2FA, CAPTCHA o checkpoint, y luego pulsa 'Verificar sesión'."
    )


class IGExporterApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry("820x650")
        self.minsize(760, 590)

        self.logged_user = None
        self.busy = False
        self.cancel_event = threading.Event()
        self.ui_queue = queue.Queue()

        appdata = os.getenv("APPDATA")
        self.app_dir = (Path(appdata) if appdata else Path.home()) / "IGForensicExporter"
        self.app_dir.mkdir(parents=True, exist_ok=True)
        self.browser_profile_dir = self.app_dir / "browser_profile"
        self.browser_client = InstagramBrowserClient(self.browser_profile_dir)

        self.output_dir = tk.StringVar(value=str(Path.home() / "Documents" / "IG_Forensic_Exports"))
        self.target_user = tk.StringVar()
        self.status_text = tk.StringVar(value=f"{SESSION_NOT_AUTHENTICATED}.")
        self.progress_text = tk.StringVar(value="")

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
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

        ttk.Label(
            login_box,
            text=(
                "La autenticación se realiza manualmente en Chromium. La app no guarda "
                "usuario ni contraseña."
            ),
            wraplength=520,
        ).grid(row=0, column=0, columnspan=2, sticky="w", **pad)

        ttk.Label(login_box, text="Estado:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Label(login_box, textvariable=self.status_text, foreground="#333333").grid(
            row=1,
            column=1,
            sticky="w",
            **pad,
        )

        btns = ttk.Frame(login_box)
        btns.grid(row=0, column=2, rowspan=2, sticky="ns", padx=12, pady=8)
        self.btn_open_login = ttk.Button(
            btns,
            text="Abrir Instagram / Iniciar sesión",
            command=self.open_instagram_login,
        )
        self.btn_open_login.pack(fill="x", pady=4)
        self.btn_check_session = ttk.Button(btns, text="Verificar sesión", command=self.check_browser_session)
        self.btn_check_session.pack(fill="x", pady=4)
        self.btn_logout = ttk.Button(
            btns,
            text="Cambiar cuenta / Cerrar sesión local",
            command=self.logout_local,
        )
        self.btn_logout.pack(fill="x", pady=4)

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
        ttk.Label(
            footer,
            text="El perfil Chromium local contiene cookies sensibles.",
            foreground="#666666",
        ).pack(side="left")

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
                elif kind == "warning":
                    self._finish_busy()
                    messagebox.showwarning("Atención", item[1])
                elif kind == "error":
                    self._finish_busy()
                    messagebox.showerror("Error", item[1])
        except queue.Empty:
            pass
        self.after(100, self._poll_ui_queue)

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

    def choose_output(self):
        path = filedialog.askdirectory(initialdir=self.output_dir.get())
        if path:
            self.output_dir.set(path)

    def open_instagram_login(self):
        if self.busy:
            return
        self._set_busy(login_only=True)
        threading.Thread(target=self._open_login_worker, daemon=True).start()

    def _open_login_worker(self):
        try:
            self._qlog("Abriendo Chromium persistente con Instagram...")
            info = self.browser_client.open_login()
            self.logged_user = info.username
            self._qstatus(info.message)
            self._qlog("Chromium quedó abierto para login manual.")
            self.ui_queue.put((
                "done",
                "Chromium está abierto.\n\n"
                "Inicia sesión manualmente, completa cualquier 2FA, CAPTCHA o checkpoint "
                "dentro de Instagram y luego pulsa 'Verificar sesión'.",
            ))
        except InstagramRateLimitError as e:
            self.ui_queue.put(("error", instagram_rate_limit_message(e)))
        except Exception as e:
            self.ui_queue.put(("error", f"No fue posible abrir Chromium con Instagram:\n{e}"))

    def check_browser_session(self):
        if self.busy:
            return
        self._set_busy(login_only=True)
        threading.Thread(target=self._check_session_worker, daemon=True).start()

    def _check_session_worker(self):
        try:
            self._qlog("Verificando sesión persistente de Instagram...")
            info = self.browser_client.check_session()
            self.logged_user = info.username if info.status == SESSION_ACTIVE else None
            self._qstatus(info.message)
            self._qlog(info.message)
            if info.status == SESSION_ACTIVE:
                self.ui_queue.put(("done", info.message))
            else:
                self.ui_queue.put(("warning", info.message))
        except InstagramRateLimitError as e:
            self.ui_queue.put(("error", instagram_rate_limit_message(e)))
        except InstagramAuthError as e:
            self.logged_user = None
            self._qstatus(f"{SESSION_EXPIRED}.")
            self.ui_queue.put(("error", instagram_session_message(e)))
        except Exception as e:
            self.logged_user = None
            self._qstatus(f"{SESSION_EXPIRED}.")
            self.ui_queue.put(("error", f"No fue posible verificar la sesión:\n{e}"))

    def logout_local(self):
        if self.busy:
            return
        ok = messagebox.askyesno(
            "Cerrar sesión local",
            "Esto cerrará Chromium y borrará el perfil persistente local de la app.\n\n"
            "No cierra tu cuenta en otros navegadores ni dispositivos.\n\n"
            "¿Continuar?",
        )
        if not ok:
            return

        self._set_busy(login_only=True)
        threading.Thread(target=self._logout_worker, daemon=True).start()

    def _logout_worker(self):
        try:
            self.browser_client.close()
            self._delete_browser_profile()
            self.logged_user = None
            self._qstatus(f"{SESSION_NOT_AUTHENTICATED}.")
            self._qlog("Perfil persistente local eliminado.")
            self.ui_queue.put(("done", "Sesión local eliminada. Para usar otra cuenta, abre Instagram nuevamente."))
        except Exception as e:
            self.ui_queue.put(("error", f"No fue posible borrar la sesión local:\n{e}"))

    def _delete_browser_profile(self):
        base = self.app_dir.resolve()
        target = self.browser_profile_dir.resolve()
        if base not in target.parents and target != base:
            raise RuntimeError(f"Ruta de perfil fuera del directorio esperado: {target}")
        if target.exists():
            shutil.rmtree(target)

    def _set_busy(self, login_only=False):
        self.busy = True
        self.progress.start(10)
        self.progress_text.set("Procesando...")
        self.btn_open_login.configure(state="disabled")
        self.btn_check_session.configure(state="disabled")
        self.btn_logout.configure(state="disabled")
        self.btn_followers.configure(state="disabled")
        self.btn_following.configure(state="disabled")
        self.btn_both.configure(state="disabled")
        self.btn_cancel.configure(state="disabled" if login_only else "normal")

    def _finish_busy(self):
        self.busy = False
        self.progress.stop()
        self.progress_text.set("")
        self.btn_open_login.configure(state="normal")
        self.btn_check_session.configure(state="normal")
        self.btn_logout.configure(state="normal")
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

        target = clean_username(self.target_user.get())
        if not target:
            messagebox.showwarning("Falta objetivo", "Ingresa el perfil objetivo.")
            return
        self.target_user.set(target)

        out = Path(self.output_dir.get()).expanduser()
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Carpeta inválida", str(e))
            return

        self.cancel_event.clear()
        self._set_busy(login_only=False)
        threading.Thread(target=self._export_worker, args=(target, out, mode), daemon=True).start()

    @staticmethod
    def _profile_row(p, acquired_at, target):
        return {
            "acquisition_utc": acquired_at,
            "target_username": target,
            "user_id": p.get("user_id", ""),
            "username": p.get("username", ""),
            "full_name": p.get("full_name", ""),
            "is_verified": p.get("is_verified", ""),
            "is_private": p.get("is_private", ""),
            "profile_url": p.get("profile_url", ""),
        }

    @staticmethod
    def _target_row(profile, acquired_at):
        return {
            "acquisition_utc": acquired_at,
            "target_username": profile.get("username", ""),
            "user_id": profile.get("user_id", ""),
            "username": profile.get("username", ""),
            "full_name": profile.get("full_name", ""),
            "is_verified": profile.get("is_verified", ""),
            "is_private": profile.get("is_private", ""),
            "profile_url": profile.get("profile_url", ""),
        }

    @staticmethod
    def _write_csv(path, rows, fields=PROFILE_FIELDS):
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

    @staticmethod
    def _by_id(rows):
        result = {}
        for row in rows:
            key = str(row.get("user_id") or "").strip()
            if not key:
                key = str(row.get("username") or "").strip().lower()
            if key:
                result[key] = row
        return result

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
            self._qlog("Validando sesión antes de exportar...")
            session = self.browser_client.check_session()
            if session.status != SESSION_ACTIVE:
                self.logged_user = None
                self._qstatus(session.message)
                raise InstagramAuthError(session.message)
            self.logged_user = session.username
            self._qstatus(session.message)

            self._qlog(f"Consultando perfil objetivo @{target}...")
            profile = self.browser_client.get_profile(target)

            followers_count = profile.get("followers_count")
            following_count = profile.get("following_count")
            followers_label = f"{followers_count:,}" if isinstance(followers_count, int) else "desconocidos"
            following_label = f"{following_count:,}" if isinstance(following_count, int) else "desconocidos"
            self._qlog(
                f"Perfil encontrado. Instagram informa {followers_label} seguidores "
                f"y {following_label} seguidos."
            )
            self._qlog(
                f"Objetivo resuelto: @{profile.get('username', target)} "
                f"(user_id={profile.get('user_id', 'desconocido')}, fuente={profile.get('profile_source', 'desconocida')})."
            )

            followers = None
            following = None
            export_warnings = []
            acquisition_diagnostics = {}

            if mode in ("followers", "both"):
                self._qlog("Adquiriendo seguidores...")
                followers_result = self.browser_client.get_followers(
                    profile,
                    acquired_at,
                    self._qprogress,
                    self.cancel_event,
                )
                followers = followers_result.rows
                acquisition_diagnostics["followers"] = followers_result.diagnostics
                p = folder / "followers.csv"
                self._write_csv(p, followers)
                created_files.append(p)
                diag_path = folder / "followers_diagnostics.json"
                diag_path.write_text(
                    json.dumps(followers_result.diagnostics, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                created_files.append(diag_path)
                self._qlog(f"followers.csv: {len(followers):,} registros.")
                self._qlog(
                    "Diagnóstico seguidores: "
                    f"{followers_result.diagnostics.get('pages_requested')} páginas; "
                    f"cierre: {followers_result.diagnostics.get('stop_reason')}."
                )
                if isinstance(followers_count, int) and len(followers) < followers_count:
                    warning = (
                        f"Seguidores incompletos: Instagram reporta {followers_count:,}, "
                        f"pero se exportaron {len(followers):,}."
                    )
                    export_warnings.append(warning)
                    self._qlog(f"ADVERTENCIA: {warning}")

            if mode in ("following", "both"):
                self._qlog("Adquiriendo seguidos...")
                following_result = self.browser_client.get_following(
                    profile,
                    acquired_at,
                    self._qprogress,
                    self.cancel_event,
                )
                following = following_result.rows
                acquisition_diagnostics["following"] = following_result.diagnostics
                p = folder / "following.csv"
                self._write_csv(p, following)
                created_files.append(p)
                diag_path = folder / "following_diagnostics.json"
                diag_path.write_text(
                    json.dumps(following_result.diagnostics, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                created_files.append(diag_path)
                self._qlog(f"following.csv: {len(following):,} registros.")
                self._qlog(
                    "Diagnóstico seguidos: "
                    f"{following_result.diagnostics.get('pages_requested')} páginas; "
                    f"cierre: {following_result.diagnostics.get('stop_reason')}."
                )
                if isinstance(following_count, int) and len(following) < following_count:
                    warning = (
                        f"Seguidos incompletos: Instagram reporta {following_count:,}, "
                        f"pero se exportaron {len(following):,}."
                    )
                    export_warnings.append(warning)
                    self._qlog(f"ADVERTENCIA: {warning}")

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
                {"Metric": "Acquisition engine", "Value": "Playwright Chromium persistent profile"},
                {"Metric": "Acquisition UTC", "Value": acquired_at},
                {"Metric": "Authenticated as", "Value": self.logged_user},
                {"Metric": "Target username", "Value": profile.get("username", "")},
                {"Metric": "Target user ID", "Value": profile.get("user_id", "")},
                {"Metric": "Profile source", "Value": profile.get("profile_source", "")},
                {"Metric": "Instagram reported followers", "Value": followers_count},
                {"Metric": "Instagram reported following", "Value": following_count},
                {"Metric": "Exported followers", "Value": len(followers) if followers is not None else ""},
                {"Metric": "Exported following", "Value": len(following) if following is not None else ""},
                {"Metric": "Warnings", "Value": " | ".join(export_warnings)},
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
                "acquisition_engine": "playwright_chromium_persistent_profile",
                "browser_profile_dir": str(self.browser_profile_dir),
                "acquisition_utc": acquired_at,
                "authenticated_as": self.logged_user,
                "target_username": profile.get("username", ""),
                "target_user_id": profile.get("user_id", ""),
                "target_is_private": profile.get("is_private"),
                "target_is_verified": profile.get("is_verified"),
                "target_profile_source": profile.get("profile_source"),
                "instagram_reported_followers": followers_count,
                "instagram_reported_followees": following_count,
                "mode": mode,
                "exported_followers": len(followers) if followers is not None else None,
                "exported_following": len(following) if following is not None else None,
                "warnings": export_warnings,
                "acquisition_diagnostics": acquisition_diagnostics,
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
            final_warning = ""
            if export_warnings:
                final_warning = "\n\nADVERTENCIA:\n" + "\n".join(export_warnings)
            self.ui_queue.put((
                "done",
                f"Exportación terminada.\n\nCarpeta:\n{folder}\n\n"
                f"Archivos creados: {len(created_files)}"
                f"{final_warning}"
            ))

        except InterruptedError as e:
            self.ui_queue.put(("error", str(e)))
        except InstagramPrivateProfileError:
            self.ui_queue.put((
                "error",
                "El perfil es privado y la cuenta autenticada no tiene acceso a su lista."
            ))
        except InstagramProfileNotFoundError:
            self.ui_queue.put(("error", f"No se encontró el perfil @{target}."))
        except InstagramRateLimitError as e:
            self.ui_queue.put(("error", instagram_rate_limit_message(e)))
        except InstagramAuthError as e:
            self.logged_user = None
            self._qstatus(f"{SESSION_EXPIRED}.")
            self.ui_queue.put(("error", instagram_session_message(e)))
        except InstagramBrowserError as e:
            self.ui_queue.put(("error", f"Instagram rechazó o interrumpió la consulta:\n{e}"))
        except Exception as e:
            self.ui_queue.put(("error", f"Error durante la exportación:\n{type(e).__name__}: {e}"))

    def on_close(self):
        if self.busy:
            ok = messagebox.askyesno(
                "Salir",
                "Hay una operación en curso. Se solicitará cancelación y se cerrará el navegador.\n\n"
                "¿Salir de todos modos?",
            )
            if not ok:
                return
            self.cancel_event.set()
        try:
            self.browser_client.close()
        finally:
            self.destroy()


if __name__ == "__main__":
    app = IGExporterApp()
    app.mainloop()
