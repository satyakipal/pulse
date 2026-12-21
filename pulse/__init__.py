"""Pulse: operations and activity tracking portal."""
import logging
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Optional

from flask import Flask, render_template
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFError, CSRFProtect

from .config import load_config
from .db import get_db, init_db
from .menus import VIEW_CREATE, MenuRepository
from .perms import allowed_dashboards, can_bulk_upload
from .rbac import ROLE_LABELS, can_edit, is_super_admin
from .users import UserRepository, seed_bootstrap_admin

__version__ = "0.1.0"

login_manager = LoginManager()
csrf = CSRFProtect()


def create_app(config_path: Optional[str] = None,
               overrides: Optional[Dict[str, Any]] = None) -> Flask:
    cfg = load_config(config_path, overrides=overrides)
    _configure_logging(cfg["logging"]["level"])

    app = Flask(__name__)
    app.config["PULSE"] = cfg
    import os

    app.config["PULSE_CONFIG_PATH"] = os.path.abspath(config_path or os.environ.get("PULSE_CONFIG") or "config.yaml")
    from . import timefmt

    timefmt.configure(cfg["app"].get("timezone") or "Asia/Dubai",
                      cfg["app"].get("timezone_label") or "GST")
    _apply_flask_settings(app, cfg)
    _prepare_storage(app, cfg)

    init_db(app)
    csrf.init_app(app)
    _init_login(app)
    _register_blueprints(app)
    _register_template_helpers(app)
    _register_error_handlers(app)

    from .cli import register as register_cli

    register_cli(app)

    with app.app_context():
        seed_bootstrap_admin(get_db(), cfg["bootstrap_admin"])
    return app


def _configure_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, str(level).upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s [%(name)s] %(message)s")


def _apply_flask_settings(app: Flask, cfg: Dict[str, Any]) -> None:
    app_cfg = cfg["app"]
    secret = app_cfg.get("secret_key")
    if not secret or secret == "change-me":
        app.logger.warning("app.secret_key is not set; using a random key. "
                           "Sessions will end whenever the server restarts.")
        secret = secrets.token_hex(32)
    app.config.update(
        SECRET_KEY=secret,
        DEBUG=bool(app_cfg.get("debug")),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=bool(app_cfg.get("session_cookie_secure")),
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=int(app_cfg["session_lifetime_minutes"])),
        MAX_CONTENT_LENGTH=int(cfg["storage"]["max_upload_mb"]) * 1024 * 1024,
        WTF_CSRF_TIME_LIMIT=None,
    )


def _prepare_storage(app: Flask, cfg: Dict[str, Any]) -> None:
    path = Path(cfg["storage"]["upload_path"]).expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    app.config["UPLOAD_PATH"] = str(path)
    app.logger.info("Attachment storage: %s", path)
    exports = cfg["storage"].get("export_path") or str(path.parent / "exports")
    app.config["EXPORT_PATH"] = str(Path(exports).expanduser().resolve())


def _init_login(app: Flask) -> None:
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "info"
    login_manager.session_protection = "strong"

    @login_manager.user_loader
    def load_user(session_id):
        user = UserRepository(get_db()).load_for_session(session_id)
        return user if user and user.is_active else None


def _admin_nav():
    from flask import request

    from .admin.nav import AREAS, locate

    where = locate(request.endpoint) if request else None
    return dict(where, areas=AREAS) if where else None


def _can_feature(key: str) -> bool:
    from .features import allowed

    try:
        return allowed(current_user, get_db(), key)
    except Exception:
        return False


def _env() -> dict:
    """Beta mode (Portal Management › System › Beta mode): badge by the logo and a coloured side bar."""
    from . import environment

    try:
        return environment.get(get_db())
    except Exception:
        return {"beta": False}


def _sys_fail() -> bool:
    """Red dot on Portal Management when the last system health check found a failure."""
    from .rbac import is_super_admin

    try:
        if not is_super_admin(current_user):
            return False
        from .sysinfo import last_failed

        return last_failed(get_db())
    except Exception:
        return False


def _can_db() -> bool:
    from .dbview import can_browse

    try:
        return can_browse(current_user, get_db())
    except Exception:
        return False


def _register_blueprints(app: Flask) -> None:
    from .account import bp as account_bp
    from .admin import bp as admin_bp
    from .auth import bp as auth_bp
    from .database import bp as database_bp
    from .main import bp as main_bp
    from .tools import bp as tools_bp

    for bp in (auth_bp, account_bp, main_bp, admin_bp, tools_bp, database_bp):
        app.register_blueprint(bp)

    @app.before_request
    def force_password_change():
        from flask import redirect, request, url_for

        allowed = {"account.change_password", "auth.logout", "static", "main.healthz"}
        if (current_user.is_authenticated and current_user.must_change_password
                and request.endpoint not in allowed):
            return redirect(url_for("account.change_password"))
        return None


def _export_years() -> list:
    """Years offered in the export window: this year back to the oldest record's year."""
    from . import timefmt

    this = timefmt.now_local().year
    first = get_db().records.find_one({}, {"created_at": 1}, sort=[("created_at", 1)])
    oldest = timefmt.to_local(first["created_at"]).year if first and first.get("created_at") else this
    return list(range(this, max(oldest, this - 30) - 1, -1))


def _register_template_helpers(app: Flask) -> None:
    versions: Dict[str, str] = {}

    @app.url_defaults
    def static_version(endpoint, values):
        """Static files carry ?v=<file time>, so browsers fetch new CSS and JS after an update."""
        if endpoint != "static" or "filename" not in values or "v" in values:
            return
        name = values["filename"]
        if name not in versions:
            import os

            try:
                versions[name] = str(int(os.path.getmtime(os.path.join(app.static_folder, name))))
            except OSError:
                versions[name] = __version__
        values["v"] = versions[name]

    @app.context_processor
    def inject():
        from flask import has_request_context

        if not has_request_context():
            # emails built by the worker and backup services: no signed-in user, no page chrome
            return {"app_name": app.config["PULSE"]["app"]["name"], "app_version": __version__}
        env = _env()
        nav_tree, nav_counts = [], {}
        if current_user.is_authenticated:
            from .perms import EDIT, NONE, menu_level

            for node in MenuRepository(get_db()).tree():
                level = menu_level(current_user, node["menu"]["_id"])
                if level == NONE:
                    continue
                kids = [c for c in node["children"] if level == EDIT or c.get("view") != VIEW_CREATE]
                nav_tree.append({"menu": node["menu"], "children": kids})
        notice_count, notice_groups, exports_ready = 0, [], 0
        if current_user.is_authenticated:
            from .audit import AuditRepository

            audit = AuditRepository(get_db())
            notice_count = audit.unread_count(current_user.doc["_id"])
            from .jobs import unseen_ready

            exports_ready = unseen_ready(get_db(), current_user.doc["_id"])
            notice_groups = audit.recent_groups(current_user.doc["_id"], limit=25)
        return {
            "notice_count": notice_count,
            "exports_ready": exports_ready,
            "export_years": _export_years,
            "notice_groups": notice_groups,
            "app_name": app.config["PULSE"]["app"]["name"],
            "ui_theme": _theme(app),
            "app_version": __version__,
            "nav_tree": nav_tree,
            "nav_counts": nav_counts,
            "can_edit": can_edit(current_user),
            "is_super_admin": is_super_admin(current_user),
            "role_labels": ROLE_LABELS,
            "my_dashboards": allowed_dashboards(current_user),
            "can_bulk": can_bulk_upload(current_user),
            "can_db": _can_db(),
            "can_bulk_update": _can_feature("bulk_update"),
            "can_reports": _can_feature("reports"),
            "can_report_builder": _can_feature("report_builder"),
            "can_ticket_reports": _can_feature("ticket_reports"),
            "admin_nav": _admin_nav(),
            "sys_fail": _sys_fail(),
            "env": env,
        }

    from .records import (chip_class, display_value, file_metas, file_suffix, form_value,
                          table_rows, user_choices)
    from .screens import COLUMN_TYPES, column_type
    from .screens import ScreenRepository

    def tabs_with_errors(screen, errors):
        keys = set(errors or {})
        return {f["tab_id"] for f in ScreenRepository.fields(screen) if f["key"] in keys}

    from . import timefmt
    from .records import user_directory

    def _dash_title(screen, rec):
        from .audit import record_title

        return record_title(screen, rec) or ""

    app.jinja_env.filters["gst"] = timefmt.fmt
    app.jinja_env.globals["tz_label"] = timefmt.label
    app.jinja_env.globals.update(
        screen_tabs=ScreenRepository.tabs,
        screen_fields=ScreenRepository.fields,
        field_value=form_value,
        cell_value=lambda col, v: v if isinstance(v, (str, list)) else form_value(col, v),
        table_rows=table_rows,
        user_choices=user_choices,
        file_metas=file_metas,
        column_types=COLUMN_TYPES,
        column_type=column_type,
        display_value=display_value,
        chip_class=chip_class,
        target_suffix=file_suffix,
        tabs_with_errors=tabs_with_errors,
        initials=lambda name: "".join(w[0] for w in (name or "?").split()[:2]).upper(),
        owner_name=lambda u: (user_directory().get(u) or {}).get("name", u or ""),
        dash_title=_dash_title,
    )


THEMES = ("aurora", "sunrise", "vivid")


def _theme(app: Flask) -> str:
    """app.theme from config; a Super Admin can preview another with ?theme=name."""
    from flask import request

    theme = app.config["PULSE"]["app"].get("theme") or "aurora"
    preview = request.args.get("theme")
    if preview in THEMES and is_super_admin(current_user):
        theme = preview
    return theme if theme in THEMES else "aurora"


def _register_error_handlers(app: Flask) -> None:
    def render_error(code, title, message):
        return render_template("errors/error.html", code=code, title=title,
                               message=message, page_title=title), code

    app.register_error_handler(403, lambda e: render_error(
        403, "Access denied", "Your role does not allow access to this page."))
    app.register_error_handler(404, lambda e: render_error(
        404, "Page not found", "The page you asked for does not exist."))
    app.register_error_handler(413, lambda e: render_error(
        413, "File too large", "The upload exceeds the configured size limit."))
    app.register_error_handler(CSRFError, lambda e: render_error(
        400, "Session expired", "The form expired. Go back, refresh and try again."))
