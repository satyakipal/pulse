/* Pulse UI behaviour: tabbed forms, file pickers, Markdown preview, builder helpers. */
(function () {
  "use strict";

  // ---------- Tabbed record form ----------
  document.querySelectorAll("[data-tabbed-form]").forEach(function (form) {
    var tabs = Array.prototype.slice.call(form.querySelectorAll(".form-tabs [data-tab]"));
    var panels = Array.prototype.slice.call(form.querySelectorAll("[data-panel]"));
    var counter = form.querySelector("[data-tab-count]");
    var prev = form.querySelector(".form-foot [data-prev]");
    var next = form.querySelector(".form-foot [data-next]");
    var current = 0;

    function show(i) {
      current = Math.max(0, Math.min(i, panels.length - 1));
      panels.forEach(function (p, n) { p.hidden = n !== current; });
      tabs.forEach(function (t, n) {
        t.classList.toggle("active", n === current);
        t.setAttribute("aria-selected", n === current ? "true" : "false");
      });
      if (counter) counter.textContent = "Tab " + (current + 1) + " of " + panels.length;
      if (prev) prev.disabled = current === 0;
      if (next) next.disabled = current === panels.length - 1;
    }
    tabs.forEach(function (t, n) { t.addEventListener("click", function () { show(n); }); });
    if (prev) prev.addEventListener("click", function () { show(current - 1); });
    if (next) next.addEventListener("click", function () { show(current + 1); });

    var firstError = panels.findIndex(function (p) { return p.hasAttribute("data-has-error"); });
    var hashPanel = window.location.hash ? panels.findIndex(function (p) { return "#" + p.id === window.location.hash; }) : -1;
    show(firstError >= 0 ? firstError : (hashPanel >= 0 ? hashPanel : 0));

    // Before submit, jump to the first empty mandatory text field so it can be seen.
    form.addEventListener("submit", function (e) {
      var missing = form.querySelector("[data-required]:not(:disabled)");
      var empty = Array.prototype.find.call(form.querySelectorAll("[data-required]"), function (el) {
        return !el.value.trim();
      });
      if (missing && empty) {
        var panel = empty.closest("[data-panel]");
        if (panel) show(panels.indexOf(panel));
      }
    });
  });

  // ---------- File inputs ----------
  document.querySelectorAll("[data-file-input]").forEach(function (input) {
    input.addEventListener("change", function () {
      var label = input.closest(".file-pick").querySelector("[data-file-name]");
      if (label) label.textContent = !input.files.length ? "No file chosen"
        : input.files.length === 1 ? input.files[0].name : input.files.length + " files: " +
          Array.prototype.map.call(input.files, function (f) { return f.name; }).join(", ");
    });
  });

  // ---------- Markdown preview (escapes HTML, supports a small safe subset) ----------
  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function inline(s) {
    return s
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*]+)\*/g, "<em>$1</em>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  }
  function renderMarkdown(src) {
    var out = [], list = null;
    esc(src).split(/\r?\n/).forEach(function (line) {
      var m;
      if ((m = line.match(/^\s*[-*]\s+(.*)/))) {
        if (list !== "ul") { if (list) out.push("</" + list + ">"); out.push("<ul>"); list = "ul"; }
        out.push("<li>" + inline(m[1]) + "</li>"); return;
      }
      if ((m = line.match(/^\s*\d+\.\s+(.*)/))) {
        if (list !== "ol") { if (list) out.push("</" + list + ">"); out.push("<ol>"); list = "ol"; }
        out.push("<li>" + inline(m[1]) + "</li>"); return;
      }
      if (list) { out.push("</" + list + ">"); list = null; }
      if ((m = line.match(/^(#{1,3})\s+(.*)/))) { out.push("<h" + (m[1].length + 2) + ">" + inline(m[2]) + "</h" + (m[1].length + 2) + ">"); return; }
      if (line.trim()) out.push("<p>" + inline(line) + "</p>");
    });
    if (list) out.push("</" + list + ">");
    return out.join("") || '<p class="muted">Nothing to preview.</p>';
  }
  document.querySelectorAll("[data-md]").forEach(function (box) {
    var area = box.querySelector("textarea"), preview = box.querySelector(".md-preview");
    var write = box.querySelector("[data-md-write]"), prev = box.querySelector("[data-md-preview]");
    write.addEventListener("click", function () {
      area.hidden = false; preview.hidden = true; write.classList.add("active"); prev.classList.remove("active");
    });
    prev.addEventListener("click", function () {
      preview.innerHTML = renderMarkdown(area.value);
      area.hidden = true; preview.hidden = false; prev.classList.add("active"); write.classList.remove("active");
    });
  });
  document.querySelectorAll("[data-markdown-render]").forEach(function (el) {
    el.innerHTML = renderMarkdown(el.textContent);
  });

  // ---------- Clickable table rows ----------
  document.querySelectorAll("tr[data-href]").forEach(function (row) {
    row.addEventListener("click", function (e) {
      if (e.target.closest("a, button, input")) return;
      window.location = row.getAttribute("data-href");
    });
  });

  // ---------- Confirm before destructive actions ----------
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.getAttribute("data-confirm"))) e.preventDefault();
    });
  });

  // ---------- Emoji picker ----------
  document.querySelectorAll("[data-emoji-picker]").forEach(function (picker) {
    var input = picker.querySelector("[data-emoji-value]");
    picker.querySelectorAll("[data-emoji]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        input.value = btn.getAttribute("data-emoji");
        picker.querySelectorAll(".emoji-opt").forEach(function (b) { b.classList.toggle("selected", b === btn); });
      });
    });
  });

  // ---------- Field editor ----------
  document.querySelectorAll("[data-field-form]").forEach(function (form) {
    var control = form.querySelector("[data-control]");
    var typeSelect = form.querySelector("[data-type-select]");
    var label = form.querySelector("[data-label]");
    var key = form.querySelector("[data-key]");

    function sync() {
      var c = control.value;
      form.querySelectorAll("[data-show-for]").forEach(function (el) {
        el.hidden = el.getAttribute("data-show-for").split(" ").indexOf(c) < 0;
      });
      form.querySelectorAll("[data-hide-for]").forEach(function (el) {
        el.hidden = el.getAttribute("data-hide-for").split(" ").indexOf(c) >= 0;
      });
      var allowed = control.options[control.selectedIndex].getAttribute("data-types").split(",");
      Array.prototype.forEach.call(typeSelect.options, function (o) {
        o.hidden = o.disabled = allowed.indexOf(o.value) < 0;
      });
      if (allowed.indexOf(typeSelect.value) < 0) typeSelect.value = allowed[0];
    }
    control.addEventListener("change", sync);
    sync();

    if (key && label) {
      var touched = !!key.value;
      key.addEventListener("input", function () { touched = true; });
      label.addEventListener("input", function () {
        if (touched) return;
        key.value = label.value.toLowerCase().replace(/\(.*?\)/g, "").replace(/[^a-z0-9]+/g, "_")
          .replace(/^_+|_+$/g, "").replace(/^[^a-z]+/, "").slice(0, 40);
      });
    }

    var body = form.querySelector("[data-options]");
    var tpl = form.querySelector("[data-option-template]");
    var add = form.querySelector("[data-opt-add]");
    var bulk = form.querySelector("[data-opt-bulk]");
    var bulkAdd = form.querySelector("[data-opt-bulk-add]");
    function parseBulk(text) {
      var out = [], cur = "", q = false;
      text = text.replace(/\t/g, ",");
      for (var i = 0; i <= text.length; i++) {
        var ch = text.charAt(i);
        if (i === text.length || (!q && (ch === "," || ch === "\n" || ch === "\r"))) { out.push(cur.trim()); cur = ""; }
        else if (ch === '"') { q = !q; }
        else { cur += ch; }
      }
      return out.filter(function (v) { return v; });
    }
    if (bulk && bulkAdd && body && tpl) bulkAdd.addEventListener("click", function () {
      var have = {};
      body.querySelectorAll("input[name=option_label]").forEach(function (i) { have[i.value.trim().toLowerCase()] = true; });
      var added = 0, skipped = 0;
      parseBulk(bulk.value).forEach(function (label) {
        if (have[label.toLowerCase()]) { skipped++; return; }
        have[label.toLowerCase()] = true;
        body.appendChild(tpl.content.cloneNode(true));
        body.lastElementChild.querySelector("input[name=option_label]").value = label.slice(0, 80);
        added++;
      });
      bulk.value = "";
      var note = form.querySelector("[data-opt-bulk-note]");
      if (note) note.textContent = "Added " + added + " value" + (added === 1 ? "" : "s") + (skipped ? ", skipped " + skipped + " already in the list" : "") + ". Click Save field to keep them.";
    });
    /* Calculated field: show the unit only when two dates are picked, and only allow subtract. */
    var picks = form.querySelectorAll("[data-calc-pick]");
    function syncCalc() {
      var dates = Array.prototype.some.call(picks, function (p) {
        var o = p.options[p.selectedIndex]; return o && o.getAttribute("data-kind") === "date";
      });
      var wrap = form.querySelector("[data-calc-unit-wrap]");
      if (wrap) wrap.hidden = !dates;
      var op = form.querySelector("select[name=calc_op]");
      if (op) Array.prototype.forEach.call(op.options, function (o) { o.disabled = dates && o.value !== "-"; });
      if (op && dates) op.value = "-";
    }
    picks.forEach(function (p) { p.addEventListener("change", syncCalc); });
    if (picks.length) syncCalc();
    if (add) add.addEventListener("click", function () {
      body.appendChild(tpl.content.cloneNode(true));
      body.lastElementChild.querySelector("input[name=option_label]").focus();
    });
    if (body) body.addEventListener("click", function (e) {
      var row = e.target.closest("[data-option-row]");
      if (!row) return;
      if (e.target.matches("[data-opt-up]") && row.previousElementSibling) body.insertBefore(row, row.previousElementSibling);
      if (e.target.matches("[data-opt-down]") && row.nextElementSibling) body.insertBefore(row.nextElementSibling, row);
      if (e.target.matches("[data-opt-remove]")) {
        var name = e.target.getAttribute("data-opt-existing");
        if (name && !window.confirm('Delete option "' + name + '"? Records that already use it keep the stored value, ' +
            "shown without its label. To hide it from new records but keep the label, untick Active instead.")) return;
        row.remove();
      }
    });
    if (body) body.addEventListener("change", function (e) {
      if (e.target.matches("[data-opt-toggle]")) {
        e.target.closest("tr").querySelector("[data-opt-active]").value = e.target.checked ? "1" : "0";
      }
    });
    if (body && !body.children.length && add) add.click();

    // Table columns editor
    var cols = form.querySelector("[data-columns]");
    var colTpl = form.querySelector("[data-col-template]");
    var colAdd = form.querySelector("[data-col-add]");
    if (colAdd) colAdd.addEventListener("click", function () {
      cols.appendChild(colTpl.content.cloneNode(true));
      cols.lastElementChild.querySelector("input[name=col_label]").focus();
    });
    if (cols) cols.addEventListener("click", function (e) {
      var row = e.target.closest("[data-col-row]");
      if (!row) return;
      if (e.target.matches("[data-col-up]") && row.previousElementSibling) cols.insertBefore(row, row.previousElementSibling);
      if (e.target.matches("[data-col-down]") && row.nextElementSibling) cols.insertBefore(row.nextElementSibling, row);
      if (e.target.matches("[data-col-remove]")) {
        if (row.querySelector("input[name=col_key]").value && !window.confirm("Delete this column? Values already saved in it stay in the database but are no longer shown.")) return;
        row.remove();
      }
    });
    if (cols) cols.addEventListener("change", function (e) {
      if (e.target.matches("[data-col-req-toggle]")) {
        e.target.closest("tr").querySelector("[data-col-req]").value = e.target.checked ? "1" : "0";
      }
    });
    if (cols && !cols.children.length && colAdd) colAdd.click();
  });
})();

/* Local times, and closing pop-up menus when clicking elsewhere. */
(function () {
  "use strict";
  function syncModeLabel() {
    var dark = document.documentElement.getAttribute("data-mode") === "dark";
    document.querySelectorAll("[data-mode-label]").forEach(function (el) {
      el.textContent = dark ? "☀️ Day mode" : "🌙 Night mode";
    });
  }
  document.querySelectorAll("[data-toggle-mode]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var dark = document.documentElement.getAttribute("data-mode") !== "dark";
      if (dark) document.documentElement.setAttribute("data-mode", "dark");
      else document.documentElement.removeAttribute("data-mode");
      try { localStorage.setItem("pulse-mode", dark ? "dark" : "light"); } catch (e) {}
      syncModeLabel();
    });
  });
  syncModeLabel();
  document.addEventListener("click", function (e) {
    document.querySelectorAll("details[data-pop][open]").forEach(function (d) {
      if (!d.contains(e.target)) d.removeAttribute("open");
    });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") document.querySelectorAll("details[data-pop][open]").forEach(function (d) { d.removeAttribute("open"); });
  });
})();

/* Pop-up dialogs: export time frame, PDF tab selection, and page-size selectors. */
(function () {
  "use strict";
  document.addEventListener("click", function (e) {
    var opener = e.target.closest("[data-modal-open]");
    if (opener) {
      var dlg = document.getElementById(opener.getAttribute("data-modal-open"));
      if (!dlg) return;
      e.preventDefault();
      var form = dlg.querySelector("form");
      if (opener.hasAttribute("data-action") && form) form.setAttribute("action", opener.getAttribute("data-action"));
      var label = dlg.querySelector("[data-modal-subject]");
      if (label && opener.hasAttribute("data-subject")) label.textContent = opener.getAttribute("data-subject");
      if (dlg.showModal) dlg.showModal(); else dlg.setAttribute("open", "");
      return;
    }
    var closer = e.target.closest("[data-modal-close]");
    if (closer) {
      var d = closer.closest("dialog");
      if (d) { e.preventDefault(); d.close ? d.close() : d.removeAttribute("open"); }
      return;
    }
    if (e.target.tagName === "DIALOG" && e.target.open) e.target.close(); // click on backdrop
  });
  // Close the dialog shortly after a download form is submitted.
  document.querySelectorAll("dialog form[data-download]").forEach(function (form) {
    form.addEventListener("submit", function () {
      var d = form.closest("dialog");
      setTimeout(function () { if (d.close) d.close(); }, 150);
    });
  });
  // Custom range: enable date inputs only when "Custom" is picked.
  document.querySelectorAll("[data-range-form]").forEach(function (form) {
    function sync() {
      var custom = form.querySelector("input[name=range][value=custom]");
      form.querySelectorAll(".custom-range input").forEach(function (i) {
        i.disabled = !(custom && custom.checked);
        i.required = !!(custom && custom.checked);
      });
    }
    form.addEventListener("change", sync);
    sync();
  });
  // "Select all" toggles for PDF tabs.
  document.querySelectorAll("[data-check-all]").forEach(function (box) {
    box.addEventListener("change", function () {
      box.closest("form").querySelectorAll("input[type=checkbox][data-pick]").forEach(function (c) { c.checked = box.checked; });
    });
  });
  document.querySelectorAll("select[data-page-size]").forEach(function (sel) {
    sel.addEventListener("change", function () {
      var url = new URL(window.location.href);
      url.searchParams.set("per_page", sel.value);
      url.searchParams.delete("page");
      window.location = url.toString();
    });
  });
})();

/* Table fields: add and delete rows; numbers stay in order. */
(function () {
  "use strict";
  document.querySelectorAll("[data-grid]").forEach(function (grid) {
    var body = grid.querySelector("[data-grid-body]");
    var tpl = grid.querySelector("[data-grid-template]");
    var next = parseInt(grid.getAttribute("data-grid-next") || "0", 10);
    function renumber() {
      body.querySelectorAll("[data-grid-num]").forEach(function (el, i) { el.textContent = i + 1; });
    }
    var add = grid.querySelector("[data-grid-add]");
    if (add && tpl) add.addEventListener("click", function () {
      var html = tpl.innerHTML.replace(/__IDX__/g, String(next++));
      var holder = document.createElement("tbody");
      holder.innerHTML = html;
      var row = holder.firstElementChild;
      body.appendChild(row);
      renumber();
      var first = row.querySelector("input:not([type=hidden]), select, textarea");
      if (first) first.focus();
    });
    body.addEventListener("click", function (e) {
      var del = e.target.closest("[data-grid-del]");
      if (!del) return;
      var row = del.closest("[data-grid-row]");
      var filled = Array.prototype.some.call(row.querySelectorAll("input:not([type=hidden]), select, textarea"), function (el) {
        return el.type === "checkbox" ? el.checked : el.value.trim() !== "";
      });
      if (filled && !window.confirm("Delete this row?")) return;
      row.remove();
      renumber();
    });
    renumber();
  });
})();

/* Side bar: hide or show on click; remembered in this browser. */
(function () {
  "use strict";
  var root = document.documentElement;
  function sync() {
    var hidden = root.getAttribute("data-sidebar") === "hidden";
    document.querySelectorAll("[data-sidebar-toggle]").forEach(function (b) {
      var text = hidden ? "Show side bar" : "Hide side bar";
      b.setAttribute("aria-label", text); b.setAttribute("title", text);
      b.setAttribute("aria-expanded", hidden ? "false" : "true");
    });
  }
  document.querySelectorAll("[data-sidebar-toggle]").forEach(function (b) {
    b.addEventListener("click", function () {
      var hide = root.getAttribute("data-sidebar") !== "hidden";
      if (hide) root.setAttribute("data-sidebar", "hidden"); else root.removeAttribute("data-sidebar");
      try { localStorage.setItem("pulse-sidebar", hide ? "hidden" : "shown"); } catch (e) {}
      sync();
    });
  });
  sync();
})();

/* Multi-select dropdowns: the summary lists the ticked options. */
(function () {
  "use strict";
  function sync(dd) {
    var names = Array.prototype.map.call(dd.querySelectorAll("input[type=checkbox]:checked"), function (c) {
      return c.getAttribute("data-label");
    });
    var s = dd.querySelector("[data-ms-summary]");
    s.textContent = names.length ? names.join(", ") : s.getAttribute("data-placeholder");
    s.classList.toggle("is-empty", !names.length);
  }
  document.addEventListener("change", function (e) {
    var dd = e.target.closest("[data-ms-dd]");
    if (dd) sync(dd);
  });
  document.addEventListener("click", function (e) {
    var dd = e.target.closest("[data-ms-dd].is-disabled");
    if (dd && e.target.closest("summary")) e.preventDefault();
  });
})();

/* Transposed table fields: each entry is a column. */
(function () {
  "use strict";
  document.querySelectorAll("[data-grid-t]").forEach(function (grid) {
    var next = parseInt(grid.getAttribute("data-grid-next") || "0", 10);
    var head = grid.querySelector("[data-t-head]");
    function renumber() {
      head.querySelectorAll("[data-grid-num]").forEach(function (el, i) { el.textContent = i + 1; });
    }
    function cellFrom(tpl, idx) {
      var holder = document.createElement("tr");
      holder.innerHTML = tpl.innerHTML.replace(/__IDX__/g, String(idx));
      return holder.firstElementChild;
    }
    var add = grid.querySelector("[data-grid-add]");
    if (add) add.addEventListener("click", function () {
      var idx = next++;
      head.appendChild(cellFrom(grid.querySelector("[data-t-template-head]"), idx));
      grid.querySelectorAll("tr[data-t-col]").forEach(function (tr) {
        var tpl = grid.querySelector('template[data-t-template="' + tr.getAttribute("data-t-col") + '"]');
        if (tpl) tr.appendChild(cellFrom(tpl, idx));
      });
      renumber();
      var scroller = grid.querySelector(".grid-t-scroll");
      if (scroller) scroller.scrollLeft = scroller.scrollWidth;
    });
    grid.addEventListener("click", function (e) {
      var del = e.target.closest("[data-grid-del]");
      if (!del) return;
      var idx = del.closest("[data-entry]").getAttribute("data-entry");
      var cells = grid.querySelectorAll('table [data-entry="' + idx + '"]');
      var filled = Array.prototype.some.call(cells, function (c) {
        return Array.prototype.some.call(c.querySelectorAll("input:not([type=hidden]), select, textarea"), function (el) {
          return el.type === "checkbox" ? el.checked : el.value.trim() !== "";
        });
      });
      if (filled && !window.confirm("Delete this entry?")) return;
      cells.forEach(function (c) { c.remove(); });
      renumber();
    });
    renumber();
  });
})();

/* Column chooser on list tables: show/hide columns at once and save the choice for the user. */
(function () {
  "use strict";
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  document.querySelectorAll("[data-col-picker]").forEach(function (picker) {
    var name = picker.getAttribute("data-col-picker");
    var table = document.querySelector('table[data-cols="' + name + '"]');
    var boxes = Array.prototype.slice.call(picker.querySelectorAll('input[type="checkbox"]'));
    var count = picker.querySelector("[data-col-count]");
    function apply() {
      if (!table) return;
      var heads = Array.prototype.slice.call(table.tHead.rows[0].cells);
      var on = {};
      boxes.forEach(function (b) { on[b.value] = b.checked; });
      heads.forEach(function (th, i) {
        var key = th.getAttribute("data-col");
        if (!key || !(key in on)) return;
        var hide = !on[key];
        th.classList.toggle("col-off", hide);
        Array.prototype.forEach.call(table.tBodies[0].rows, function (row) {
          if (row.cells[i]) row.cells[i].classList.toggle("col-off", hide);
        });
      });
      if (count) count.textContent = boxes.filter(function (b) { return b.checked; }).length + "/" + boxes.length;
    }
    function save(body) {
      body.table = name;
      fetch(picker.getAttribute("data-save"), {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify(body)
      });
    }
    boxes.forEach(function (b) {
      b.addEventListener("change", function () {
        if (!boxes.some(function (x) { return x.checked; })) { b.checked = true; return; }  // keep one column
        apply();
        save({ columns: boxes.filter(function (x) { return x.checked; }).map(function (x) { return x.value; }) });
      });
    });
    var reset = picker.querySelector("[data-col-reset]");
    if (reset) reset.addEventListener("click", function () {
      save({ reset: true });
      window.setTimeout(function () { window.location.reload(); }, 150);
    });
    apply();
  });
})();

/* Live notifications: poll the unread count and refresh the bell panel without a page reload. */
(function () {
  "use strict";
  var bell = document.querySelector("[data-notif-live]");
  if (!bell || !window.fetch) return;
  var badge = bell.querySelector("[data-bell-badge]");
  var body = bell.querySelector("[data-notif-body]");
  var summary = bell.querySelector("summary");
  var last = parseInt((badge && !badge.hidden && badge.textContent) || "0", 10) || 0;
  var baseTitle = document.title.replace(/^\(\d+\+?\) /, "");
  var url = bell.getAttribute("data-notif-live");
  function show(count) {
    if (badge) {
      badge.hidden = !count;
      badge.textContent = count < 100 ? String(count) : "99+";
    }
    if (summary) summary.setAttribute("aria-label", "Notifications" + (count ? ", " + count + " unread" : ""));
    document.title = (count ? "(" + (count < 100 ? count : "99+") + ") " : "") + baseTitle;
    if (count > last) {
      bell.classList.remove("ring");
      void bell.offsetWidth;  // restart the animation
      bell.classList.add("ring");
    }
    last = count;
  }
  function poll() {
    if (document.hidden) return;
    fetch(url + "?next=" + encodeURIComponent(location.pathname + location.search),
          { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok && (r.headers.get("Content-Type") || "").indexOf("json") >= 0 ? r.json() : null; })
      .then(function (data) {
        if (!data) return;
        if (body && !bell.open) body.innerHTML = data.html;  // never swap the list while it is being read
        show(data.count);
      })
      .catch(function () {});
  }
  show(last);
  window.setInterval(poll, 10000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
  window.addEventListener("focus", poll);
})();

/* Dashboard time frame: Daily/Weekly/Monthly apply at once; Custom shows the date range. */
(function () {
  "use strict";
  document.querySelectorAll("[data-dash-filters]").forEach(function (form) {
    var custom = form.querySelector(".dash-custom");
    form.querySelectorAll('input[name="p"]').forEach(function (r) {
      r.addEventListener("change", function () {
        form.querySelectorAll(".seg-opt").forEach(function (l) { l.classList.toggle("on", l.contains(r) ? r.checked : false); });
        if (r.value === "custom") { if (custom) { custom.hidden = false; custom.querySelector("input").focus(); } return; }
        if (custom) custom.querySelectorAll("input").forEach(function (i) { i.disabled = true; });
        form.submit();
      });
    });
  });
})();


/* Calculated fields on record forms: recompute as the inputs change. */
(function () {
  "use strict";
  var outs = document.querySelectorAll("[data-calc]");
  if (!outs.length) return;
  function val(form, key, results) {
    if (key in results) return results[key];
    var el = form.querySelector('[name="' + key + '"]');
    if (!el || el.value === "") return null;
    if (el.getAttribute("data-kind") === "date" || /^\d{4}-\d{2}-\d{2}/.test(el.value)) {
      var t = Date.parse(el.value.length === 10 ? el.value + "T00:00" : el.value);
      return isNaN(t) ? null : { date: t };
    }
    var n = parseFloat(el.value);
    return isNaN(n) ? null : n;
  }
  function run() {
    var results = {};
    for (var pass = 0; pass < 2; pass++) {
      outs.forEach(function (out) {
        var form = out.form || document;
        var a = val(form, out.getAttribute("data-calc-a"), results), b = val(form, out.getAttribute("data-calc-b"), results);
        var op = out.getAttribute("data-calc-op"), dec = parseInt(out.getAttribute("data-calc-decimals") || "2", 10);
        var r = null;
        if (a !== null && b !== null) {
          if (typeof a === "object" || typeof b === "object") {
            if (typeof a === "object" && typeof b === "object") {
              var div = { minutes: 60000, hours: 3600000, days: 86400000 }[out.getAttribute("data-calc-unit") || "minutes"];
              r = (a.date - b.date) / div;
            }
          } else if (op === "+") r = a + b; else if (op === "-") r = a - b;
          else if (op === "*") r = a * b; else if (op === "/") r = b === 0 ? null : a / b;
        }
        if (r !== null) r = Math.round(r * Math.pow(10, dec)) / Math.pow(10, dec);
        var key = out.id.replace(/^f_/, "");
        results[key] = r;
        out.value = r === null ? "" : String(r);
      });
    }
  }
  document.addEventListener("input", run);
  document.addEventListener("change", run);
  run();
})();

/* Date and time pickers: a calendar with typed hour and minute boxes instead of scrolling lists.
   The submitted value keeps the same format (2026-12-31 / 2026-12-31T14:30). */
(function () {
  "use strict";
  if (!window.flatpickr) return;
  function setup(el) {
    if (el._flatpickr || el.disabled || el.closest("template")) return;
    var withTime = el.type === "datetime-local";
    el.type = "text";
    el.setAttribute("data-kind", "date");
    window.flatpickr(el, {
      enableTime: withTime, time_24hr: true, allowInput: true, minuteIncrement: 1,
      dateFormat: withTime ? "Y-m-d\\TH:i" : "Y-m-d",
      altInput: true, altFormat: withTime ? "d M Y H:i" : "d M Y",
      onChange: function () { el.dispatchEvent(new Event("change", { bubbles: true })); },
      onReady: function (_, __, fp) {
        if (fp.altInput) { fp.altInput.className = el.className + " fp-alt"; fp.altInput.placeholder = withTime ? "dd Mmm yyyy hh:mm" : "dd Mmm yyyy"; }
        var bar = document.createElement("div");
        bar.className = "fp-quick";
        [["Now", 0], ["Today", 0], ["Clear", null]].forEach(function (q, i) {
          if (!withTime && i === 0) return;
          var b = document.createElement("button");
          b.type = "button"; b.textContent = q[0];
          b.addEventListener("click", function () {
            if (q[1] === null) fp.clear();
            else { var d = new Date(); if (q[0] === "Today" && withTime) d.setHours(0, 0, 0, 0); fp.setDate(d, true); }
            fp.close();
          });
          bar.appendChild(b);
        });
        fp.calendarContainer.appendChild(bar);
      }
    });
  }
  function scan(root) {
    (root.querySelectorAll ? root : document).querySelectorAll('input[type="date"], input[type="datetime-local"]').forEach(setup);
  }
  scan(document);
  new MutationObserver(function (muts) {
    muts.forEach(function (m) { m.addedNodes.forEach(function (n) { if (n.nodeType === 1) { if (n.matches && n.matches('input[type="date"], input[type="datetime-local"]')) setup(n); else scan(n); } }); });
  }).observe(document.body, { childList: true, subtree: true });
})();
