"""Read-only database browser under the user menu."""
from functools import wraps

from flask import abort, render_template, request
from flask_login import current_user, login_required

from .. import dbview
from ..db import get_db
from ..paging import page_args
from . import bp


def browser_required(view):
    @wraps(view)
    @login_required
    def wrapper(*a, **kw):
        if not dbview.can_browse(current_user, get_db()):
            abort(403)
        return view(*a, **kw)
    return wrapper


def _known(name: str) -> str:
    if name.startswith("system.") or name not in get_db().list_collection_names():
        abort(404)
    return name


@bp.route("/")
@browser_required
def index():
    return render_template("database/index.html", rows=dbview.collections(get_db()),
                           page_title="Database browser")


@bp.route("/<name>")
@browser_required
def collection(name):
    db = get_db()
    _known(name)
    text = request.args.get("q", "")
    page, per_page = page_args()
    docs, total, error = [], 0, None
    try:
        docs, total = dbview.find(db, name, dbview.parse_filter(text), page, per_page)
    except dbview.QueryError as exc:
        error = str(exc)
    except Exception as exc:  # timeouts or a filter MongoDB rejects
        error = "MongoDB could not run this filter: %s" % str(exc)[:200]
    return render_template("database/collection.html", name=name, docs=docs, total=total,
                           page=page, page_size=per_page, q=text, error=error,
                           preview=dbview.preview, id_text=dbview.id_text,
                           page_title="Database · %s" % name)


@bp.route("/<name>/<doc_id>")
@browser_required
def document(name, doc_id):
    _known(name)
    doc = dbview.one(get_db(), name, doc_id) or abort(404)
    return render_template("database/document.html", name=name, doc_id=doc_id,
                           body=dbview.to_json(doc), page_title="Database · %s" % name)
