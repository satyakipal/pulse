from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user

from ..db import get_db
from ..users import UserRepository, validate_password
from . import bp


@bp.route("/password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        error = None
        if not current_user.check_password(current):
            error = "Current password is incorrect."
        elif new != confirm:
            error = "New passwords do not match."
        elif new == current:
            error = "Choose a password different from the current one."
        else:
            error = validate_password(new)
        if error:
            flash(error, "error")
        else:
            UserRepository(get_db()).set_password(current_user, new)
            # The session stamp changed; sign in again under the new stamp.
            login_user(current_user)
            flash("Password updated.", "success")
            return redirect(url_for("main.home"))
    return render_template("account/password.html", page_title="Change password")
