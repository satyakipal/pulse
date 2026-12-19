from flask import Blueprint

bp = Blueprint("tools", __name__, url_prefix="/tools")

from . import report_routes, routes, update_routes  # noqa: E402,F401
