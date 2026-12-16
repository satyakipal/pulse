from flask import render_template

from ..modules import BY_SLUG
from ..rbac import SUPER_ADMIN, role_required
from . import bp


@bp.route("/")
@role_required(SUPER_ADMIN)
def index():
    mod = BY_SLUG["portal-management"]
    return render_template("admin/index.html", module=mod, page_title=mod.label)
