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

  // Table rows do not open on click: only the view icon (or the ticket link) opens a ticket.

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
    var clear = form.querySelector("[data-opt-clear]");
    if (clear && body) clear.addEventListener("click", function () {
      var n = body.querySelectorAll("[data-option-row]").length;
      if (!n) return;
      if (!window.confirm("Remove all " + n + " options? Records that already use them keep the stored value, " +
          "shown without its label. Nothing is saved until you click Save field.")) return;
      body.innerHTML = "";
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
        e.target.previousElementSibling.value = e.target.checked ? "1" : "0";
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
      form.querySelectorAll(".custom-range").forEach(function (div) {
        var label = div.previousElementSibling;
        var radio = label && label.querySelector("input[type=radio]");
        var on = !!(radio && radio.checked);
        div.querySelectorAll("input, select").forEach(function (i) {
          i.disabled = !on;
          i.required = on && i.name !== "to";
        });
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
      enableTime: withTime, time_24hr: false, allowInput: true, minuteIncrement: 1,
      dateFormat: withTime ? "Y-m-d\\TH:i" : "Y-m-d",
      altInput: true, altFormat: withTime ? "d M Y h:i K" : "d M Y",
      onChange: function () { el.dispatchEvent(new Event("change", { bubbles: true })); },
      onReady: function (_, __, fp) {
        if (fp.altInput) { fp.altInput.className = el.className + " fp-alt"; fp.altInput.placeholder = withTime ? "dd Mmm yyyy hh:mm AM" : "dd Mmm yyyy"; }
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

/* Round 11: drop-down panels float above the page (never clipped by a card), open upwards when
   there is no room below, and scroll when the list is long. */
var pulsePlace = (function () {
  "use strict";
  return function (anchor, panel) {
    var r = anchor.getBoundingClientRect(), vh = window.innerHeight, gap = 6;
    var below = vh - r.bottom - gap - 8, above = r.top - gap - 8;
    var up = below < 220 && above > below;
    var room = Math.max(120, Math.min(320, up ? above : below));
    panel.style.position = "fixed";
    panel.style.left = Math.max(8, r.left) + "px";
    panel.style.width = Math.max(r.width, 200) + "px";
    panel.style.right = "auto";
    panel.style.maxHeight = room + "px";
    panel.style.marginTop = "0";
    if (up) { panel.style.top = "auto"; panel.style.bottom = (vh - r.top + gap) + "px"; }
    else { panel.style.bottom = "auto"; panel.style.top = (r.bottom + gap) + "px"; }
  };
})();

/* Multi-select drop-downs: placement + type to filter. */
(function () {
  "use strict";
  function inTransposed(dd) { return !!dd.closest(".grid-table-t"); }
  document.addEventListener("toggle", function (e) {
    var dd = e.target;
    if (!dd.matches || !dd.matches("[data-ms-dd]") || !dd.open || inTransposed(dd)) return;
    pulsePlace(dd.querySelector("summary"), dd.querySelector(".ms-dd-panel"));
    var f = dd.querySelector("[data-ms-filter]");
    if (f) { f.value = ""; filter(dd, ""); setTimeout(function () { f.focus(); }, 0); }
  }, true);
  function filter(dd, q) {
    q = q.trim().toLowerCase();
    dd.querySelectorAll(".ms-dd-panel label.check").forEach(function (l) {
      l.hidden = !!q && l.textContent.toLowerCase().indexOf(q) < 0;
    });
  }
  document.addEventListener("input", function (e) {
    if (e.target.matches("[data-ms-filter]")) filter(e.target.closest("[data-ms-dd]"), e.target.value);
  });
  document.addEventListener("keydown", function (e) {
    if (e.target.matches("[data-ms-filter]") && e.key === "Enter") e.preventDefault();
  });
  function reflow() {
    document.querySelectorAll("[data-ms-dd][open]").forEach(function (dd) {
      if (!inTransposed(dd)) pulsePlace(dd.querySelector("summary"), dd.querySelector(".ms-dd-panel"));
    });
  }
  window.addEventListener("scroll", reflow, true);
  window.addEventListener("resize", reflow);
})();

/* Single-choice drop-downs on record forms: type to see matching options (the <select> stays
   the submitted value). */
(function () {
  "use strict";
  var open = null;
  function build(sel) {
    if (sel._combo || sel.closest("template")) return;
    var wrap = document.createElement("div");
    wrap.className = "combo" + (sel.classList.contains("input-sm") ? " combo-sm" : "");
    var input = document.createElement("input");
    input.type = "text";
    input.className = sel.className + " combo-input";
    input.setAttribute("autocomplete", "off");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-label", sel.getAttribute("aria-label") || (sel.id && document.querySelector('label[for="' + sel.id + '"]') ? document.querySelector('label[for="' + sel.id + '"]').textContent.trim() : "Choose"));
    if (sel.id) { input.id = sel.id; sel.id = sel.id + "__sel"; }
    input.disabled = sel.disabled;
    var list = document.createElement("ul");
    list.className = "combo-list";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(input); wrap.appendChild(list); wrap.appendChild(sel);
    sel.hidden = true;
    sel.tabIndex = -1;
    var placeholder = sel.options.length && sel.options[0].value === "" ? sel.options[0].text : "Select…";
    input.placeholder = placeholder;
    var active = -1;
    function label() { var o = sel.options[sel.selectedIndex]; return o && o.value ? o.text : ""; }
    function syncText() { input.value = label(); }
    function items() { return Array.prototype.slice.call(list.querySelectorAll("li:not([hidden])")); }
    function render(q) {
      list.innerHTML = "";
      q = (q || "").trim().toLowerCase();
      var n = 0;
      Array.prototype.forEach.call(sel.options, function (o) {
        if (!o.value) return;
        if (q && o.text.toLowerCase().indexOf(q) < 0) return;
        var li = document.createElement("li");
        li.setAttribute("role", "option");
        li.textContent = o.text;
        li.dataset.value = o.value;
        if (o.value === sel.value) li.className = "is-picked";
        list.appendChild(li); n++;
      });
      if (!n) { var none = document.createElement("li"); none.className = "combo-none"; none.textContent = "No matching values"; list.appendChild(none); }
      active = -1;
    }
    function show(q) {
      if (input.disabled) return;
      if (open && open !== api) open.hide(true);
      render(q);
      list.hidden = false; input.setAttribute("aria-expanded", "true");
      pulsePlace(input, list);
      open = api;
      var picked = list.querySelector(".is-picked");
      if (picked && !q) picked.scrollIntoView({ block: "nearest" });
    }
    function hide(restore) {
      list.hidden = true; input.setAttribute("aria-expanded", "false");
      if (open === api) open = null;
      if (restore) syncText();
    }
    function choose(value) {
      if (sel.value !== value) { sel.value = value; sel.dispatchEvent(new Event("change", { bubbles: true })); }
      syncText(); hide(false);
    }
    function mark(i) {
      var all = items().filter(function (li) { return li.dataset.value !== undefined; });
      if (!all.length) return;
      active = (i + all.length) % all.length;
      all.forEach(function (li, n) { li.classList.toggle("is-active", n === active); });
      all[active].scrollIntoView({ block: "nearest" });
    }
    input.addEventListener("focus", function () { input.select(); show(""); });
    input.addEventListener("click", function () { if (list.hidden) show(""); });
    input.addEventListener("input", function () {
      show(input.value);
      if (!input.value.trim() && sel.value) { sel.value = ""; sel.dispatchEvent(new Event("change", { bubbles: true })); }
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { e.preventDefault(); if (list.hidden) show(""); mark(active + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); mark(active - 1); }
      else if (e.key === "Enter") {
        if (list.hidden) return;
        e.preventDefault();
        var all = items().filter(function (li) { return li.dataset.value !== undefined; });
        var li = all[active >= 0 ? active : 0];
        if (li && (active >= 0 || input.value.trim())) choose(li.dataset.value); else hide(true);
      } else if (e.key === "Escape") { hide(true); }
      else if (e.key === "Tab") { hide(true); }
    });
    input.addEventListener("blur", function () { setTimeout(function () { if (open === api) hide(true); else syncText(); }, 150); });
    list.addEventListener("mousedown", function (e) {
      var li = e.target.closest("li");
      e.preventDefault();
      if (li && li.dataset.value !== undefined) choose(li.dataset.value);
    });
    sel.addEventListener("change", syncText);
    var api = { hide: hide, place: function () { pulsePlace(input, list); }, input: input };
    sel._combo = api;
    syncText();
  }
  function scan(root) { (root.querySelectorAll ? root : document).querySelectorAll("select[data-combo]").forEach(build); }
  scan(document);
  new MutationObserver(function (muts) {
    muts.forEach(function (m) { m.addedNodes.forEach(function (n) {
      if (n.nodeType !== 1) return;
      if (n.matches && n.matches("select[data-combo]")) build(n); else scan(n);
    }); });
  }).observe(document.body, { childList: true, subtree: true });
  window.addEventListener("scroll", function (e) { if (open && !(e.target.closest && e.target.closest(".combo-list"))) open.place(); }, true);
  window.addEventListener("resize", function () { if (open) open.place(); });
})();

/* Sidebar: opening one parent menu closes the others. */
(function () {
  "use strict";
  var groups = document.querySelectorAll(".sidebar details.nav-group");
  groups.forEach(function (g) {
    g.addEventListener("toggle", function () {
      if (!g.open) return;
      groups.forEach(function (o) { if (o !== g && o.open) o.open = false; });
    });
  });
})();

/* Email ticket pop-up: filter the people list as you type. */
(function () {
  "use strict";
  document.addEventListener("input", function (e) {
    if (!e.target.matches("[data-mail-filter]")) return;
    var q = e.target.value.trim().toLowerCase();
    e.target.closest("[data-mail-list]").querySelectorAll(".mail-person").forEach(function (row) {
      row.hidden = q && row.getAttribute("data-name").indexOf(q) < 0 && !row.querySelector("input").checked;
    });
  });
})();

/* Sidebar sections (Menus, Tools, Portal Management) remember whether they were open. */
(function () {
  "use strict";
  document.querySelectorAll(".sidebar details[data-remember]").forEach(function (d) {
    var key = "pulse:" + d.getAttribute("data-remember");
    var saved = null;
    try { saved = window.localStorage.getItem(key); } catch (e) { /* storage off */ }
    var holdsActive = !!d.querySelector(".nav-link.active, .nav-link.has-active");
    if (saved === "0" && !holdsActive) d.open = false;
    if (saved === "1") d.open = true;
    d.addEventListener("toggle", function () {
      try { window.localStorage.setItem(key, d.open ? "1" : "0"); } catch (e) { /* storage off */ }
    });
  });
})();

/* Bulk upload, Map columns: add or remove the fields an Excel column fills. Each chosen
   field is a chip carrying a hidden input map_<column index>. The primary radio is only
   offered on a column that fills a text field. */
(function () {
  "use strict";
  var table = document.querySelector("[data-bulk-map]");
  if (!table) return;
  function refresh(row) {
    var chips = row.querySelectorAll(".map-chip");
    var hasText = Array.prototype.some.call(chips, function (c) { return c.getAttribute("data-text") === "1"; });
    var radio = row.querySelector("input[name=primary]");
    if (radio) { radio.disabled = !hasText; if (!hasText) radio.checked = false; }
    var state = row.querySelector("[data-map-state]");
    if (state) {
      state.textContent = chips.length ? "Mapped" : "Skipped";
      state.className = "chip " + (chips.length ? "chip-resolved" : "chip-in_progress");
    }
    var none = row.querySelector("[data-map-none]");
    if (none) none.hidden = chips.length > 0;
    var arrow = row.querySelector("[data-map-arrow]");
    if (arrow) arrow.classList.toggle("on", chips.length > 0);
    var count = document.querySelector("[data-map-count]");
    if (count) count.textContent = Array.prototype.filter.call(table.querySelectorAll("[data-map-row]"),
      function (r) { return r.querySelector(".map-chip"); }).length;
  }
  table.addEventListener("change", function (e) {
    var sel = e.target.closest("select[data-add-field]");
    if (!sel || !sel.value) return;
    var row = sel.closest("[data-map-row]");
    var opt = sel.options[sel.selectedIndex];
    if (!row.querySelector('.map-chip input[value="' + sel.value + '"]')) {
      var chip = document.createElement("span");
      chip.className = "map-chip";
      chip.setAttribute("data-text", opt.getAttribute("data-text") || "0");
      chip.innerHTML = '<span></span> <span class="caption"></span><input type="hidden"><button type="button" class="chip-x" aria-label="Remove">×</button>';
      chip.children[0].textContent = opt.getAttribute("data-label");
      chip.children[1].textContent = opt.getAttribute("data-type");
      chip.querySelector("input").name = "map_" + row.getAttribute("data-map-row");
      chip.querySelector("input").value = sel.value;
      row.querySelector("[data-chips]").appendChild(chip);
    }
    sel.value = "";
    refresh(row);
  });
  table.addEventListener("click", function (e) {
    var x = e.target.closest(".chip-x");
    if (!x) return;
    var row = x.closest("[data-map-row]");
    x.closest(".map-chip").remove();
    refresh(row);
  });
  table.querySelectorAll("[data-map-row]").forEach(refresh);
})();

/* Bulk upload steps: unsaved mapping work is saved before following any link (step pills,
   Back, the side bar), so moving between steps never loses it. */
(function () {
  "use strict";
  var form = document.querySelector("form[data-autosave]");
  if (!form) return;
  var dirty = false;
  form.addEventListener("change", function () { dirty = true; });
  form.addEventListener("input", function () { dirty = true; });
  form.addEventListener("click", function (e) { if (e.target.closest(".chip-x")) dirty = true; });
  form.addEventListener("submit", function () { dirty = false; });
  document.addEventListener("click", function (e) {
    var a = e.target.closest("a[href]");
    if (!dirty || !a || a.target || a.hasAttribute("download") || e.ctrlKey || e.metaKey || e.shiftKey) return;
    var url = new URL(a.href, window.location.href);
    if (url.origin !== window.location.origin || url.pathname === window.location.pathname) return;
    e.preventDefault();
    [["action", "save"], ["goto", url.pathname + url.search]].forEach(function (kv) {
      var input = document.createElement("input");
      input.type = "hidden"; input.name = kv[0]; input.value = kv[1];
      form.appendChild(input);
    });
    dirty = false;
    form.submit();
  });
})();

/* Bulk upload, Map lookup values: the state next to each value follows the option picked. */
(function () {
  "use strict";
  var selects = document.querySelectorAll("select[data-lk]");
  if (!selects.length) return;
  function update(sel) {
    var chip = sel.closest("tr").querySelector("[data-lk-state]");
    var v = sel.value, auto = sel.getAttribute("data-auto");
    sel.classList.toggle("bu-missing", !v);
    if (chip) {
      chip.textContent = !v ? "needs a value" : (v === auto ? "matched" : "mapped by you");
      chip.className = "chip " + (!v ? "chip-p1" : (v === auto ? "chip-resolved" : "chip-open"));
    }
    var missing = Array.prototype.filter.call(selects, function (s) { return !s.value; }).length;
    var box = document.querySelector("[data-lk-missing]");
    if (box) { box.hidden = !missing; box.querySelector("[data-lk-count]").textContent = missing; }
  }
  selects.forEach(function (sel) { sel.addEventListener("change", function () { update(sel); }); });
})();

/* Email template: subject builder. The subject is a row of parts, free text and field values,
   kept in sync with the saved pattern ("Text {field_key} text ..."), with a live preview. */
(function () {
  "use strict";
  var box = document.querySelector("[data-subject-builder]");
  if (!box) return;
  var raw = document.querySelector("[data-subject-raw]");
  var partsEl = box.querySelector("[data-parts]");
  var preview = box.querySelector("[data-preview]");
  var labels = {}, samples = JSON.parse(box.getAttribute("data-samples") || "{}");
  JSON.parse(box.getAttribute("data-labels") || "[]").forEach(function (p) { labels[p[0]] = p[1]; });
  var parts = [];
  function parse(text) {
    var out = [], rx = /\{([A-Za-z0-9_]+)\}/g, last = 0, m;
    while ((m = rx.exec(text))) {
      if (m.index > last) out.push({ t: "text", v: text.slice(last, m.index) });
      out.push({ t: "field", v: m[1] });
      last = rx.lastIndex;
    }
    if (last < text.length) out.push({ t: "text", v: text.slice(last) });
    return out;
  }
  function pattern() { return parts.map(function (p) { return p.t === "field" ? "{" + p.v + "}" : p.v; }).join(""); }
  function sync() {
    raw.value = pattern();
    preview.textContent = parts.map(function (p) { return p.t === "field" ? (samples[p.v] || "") : p.v; })
      .join("").replace(/\s+/g, " ").trim() || "(empty)";
  }
  function button(label, title, fn) {
    var b = document.createElement("button");
    b.type = "button"; b.className = "subj-btn"; b.textContent = label; b.title = title; b.setAttribute("aria-label", title);
    b.addEventListener("click", fn);
    return b;
  }
  function render() {
    partsEl.innerHTML = "";
    parts.forEach(function (p, i) {
      var el = document.createElement("span");
      el.className = "subj-part " + (p.t === "field" ? "is-field" : "is-text");
      if (p.t === "field") {
        var tag = document.createElement("span");
        tag.textContent = labels[p.v] || p.v;
        el.appendChild(tag);
      } else {
        var input = document.createElement("input");
        input.className = "subj-text"; input.value = p.v; input.placeholder = "text";
        input.size = Math.max(4, p.v.length + 1);
        input.addEventListener("input", function () { p.v = input.value; input.size = Math.max(4, input.value.length + 1); sync(); });
        el.appendChild(input);
      }
      if (i > 0) el.appendChild(button("‹", "Move left", function () { parts.splice(i - 1, 0, parts.splice(i, 1)[0]); render(); }));
      if (i < parts.length - 1) el.appendChild(button("›", "Move right", function () { parts.splice(i + 1, 0, parts.splice(i, 1)[0]); render(); }));
      el.appendChild(button("×", "Remove", function () { parts.splice(i, 1); render(); }));
      partsEl.appendChild(el);
    });
    sync();
  }
  box.querySelector("[data-add-text]").addEventListener("click", function () {
    parts.push({ t: "text", v: " " }); render();
    var inputs = partsEl.querySelectorAll(".subj-text"); if (inputs.length) inputs[inputs.length - 1].focus();
  });
  box.querySelector("[data-add-part]").addEventListener("change", function (e) {
    if (!e.target.value) return;
    parts.push({ t: "field", v: e.target.value }); e.target.value = ""; render();
  });
  raw.addEventListener("change", function () { parts = parse(raw.value); render(); });
  parts = parse(raw.value);
  render();
})();

// Database browser: copy the document's JSON.
document.addEventListener("click", function (e) {
  var btn = e.target.closest && e.target.closest("[data-copy-json]");
  if (!btn) return;
  var pre = document.getElementById("db-json");
  if (pre && navigator.clipboard) navigator.clipboard.writeText(pre.textContent).then(function () { btn.textContent = "Copied"; });
});

// Bulk update: select all, live count, submit enabled only with tickets and a change picked.
(function () {
  var form = document.querySelector("[data-bup]");
  var range = document.querySelector("[data-bup-range]");
  if (range) range.addEventListener("change", function () {
    var c = document.querySelector("[data-bup-custom]");
    if (c) c.hidden = range.value !== "custom";
  });
  if (!form) return;
  var all = form.querySelector("[data-bup-all]");
  var btn = form.querySelector("[data-bup-submit]");
  function rows() { return Array.prototype.slice.call(form.querySelectorAll("[data-bup-row]")); }
  function sync() {
    var picked = rows().filter(function (r) { return r.checked; }).length;
    var change = Array.prototype.some.call(form.querySelectorAll("[data-bup-field]"), function (s) { return s.value; });
    form.querySelector("[data-bup-count]").textContent = picked;
    if (all) { all.checked = picked && picked === rows().length; all.indeterminate = picked > 0 && picked < rows().length; }
    btn.disabled = !(picked && change);
    btn.textContent = picked ? "Update " + picked + " ticket" + (picked === 1 ? "" : "s") : "Update selected";
  }
  if (all) all.addEventListener("change", function () { rows().forEach(function (r) { r.checked = all.checked; }); sync(); });
  form.addEventListener("change", sync);
  form.addEventListener("submit", function (e) {
    var n = rows().filter(function (r) { return r.checked; }).length;
    if (!window.confirm("Update " + n + " ticket" + (n === 1 ? "" : "s") + "? Each change is recorded in the ticket history and the Audit Trail.")) e.preventDefault();
  });
  sync();
})();

/* Side bar filter: type to show only matching menus and screens ("/" focuses it, Esc clears). */
(function () {
  "use strict";
  var box = document.querySelector("[data-nav-filter]");
  if (!box) return;
  var side = box.closest(".sidebar");
  var none = side.querySelector("[data-nav-nomatch]");
  var saved = null;
  function textOf(el) { var t = el.querySelector(".nav-text"); return (t ? t.textContent : el.textContent).trim().toLowerCase(); }
  function apply() {
    var q = box.value.trim().toLowerCase();
    var any = false;
    if (q && saved === null) {
      saved = [];
      side.querySelectorAll("details").forEach(function (d) { saved.push([d, d.open]); });
    }
    side.querySelectorAll(".nav-group").forEach(function (g) {
      var head = g.querySelector(":scope > summary");
      var kids = g.querySelectorAll(".nav-children > .nav-link");
      var headHit = !q || textOf(head).indexOf(q) >= 0;
      var kidHit = false;
      kids.forEach(function (k) {
        var hit = !q || headHit || textOf(k).indexOf(q) >= 0;
        if (hit) kidHit = true;
        k.toggleAttribute("data-nav-hide", !hit);
      });
      var show = headHit || kidHit;
      g.toggleAttribute("data-nav-hide", !show);
      if (q && show) { g.open = true; any = true; }
    });
    side.querySelectorAll(".nav > .nav-link, .nav-sec > .nav-link, .nav-sec-plain > .nav-link, .nav-bottom > .nav-link").forEach(function (a) {
      var hit = !q || textOf(a).indexOf(q) >= 0;
      a.toggleAttribute("data-nav-hide", !hit);
      if (q && hit) any = true;
    });
    side.querySelectorAll(".nav-sec").forEach(function (sec) {
      var visible = sec.querySelector(":scope > .nav-group:not([data-nav-hide]), :scope > .nav-link:not([data-nav-hide])");
      sec.toggleAttribute("data-nav-hide", !!q && !visible);
      if (q && visible) sec.open = true;
    });
    if (none) none.hidden = !q || any;
    if (!q && saved) { saved.forEach(function (p) { p[0].open = p[1]; }); saved = null; }
  }
  box.addEventListener("input", apply);
  box.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { box.value = ""; apply(); box.blur(); }
    if (e.key === "Enter") {
      e.preventDefault();
      var first = side.querySelector(".nav-children > .nav-link:not([data-nav-hide]), .nav-sec > .nav-link:not([data-nav-hide]), .nav-bottom > .nav-link:not([data-nav-hide])");
      var g = side.querySelector(".nav-group:not([data-nav-hide])");
      if (g && g.querySelector(".nav-children > .nav-link:not([data-nav-hide])")) first = g.querySelector(".nav-children > .nav-link:not([data-nav-hide])");
      if (first && first.href) window.location.href = first.href;
    }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    if (side.offsetParent === null) return;
    e.preventDefault();
    box.focus();
  });
})();

/* Back button on every screen: returns to the screen you came from in this tab (with its filters
   and page), skipping reloads of the same page after a save. Without one, it goes to the home page. */
(function () {
  "use strict";
  var btn = document.querySelector("[data-back]");
  var KEY = "pulse:trail";
  var here = window.location.pathname + window.location.search;
  var trail = [];
  try { trail = JSON.parse(window.sessionStorage.getItem(KEY) || "[]"); } catch (e) { trail = []; }
  if (!Array.isArray(trail)) trail = [];
  var going = null;
  try { going = window.sessionStorage.getItem(KEY + ":back"); window.sessionStorage.removeItem(KEY + ":back"); } catch (e) { /* storage off */ }
  function path(u) { return (u || "").split("?")[0]; }
  if (going && trail.length && trail[trail.length - 1] === going) {
    /* arrived by the Back button: keep the trail as it is */
  } else if (trail.length && path(trail[trail.length - 1]) === path(here)) {
    trail[trail.length - 1] = here;                  /* same screen again (filter, page, save) */
  } else if (trail.length > 1 && trail[trail.length - 2] === here) {
    trail.pop();                                     /* the browser's own back */
  } else {
    trail.push(here);
  }
  trail = trail.slice(-30);
  try { window.sessionStorage.setItem(KEY, JSON.stringify(trail)); } catch (e) { /* storage off */ }
  if (!btn) return;
  var home = "/";
  var target = trail.length > 1 ? trail[trail.length - 2] : (path(here) !== home ? home : null);
  if (!target) return;
  btn.hidden = false;
  function goBack() {
    if (trail.length > 1) {
      trail.pop();
      try {
        window.sessionStorage.setItem(KEY, JSON.stringify(trail));
        window.sessionStorage.setItem(KEY + ":back", target);
      } catch (e) { /* storage off */ }
    }
    window.location.href = target;
  }
  btn.addEventListener("click", goBack);
  document.addEventListener("keydown", function (e) {
    if (e.altKey && e.key === "ArrowLeft" && !e.ctrlKey && !e.metaKey) { e.preventDefault(); goBack(); }
  });
})();

/* Field form: offer only the roles that fit the chosen control, and show the Status
   "Counts as" column only for the Status field. */
(function () {
  "use strict";
  var sel = document.querySelector("[data-role-select]");
  if (!sel) return;
  var form = sel.form;
  var control = form.querySelector("[name=control]");
  var wasStatus = sel.getAttribute("data-is-status") === "1";
  function sync() {
    var c = control ? control.value : "";
    Array.prototype.forEach.call(sel.options, function (o) {
      var ok = !o.value || (o.getAttribute("data-controls") || "").split(" ").indexOf(c) >= 0;
      o.disabled = !ok;
      o.hidden = !ok;
    });
    if (sel.selectedOptions[0] && sel.selectedOptions[0].disabled) sel.value = "";
    var status = sel.value === "status" || (!sel.value && wasStatus);
    form.querySelectorAll("[data-status-only]").forEach(function (el) { el.hidden = !status; });
  }
  sel.addEventListener("change", sync);
  if (control) control.addEventListener("change", sync);
  form.addEventListener("click", function () { setTimeout(sync, 0); });  /* new option rows */
  sync();
})();

// System health: "Needs a look" hides the checks that passed.
document.addEventListener("click", function (e) {
  var btn = e.target.closest && e.target.closest("[data-sh-filter]");
  if (!btn) return;
  var board = document.querySelector("[data-sh-board]");
  if (!board) return;
  board.classList.toggle("sh-hide-pass", btn.getAttribute("data-sh-filter") === "needs");
  document.querySelectorAll("[data-sh-filter]").forEach(function (b) { b.classList.toggle("on", b === btn); });
});
