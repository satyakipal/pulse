from urllib.parse import urlsplit

from flask import current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user

from ..db import get_db
from ..users import UserRepository
from . import bp


def _safe_next(target: str) -> str:
    """Allow only same-site relative redirects."""
    if not target:
        return url_for("main.home")
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or not target.startswith("/") or target.startswith("//"):
        return url_for("main.home")
    return target


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.home"))
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        repo = UserRepository(get_db())
        user = repo.find_by_username(username)
        if user is None or not user.check_password(password):
            current_app.logger.info("Failed sign-in for %r from %s", username, request.remote_addr)
            flash("Incorrect username or password.", "error")
        elif not user.is_active:
            flash("This account is disabled. Contact a Super Admin.", "error")
        else:
            login_user(user, remember=False)
            repo.record_login(user)
            current_app.logger.info("User %r signed in", user.username)
            if user.must_change_password:
                return redirect(url_for("account.change_password"))
            return redirect(_safe_next(request.args.get("next", "")))
    return render_template("auth/login.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))
