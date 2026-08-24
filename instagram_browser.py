# -*- coding: utf-8 -*-
"""
Playwright browser access for IG Forensic Exporter.

This module keeps all Playwright objects on one dedicated worker thread. The app
does not automate login challenges, 2FA, CAPTCHA or checkpoint flows; the user
handles those manually in the visible Chromium window.
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


SESSION_ACTIVE = "Sesión activa"
SESSION_NOT_AUTHENTICATED = "Sesión no autenticada"
SESSION_EXPIRED = "Sesión expirada"

PAGE_TIMEOUT_MS = 45_000
PAGE_DELAY_SECONDS = 2.0
MAX_STAGNANT_PAGES = 2


class InstagramBrowserError(Exception):
    """Base error for browser-backed Instagram operations."""


class InstagramAuthError(InstagramBrowserError):
    """The persistent browser session is missing, expired or blocked."""


class InstagramRateLimitError(InstagramBrowserError):
    """Instagram reported rate limiting or temporary throttling."""


class InstagramPrivateProfileError(InstagramBrowserError):
    """The authenticated account cannot access a private profile/list."""


class InstagramProfileNotFoundError(InstagramBrowserError):
    """The target profile does not exist or is not visible."""


@dataclass(frozen=True)
class SessionInfo:
    status: str
    message: str
    username: str | None = None


@dataclass(frozen=True)
class ConnectionResult:
    rows: list[dict[str, Any]]
    diagnostics: dict[str, Any]


def _profile_url(username: str) -> str:
    return f"https://www.instagram.com/{username}/"


def clean_username(value: str) -> str:
    username = str(value or "").strip().lstrip("@")
    if "instagram.com" in username.lower():
        parsed = urlparse(username if "://" in username else f"https://{username}")
        username = parsed.path.strip("/").split("/", 1)[0]
    return username.strip().lstrip("@").rstrip("/")


def _json_loads(text: str, action: str) -> dict[str, Any]:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        preview = text[:500].strip()
        raise InstagramBrowserError(
            f"Instagram no devolvió JSON válido durante {action}. "
            f"Respuesta inicial: {preview!r}"
        ) from exc


def _user_id(user: dict[str, Any]) -> str:
    return str(
        user.get("pk")
        or user.get("pk_id")
        or user.get("id")
        or user.get("userid")
        or ""
    )


def _user_row(user: dict[str, Any], acquired_at: str, target: str) -> dict[str, Any]:
    username = str(user.get("username") or "").strip()
    return {
        "acquisition_utc": acquired_at,
        "target_username": target,
        "user_id": _user_id(user),
        "username": username,
        "full_name": user.get("full_name") or "",
        "is_verified": bool(user.get("is_verified", False)),
        "is_private": bool(user.get("is_private", False)),
        "profile_url": _profile_url(username) if username else "",
    }


class InstagramBrowserClient:
    def __init__(self, profile_dir: Path):
        self.profile_dir = Path(profile_dir)
        self._commands: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._thread_lock = threading.Lock()

    def open_login(self) -> SessionInfo:
        return self._submit("open_login")

    def check_session(self) -> SessionInfo:
        return self._submit("check_session")

    def get_profile(self, username: str) -> dict[str, Any]:
        return self._submit("get_profile", username)

    def get_followers(
        self,
        profile_or_username: dict[str, Any] | str,
        acquired_at: str,
        progress_callback: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ConnectionResult:
        return self._submit("get_connections", profile_or_username, "followers", acquired_at, progress_callback, cancel_event)

    def get_following(
        self,
        profile_or_username: dict[str, Any] | str,
        acquired_at: str,
        progress_callback: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ConnectionResult:
        return self._submit("get_connections", profile_or_username, "following", acquired_at, progress_callback, cancel_event)

    def close(self) -> None:
        with self._thread_lock:
            thread = self._thread
        if not thread or not thread.is_alive():
            return
        result_queue: queue.Queue = queue.Queue(maxsize=1)
        self._commands.put(("close", (), result_queue))
        try:
            ok, payload = result_queue.get(timeout=20)
            if not ok:
                raise payload
        except queue.Empty:
            return
        finally:
            thread.join(timeout=10)

    def _submit(self, command: str, *args: Any) -> Any:
        self._ensure_thread()
        result_queue: queue.Queue = queue.Queue(maxsize=1)
        self._commands.put((command, args, result_queue))
        ok, payload = result_queue.get()
        if ok:
            return payload
        raise payload

    def _ensure_thread(self) -> None:
        with self._thread_lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="InstagramBrowserThread", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        state = _BrowserThreadState(self.profile_dir)
        while True:
            command, args, result_queue = self._commands.get()
            try:
                result = state.handle(command, *args)
                result_queue.put((True, result))
                if command == "close":
                    break
            except Exception as exc:
                result_queue.put((False, exc))
                if command == "close":
                    break


class _BrowserThreadState:
    def __init__(self, profile_dir: Path):
        self.profile_dir = Path(profile_dir)
        self.playwright = None
        self.context = None
        self.page = None
        self.current_username: str | None = None

    def handle(self, command: str, *args: Any) -> Any:
        if command == "open_login":
            return self.open_login()
        if command == "check_session":
            return self.check_session()
        if command == "get_profile":
            return self.get_profile(args[0])
        if command == "get_connections":
            return self.get_connections(*args)
        if command == "close":
            self.close()
            return None
        raise InstagramBrowserError(f"Comando de navegador no soportado: {command}")

    def ensure_context(self) -> None:
        if self.context is not None:
            return
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.playwright = sync_playwright().start()
        try:
            self.context = self.playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=False,
                viewport={"width": 1280, "height": 900},
                locale="es-ES",
            )
        except Exception:
            self.playwright.stop()
            self.playwright = None
            raise
        self.context.set_default_timeout(PAGE_TIMEOUT_MS)
        self.context.set_default_navigation_timeout(PAGE_TIMEOUT_MS)
        self.page = self._first_page()

    def _first_page(self):
        if self.context.pages:
            return self.context.pages[0]
        return self.context.new_page()

    def _page(self):
        self.ensure_context()
        if self.page is None or self.page.is_closed():
            self.page = self._first_page()
        return self.page

    def open_login(self) -> SessionInfo:
        page = self._page()
        try:
            page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded")
        except PlaywrightTimeoutError:
            pass
        return SessionInfo(
            status=SESSION_NOT_AUTHENTICATED,
            message=(
                "Chromium está abierto. Completa el login, 2FA, CAPTCHA o checkpoint "
                "manualmente y luego verifica la sesión en la app."
            ),
        )

    def check_session(self) -> SessionInfo:
        page = self._page()
        try:
            page.goto("https://www.instagram.com/", wait_until="domcontentloaded")
        except PlaywrightTimeoutError:
            pass
        return self._detect_session()

    def _detect_session(self) -> SessionInfo:
        page = self._page()
        url = page.url.lower()
        if self._looks_like_security_flow(url):
            return SessionInfo(
                status=SESSION_EXPIRED,
                message="Instagram requiere completar un checkpoint o verificación en el navegador.",
            )

        login_fields_visible = self._login_fields_visible(page)
        if login_fields_visible or "/accounts/login" in url:
            return SessionInfo(
                status=SESSION_NOT_AUTHENTICATED,
                message="No hay una sesión autenticada en el perfil persistente de Chromium.",
            )

        current_user = self._current_user_from_api()
        if current_user:
            self.current_username = current_user
            return SessionInfo(status=SESSION_ACTIVE, message=f"Sesión activa: @{current_user}", username=current_user)

        if self._has_session_cookie():
            return SessionInfo(
                status=SESSION_ACTIVE,
                message=(
                    "Sesión activa. Se detectó cookie de sesión en Chromium; "
                    "Instagram no entregó el nombre de usuario en la validación."
                ),
            )

        return SessionInfo(
            status=SESSION_EXPIRED,
            message="La sesión no pudo validarse. Revisa el navegador por avisos de Instagram.",
        )

    @staticmethod
    def _looks_like_security_flow(url: str) -> bool:
        markers = (
            "/challenge/",
            "/checkpoint/",
            "/accounts/two_factor",
            "/auth_platform/",
            "/accounts/suspended",
            "/accounts/disabled",
        )
        return any(marker in url for marker in markers)

    @staticmethod
    def _login_fields_visible(page) -> bool:
        try:
            locator = page.locator("input[name='username'], input[name='password']")
            count = min(locator.count(), 4)
            return any(locator.nth(i).is_visible(timeout=500) for i in range(count))
        except PlaywrightError:
            return False

    def _current_user_from_api(self) -> str | None:
        urls = ["/api/v1/accounts/current_user/?edit=true", "/api/v1/accounts/current_user/"]
        cookie_user_id = self._session_cookie_user_id()
        if cookie_user_id:
            urls.append(f"/api/v1/users/{quote(cookie_user_id)}/info/")

        for url in urls:
            try:
                result = self._fetch_json(url, "validación de sesión", allow_auth_errors=True)
            except InstagramRateLimitError:
                raise
            except InstagramBrowserError:
                continue
            user = result.get("user") or {}
            username = str(user.get("username") or "").strip()
            if username:
                return username
        return None

    def _has_session_cookie(self) -> bool:
        if self.context is None:
            return False
        try:
            cookies = self.context.cookies("https://www.instagram.com/")
        except PlaywrightError:
            return False
        return any(cookie.get("name") == "sessionid" and cookie.get("value") for cookie in cookies)

    def _session_cookie_user_id(self) -> str | None:
        if self.context is None:
            return None
        try:
            cookies = self.context.cookies("https://www.instagram.com/")
        except PlaywrightError:
            return None
        by_name = {cookie.get("name"): cookie.get("value") for cookie in cookies}
        if not by_name.get("sessionid"):
            return None
        user_id = str(by_name.get("ds_user_id") or "").strip()
        return user_id or None

    def get_profile(self, username: str) -> dict[str, Any]:
        self._require_active_session()
        return self._profile_by_username(username)

    def _profile_by_username(self, username: str) -> dict[str, Any]:
        target_username = clean_username(username)
        if not target_username:
            raise InstagramBrowserError("El perfil objetivo está vacío.")

        try:
            payload = self._fetch_json(
                f"/api/v1/users/web_profile_info/?username={quote(target_username)}",
                f"consulta del perfil @{target_username}",
            )
            user = ((payload.get("data") or {}).get("user") or {})
            if not user:
                raise InstagramProfileNotFoundError(f"No se encontró el perfil @{target_username}.")

            user_id = str(user.get("id") or user.get("pk") or "")
            if not user_id:
                raise InstagramBrowserError(f"Instagram no entregó user_id para @{target_username}.")

            profile = {
                "user_id": user_id,
                "username": user.get("username") or target_username,
                "full_name": user.get("full_name") or "",
                "is_verified": bool(user.get("is_verified", False)),
                "is_private": bool(user.get("is_private", False)),
                "followers_count": ((user.get("edge_followed_by") or {}).get("count")),
                "following_count": ((user.get("edge_follow") or {}).get("count")),
                "followed_by_viewer": user.get("followed_by_viewer"),
                "profile_url": _profile_url(user.get("username") or target_username),
                "profile_source": "web_profile_info",
            }
            return self._validate_profile_identity(profile, target_username)
        except (InstagramAuthError, InstagramRateLimitError, InstagramProfileNotFoundError):
            raise
        except InstagramBrowserError as exc:
            try:
                return self._profile_from_search(target_username, exc)
            except InstagramBrowserError:
                return self._profile_from_page(target_username, exc)

    def _profile_from_search(self, username: str, original_error: Exception) -> dict[str, Any]:
        urls = [
            f"/web/search/topsearch/?context=blended&query={quote(username)}&include_reel=false",
            f"/api/v1/web/search/topsearch/?query={quote(username)}",
        ]
        last_error: Exception | None = None
        for url in urls:
            try:
                payload = self._fetch_json(url, f"búsqueda exacta del perfil @{username}")
            except InstagramBrowserError as exc:
                last_error = exc
                continue

            for entry in payload.get("users") or []:
                user = entry.get("user") if isinstance(entry, dict) else None
                if not isinstance(user, dict):
                    continue
                found_username = str(user.get("username") or "").strip()
                if found_username.lower() != username.lower():
                    continue
                user_id = str(user.get("pk") or user.get("pk_id") or user.get("id") or "")
                if not user_id:
                    continue
                profile = {
                    "user_id": user_id,
                    "username": found_username,
                    "full_name": user.get("full_name") or "",
                    "is_verified": bool(user.get("is_verified", False)),
                    "is_private": bool(user.get("is_private", False)),
                    "followers_count": None,
                    "following_count": None,
                    "followed_by_viewer": user.get("friendship_status", {}).get("following")
                    if isinstance(user.get("friendship_status"), dict)
                    else None,
                    "profile_url": _profile_url(found_username),
                    "profile_source": "search_exact_fallback",
                }
                return self._validate_profile_identity(profile, username)

        detail = last_error or original_error
        raise InstagramBrowserError(
            f"No fue posible resolver de forma exacta el user_id de @{username} mediante búsqueda.\n\n"
            f"Detalle endpoint original:\n{original_error}\n\nDetalle búsqueda:\n{detail}"
        )

    def _profile_from_page(self, username: str, original_error: Exception) -> dict[str, Any]:
        page = self._page()
        profile_url = _profile_url(username)
        try:
            page.goto(profile_url, wait_until="domcontentloaded")
            page.wait_for_load_state("networkidle", timeout=10_000)
        except PlaywrightTimeoutError:
            pass
        except PlaywrightError as exc:
            raise InstagramBrowserError(
                f"No fue posible abrir la página del perfil @{username} como fallback: {exc}"
            ) from exc

        url = page.url.lower()
        if self._looks_like_security_flow(url):
            raise InstagramAuthError(
                "Instagram requiere completar un checkpoint o verificación en el navegador."
            )
        if self._login_fields_visible(page) or "/accounts/login" in url:
            raise InstagramAuthError(
                "Instagram redirigió al login al abrir el perfil objetivo. Verifica la sesión."
            )

        content = page.content()
        profile = self._extract_profile_from_html(content, username)
        if profile:
            return self._validate_profile_identity(profile, username)

        raise InstagramBrowserError(
            "Instagram rechazó el endpoint de perfil y la página web no expuso un user_id "
            f"extraíble para @{username}.\n\nDetalle endpoint:\n{original_error}"
        )

    def _extract_profile_from_html(self, content: str, username: str) -> dict[str, Any] | None:
        target = username.lower()
        text_variants = [content, content.encode("utf-8", errors="ignore").decode("unicode_escape", errors="ignore")]

        for text in text_variants:
            profile = self._extract_profile_near_username(text, target)
            if profile:
                return profile
        return None

    def _extract_profile_near_username(self, text: str, target: str) -> dict[str, Any] | None:
        username_patterns = (
            rf'"username"\s*:\s*"{re.escape(target)}"',
            rf'\\"username\\"\s*:\s*\\"{re.escape(target)}\\"',
        )
        for pattern in username_patterns:
            for match in re.finditer(pattern, text, flags=re.IGNORECASE):
                segment = text[max(0, match.start() - 2500): min(len(text), match.end() + 3500)]
                user_id = self._extract_json_string(segment, "id") or self._extract_json_string(segment, "pk")
                if not user_id:
                    user_id = self._extract_json_string(segment, "profile_id")
                if not user_id or not re.fullmatch(r"\d{5,}", user_id):
                    continue

                parsed_username = self._extract_json_string(segment, "username") or target
                return {
                    "user_id": user_id,
                    "username": parsed_username,
                    "full_name": self._extract_json_string(segment, "full_name") or "",
                    "is_verified": self._extract_json_bool(segment, "is_verified"),
                    "is_private": self._extract_json_bool(segment, "is_private"),
                    "followers_count": None,
                    "following_count": None,
                    "followed_by_viewer": self._extract_json_bool(segment, "followed_by_viewer"),
                    "profile_url": _profile_url(parsed_username),
                    "profile_source": "profile_page_fallback",
                }
        return None

    @staticmethod
    def _extract_json_string(text: str, key: str) -> str | None:
        patterns = (
            rf'"{re.escape(key)}"\s*:\s*"([^"]*)"',
            rf'\\"{re.escape(key)}\\"\s*:\s*\\"([^\\"]*)\\"',
        )
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1).replace("\\/", "/")
        return None

    @staticmethod
    def _extract_json_bool(text: str, key: str) -> bool | None:
        patterns = (
            rf'"{re.escape(key)}"\s*:\s*(true|false)',
            rf'\\"{re.escape(key)}\\"\s*:\s*(true|false)',
        )
        for pattern in patterns:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                return match.group(1).lower() == "true"
        return None

    def _validate_profile_identity(self, profile: dict[str, Any], expected_username: str) -> dict[str, Any]:
        expected = clean_username(expected_username).lower()
        found = clean_username(profile.get("username", "")).lower()
        if found and found != expected:
            raise InstagramBrowserError(
                f"Instagram devolvió @{found}, pero el objetivo solicitado es @{expected}."
            )

        profile["username"] = found or expected
        profile["profile_url"] = _profile_url(profile["username"])

        user_id = str(profile.get("user_id") or "").strip()
        session_user_id = self._session_cookie_user_id()
        current_username = (self.current_username or "").strip().lower()
        if user_id and session_user_id and user_id == session_user_id and expected != current_username:
            raise InstagramBrowserError(
                "La resolución del perfil devolvió el user_id de la cuenta autenticada, no el del objetivo. "
                "Se detuvo la exportación para evitar mezclar evidencia de otra cuenta."
            )
        return profile

    def get_connections(
        self,
        profile_or_username: dict[str, Any] | str,
        kind: str,
        acquired_at: str,
        progress_callback: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
    ) -> ConnectionResult:
        self._require_active_session()
        if isinstance(profile_or_username, dict):
            profile = self._validate_profile_identity(profile_or_username, profile_or_username.get("username", ""))
        else:
            profile = self._profile_by_username(profile_or_username)
        target = str(profile["username"])
        user_id = str(profile["user_id"])
        rank_token = str(uuid.uuid4())
        if kind == "followers":
            endpoint = (
                f"/api/v1/friendships/{quote(user_id)}/followers/"
                f"?count=100&search_surface=follow_list_page&rank_token={quote(rank_token)}"
            )
            label = "Seguidores"
        elif kind == "following":
            endpoint = (
                f"/api/v1/friendships/{quote(user_id)}/following/"
                f"?count=100&search_surface=follow_list_page&rank_token={quote(rank_token)}"
            )
            label = "Seguidos"
        else:
            raise InstagramBrowserError(f"Tipo de lista no soportado: {kind}")

        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        next_max_id: str | None = None
        previous_page_tokens: set[str] = set()
        stagnant_pages = 0
        page_number = 0
        stop_reason = "lista finalizada"
        reported_count = profile.get("followers_count") if kind == "followers" else profile.get("following_count")
        diagnostics: dict[str, Any] = {
            "kind": kind,
            "target_username": target,
            "target_user_id": user_id,
            "reported_count": reported_count,
            "page_size_requested": 100,
            "rank_token_used": True,
            "stop_reason": None,
            "pages": [],
        }

        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Exportación cancelada por el usuario.")

            page_url = endpoint
            if next_max_id:
                page_url += f"&max_id={quote(str(next_max_id))}"
            if page_url in previous_page_tokens:
                stop_reason = "Instagram repitió el cursor de paginación"
                break
            previous_page_tokens.add(page_url)
            page_number += 1

            payload = self._fetch_json(page_url, f"adquisición de {label.lower()} de @{target}")
            users = payload.get("users")
            if users is None:
                self._raise_payload_error(payload, f"adquisición de {label.lower()} de @{target}", profile)
            if not isinstance(users, list):
                raise InstagramBrowserError(
                    f"Instagram cambió el formato de respuesta para {label.lower()}; no se encontró una lista de usuarios."
                )

            new_count = 0
            for user in users:
                if not isinstance(user, dict):
                    continue
                key = _user_id(user) or str(user.get("username") or "").strip().lower()
                if not key or key in seen:
                    continue
                seen.add(key)
                rows.append(_user_row(user, acquired_at, target))
                new_count += 1

            cursor = self._next_cursor(payload)
            page_diag = {
                "page": page_number,
                "request_had_cursor": bool(next_max_id),
                "users_returned": len(users),
                "new_records": new_count,
                "total_unique_records": len(rows),
                "next_cursor_present": bool(cursor),
                "response_keys": sorted(str(key) for key in payload.keys()),
            }
            diagnostics["pages"].append(page_diag)

            if progress_callback:
                progress_callback(
                    f"{label}: {len(rows):,} cuentas obtenidas "
                    f"(página {page_number}, nuevas {new_count})."
                )

            more_available = self._more_available(payload, cursor)
            if not more_available or not cursor:
                stop_reason = "Instagram no entregó más cursor de paginación"
                break

            if new_count == 0:
                stagnant_pages += 1
                if stagnant_pages >= MAX_STAGNANT_PAGES:
                    stop_reason = "Instagram entregó páginas sin registros nuevos"
                    break
            else:
                stagnant_pages = 0

            next_max_id = cursor
            time.sleep(PAGE_DELAY_SECONDS)

        if progress_callback:
            progress_callback(f"{label}: {len(rows):,} cuentas obtenidas. Cierre: {stop_reason}.")
        diagnostics["stop_reason"] = stop_reason
        diagnostics["pages_requested"] = page_number
        diagnostics["exported_count"] = len(rows)
        diagnostics["complete_against_reported_count"] = (
            len(rows) >= reported_count if isinstance(reported_count, int) else None
        )
        return ConnectionResult(rows=rows, diagnostics=diagnostics)

    @staticmethod
    def _next_cursor(payload: dict[str, Any]) -> str | None:
        for key in ("next_max_id", "nextMaxId", "next_cursor", "nextCursor"):
            value = payload.get(key)
            if value not in (None, "", False):
                return str(value)

        page_info = payload.get("page_info")
        if isinstance(page_info, dict):
            for key in ("end_cursor", "next_max_id", "nextCursor"):
                value = page_info.get(key)
                if value not in (None, "", False):
                    return str(value)
        return None

    @staticmethod
    def _more_available(payload: dict[str, Any], cursor: str | None) -> bool:
        if not cursor:
            return False
        page_info = payload.get("page_info")
        if isinstance(page_info, dict) and page_info.get("has_next_page") is False:
            return False
        return True

    def _require_active_session(self) -> None:
        info = self.check_session()
        if info.status == SESSION_ACTIVE:
            return
        raise InstagramAuthError(info.message)

    def _fetch_json(self, url: str, action: str, allow_auth_errors: bool = False) -> dict[str, Any]:
        page = self._page()
        if "instagram.com" not in page.url.lower():
            try:
                page.goto("https://www.instagram.com/", wait_until="domcontentloaded")
            except PlaywrightTimeoutError:
                pass

        try:
            result = page.evaluate(
                """
                async ({ url }) => {
                    const csrfMatch = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
                    const headers = {
                        'accept': 'application/json',
                        'x-ig-app-id': '936619743392459',
                        'x-requested-with': 'XMLHttpRequest'
                    };
                    if (csrfMatch) {
                        headers['x-csrftoken'] = decodeURIComponent(csrfMatch[1]);
                    }
                    const response = await fetch(url, {
                        credentials: 'include',
                        headers
                    });
                    const text = await response.text();
                    return {
                        ok: response.ok,
                        status: response.status,
                        statusText: response.statusText,
                        url: response.url,
                        text
                    };
                }
                """,
                {"url": url},
            )
        except PlaywrightError as exc:
            raise InstagramBrowserError(f"Playwright falló durante {action}: {exc}") from exc

        status_code = int(result.get("status") or 0)
        text = result.get("text") or ""
        if status_code in (401, 403):
            if allow_auth_errors:
                raise InstagramAuthError(
                    "Instagram no validó la sesión mediante API, aunque el navegador podría seguir abierto."
                )
            payload = _json_loads(text, action) if text.strip().startswith("{") else {}
            message = str(payload.get("message") or result.get("statusText") or "").lower()
            if "login" in message or status_code == 401:
                raise InstagramAuthError(
                    "Instagram no aceptó la sesión persistente. Abre Chromium desde la app y vuelve a iniciar sesión."
                )
            raise InstagramPrivateProfileError(
                "Instagram no permite acceder a esa lista con la cuenta autenticada."
            )
        if status_code == 404:
            raise InstagramProfileNotFoundError("Instagram informó que el perfil no existe o no es visible.")
        if status_code == 429:
            raise InstagramRateLimitError(
                "Instagram devolvió 429 Too Many Requests. Detén la adquisición y espera antes de reintentar."
            )
        if status_code >= 500:
            raise InstagramBrowserError(f"Instagram devolvió HTTP {status_code} durante {action}.")
        if status_code < 200 or status_code >= 300:
            raise InstagramBrowserError(
                f"Instagram devolvió HTTP {status_code} durante {action}: {text[:500]}"
            )

        payload = _json_loads(text, action)
        self._raise_payload_error(payload, action)
        return payload

    def _raise_payload_error(
        self,
        payload: dict[str, Any],
        action: str,
        profile: dict[str, Any] | None = None,
    ) -> None:
        status = str(payload.get("status") or "").lower()
        message = str(payload.get("message") or payload.get("error_type") or "").lower()
        if status and status != "ok":
            if "rate" in message or "wait" in message or "feedback_required" in message:
                raise InstagramRateLimitError(
                    f"Instagram limitó temporalmente la acción ({action}): {payload.get('message') or payload}"
                )
            if "login" in message:
                raise InstagramAuthError(
                    "Instagram pidió iniciar sesión nuevamente en el navegador persistente."
                )
            if (
                profile
                and profile.get("is_private")
                and ("private" in message or "not authorized" in message or "challenge" not in message)
            ):
                raise InstagramPrivateProfileError(
                    "El perfil es privado y la cuenta autenticada no tiene acceso a su lista."
                )
            if "private" in message or "not authorized" in message:
                raise InstagramPrivateProfileError(
                    "Instagram no permite acceder a esa lista con la cuenta autenticada."
                )
            raise InstagramBrowserError(f"Instagram rechazó {action}: {payload.get('message') or payload}")

    def close(self) -> None:
        if self.context is not None:
            try:
                self.context.close()
            finally:
                self.context = None
                self.page = None
        if self.playwright is not None:
            try:
                self.playwright.stop()
            finally:
                self.playwright = None
