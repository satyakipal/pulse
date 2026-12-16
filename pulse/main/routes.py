from flask import abort, jsonify, redirect, render_template, url_for

from ..db import ping
from ..modules import BY_SLUG
from ..rbac import VIEWER, role_required
from . import bp


@bp.route("/")
@role_required(VIEWER)
def home():
    return redirect(url_for("main.module", slug="dashboard"))


@bp.route("/m/<slug>")
@role_required(VIEWER)
def module(slug):
    mod = BY_SLUG.get(slug)
    if mod is None or mod.endpoint != "main.module":
        abort(404)
    return render_template("main/placeholder.html", module=mod, page_title=mod.label)


@bp.route("/healthz")
def healthz():
    ok = ping()
    return jsonify(status="ok" if ok else "degraded", mongo=ok), (200 if ok else 503)
