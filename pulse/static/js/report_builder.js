/* Report builder: Markdown editors, follow-up timeline fetch, "use data" buttons, row order. */
(function () {
  "use strict";

  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#x27;");
  }
  // Same subset as report_builder.md_html on the server.
  function inline(s) {
    var out = esc(s);
    out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s"']+)\)/g, '<a href="$2" rel="noopener">$1</a>');
    out = out.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/\+\+(.+?)\+\+/g, "<u>$1</u>");
    out = out.replace(/==(.+?)==/g, "<mark>$1</mark>");
    out = out.replace(/(^|[^\w*])\*(?!\s)(.+?)\*(?![\w*])/g, "$1<em>$2</em>");
    out = out.replace(/(^|[^\w_])_(?!\s)(.+?)_(?![\w_])/g, "$1<em>$2</em>");
    out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
    return out;
  }
  function md(src) {
    var out = [], para = [], list = null;
    function flush() { if (para.length) { out.push("<p>" + para.map(inline).join("<br>") + "</p>"); para = []; } }
    (src || "").replace(/\r\n/g, "\n").split("\n").forEach(function (line) {
      var ul = line.match(/^\s*[-*]\s+(.*)/), ol = line.match(/^\s*\d+[.)]\s+(.*)/), h;
      if (ul || ol) {
        flush();
        var kind = ul ? "ul" : "ol";
        if (list !== kind) { if (list) out.push("</" + list + ">"); out.push("<" + kind + ">"); list = kind; }
        out.push("<li>" + inline((ul || ol)[1]) + "</li>");
        return;
      }
      if (list) { out.push("</" + list + ">"); list = null; }
      if ((h = line.match(/^(#{1,3})\s+(.*)/))) { flush(); var n = h[1].length + 3; out.push("<h" + n + ">" + inline(h[2]) + "</h" + n + ">"); }
      else if (line.trim() === "---" || line.trim() === "***") { flush(); out.push("<hr>"); }
      else if (line.trim()) para.push(line.trim());
      else flush();
    });
    flush();
    if (list) out.push("</" + list + ">");
    return out.join("");
  }

  var dirty = false;
  var form = document.querySelector("[data-rb-form]");
  if (form) {
    form.addEventListener("input", function () { dirty = true; });
    form.addEventListener("change", function () { dirty = true; });
    form.addEventListener("submit", function () { dirty = false; });
    window.addEventListener("beforeunload", function (e) {
      if (dirty) { e.preventDefault(); e.returnValue = ""; }
    });
  }

  // ---------- Markdown editors ----------
  document.querySelectorAll("[data-rb-md]").forEach(function (box) {
    var area = box.querySelector("textarea"), prev = box.querySelector("[data-preview]");
    function render() {
      var h = md(area.value);
      prev.innerHTML = h || '<p class="muted">Preview shows here.</p>';
    }
    area.addEventListener("input", render);
    render();
    function wrap(marker) {
      var a = area.selectionStart, b = area.selectionEnd, v = area.value, sel = v.slice(a, b) || "text";
      area.value = v.slice(0, a) + marker + sel + marker + v.slice(b);
      area.focus();
      area.setSelectionRange(a + marker.length, a + marker.length + sel.length);
      render(); dirty = true;
    }
    function prefix(p) {
      var a = area.selectionStart, b = area.selectionEnd, v = area.value;
      var start = v.lastIndexOf("\n", a - 1) + 1;
      var block = v.slice(start, b).split("\n").map(function (l) { return p + l; }).join("\n");
      area.value = v.slice(0, start) + block + v.slice(b);
      area.focus(); render(); dirty = true;
    }
    box.querySelectorAll("[data-wrap]").forEach(function (btn) {
      btn.addEventListener("click", function () { wrap(btn.getAttribute("data-wrap")); });
    });
    box.querySelectorAll("[data-line]").forEach(function (btn) {
      btn.addEventListener("click", function () { prefix(btn.getAttribute("data-line")); });
    });
    var link = box.querySelector("[data-link]");
    if (link) link.addEventListener("click", function () {
      var url = window.prompt("Link address (https://…)");
      if (!url || !/^https?:\/\//.test(url)) return;
      var a = area.selectionStart, b = area.selectionEnd, v = area.value, sel = v.slice(a, b) || "link";
      area.value = v.slice(0, a) + "[" + sel + "](" + url + ")" + v.slice(b);
      render(); dirty = true;
    });

    // ---------- follow-up timeline ----------
    var url = box.getAttribute("data-timeline");
    var panel = box.querySelector("[data-tl]");
    if (!url || !panel) return;
    var list = panel.querySelector("[data-tl-list]"), all = panel.querySelector("[data-tl-all]");
    var items = [];
    function load() {
      list.innerHTML = '<p class="caption muted">Loading…</p>';
      fetch(url + (all.checked ? "?all=1" : ""), { credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (data) {
          items = data.items || [];
          if (!items.length) {
            list.innerHTML = '<p class="caption muted">No follow-up entries ' + (all.checked ? "on this ticket." : "in " + esc(data.period) + ". Tick “All dates” to see older ones.") + "</p>";
            return;
          }
          list.innerHTML = items.map(function (it, i) {
            return '<label class="rb-tl-item"><input type="checkbox" value="' + i + '"><span><span class="caption muted">' + esc(it.at) + " · " + esc(it.by) + "</span><br>" + esc(it.text) + "</span></label>";
          }).join("");
        })
        .catch(function () { list.innerHTML = '<p class="caption rb-warn">Could not load the timeline. Try again.</p>'; });
    }
    function insert(chosen) {
      if (!chosen.length) return;
      var text = chosen.map(function (it) { return "**[" + it.day + "]** " + it.text.replace(/\s*\n\s*/g, " "); }).join("\n");
      area.value = area.value.trim() ? area.value.replace(/\s+$/, "") + "\n" + text : text;
      render(); dirty = true;
      panel.hidden = true;
    }
    box.querySelector("[data-fetch]").addEventListener("click", function () {
      panel.hidden = !panel.hidden;
      if (!panel.hidden) load();
    });
    all.addEventListener("change", load);
    panel.querySelector("[data-tl-close]").addEventListener("click", function () { panel.hidden = true; });
    panel.querySelector("[data-tl-insert]").addEventListener("click", function () {
      insert(Array.prototype.filter.call(list.querySelectorAll("input:checked"), function () { return true; })
        .map(function (c) { return items[+c.value]; }));
    });
    panel.querySelector("[data-tl-insert-all]").addEventListener("click", function () { insert(items.slice()); });
  });

  // ---------- "use data" buttons ----------
  document.querySelectorAll("[data-reset]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var input = btn.parentNode.querySelector("input");
      input.value = input.getAttribute("data-orig");
      btn.parentNode.classList.remove("is-edited");
      btn.remove();
      dirty = true;
    });
  });
  document.querySelectorAll(".rb-in input").forEach(function (input) {
    input.addEventListener("input", function () {
      input.parentNode.classList.toggle("is-edited", input.value !== input.getAttribute("data-orig"));
    });
  });

  // ---------- row order ----------
  document.querySelectorAll(".rb-table-card").forEach(function (card) {
    var body = card.querySelector("[data-rows]"), order = card.querySelector("[data-order]");
    if (!body || !order) return;
    function sync() {
      order.value = Array.prototype.map.call(body.querySelectorAll("[data-row]"), function (tr) { return tr.getAttribute("data-row"); }).join(",");
      dirty = true;
    }
    body.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-up], [data-down]");
      if (!btn) return;
      var tr = btn.closest("[data-row]");
      if (btn.hasAttribute("data-up") && tr.previousElementSibling) body.insertBefore(tr, tr.previousElementSibling);
      else if (btn.hasAttribute("data-down") && tr.nextElementSibling) body.insertBefore(tr.nextElementSibling, tr);
      sync();
    });
  });

  document.querySelectorAll("[data-confirm-click]").forEach(function (btn) {
    btn.addEventListener("click", function (e) {
      if (!window.confirm(btn.getAttribute("data-confirm-click"))) e.preventDefault();
      else dirty = false;
    });
  });

  // ---------- new report ----------
  var kinds = document.querySelectorAll("[data-rb-kind]");
  function showKind() {
    var k = (document.querySelector("[data-rb-kind]:checked") || {}).value;
    document.querySelectorAll("[data-rb-for]").forEach(function (el) {
      el.hidden = el.getAttribute("data-rb-for") !== k;
      el.querySelectorAll("input").forEach(function (i) { i.disabled = el.hidden; });
    });
  }
  kinds.forEach(function (r) { r.addEventListener("change", showKind); });
  if (kinds.length) showKind();

  // ---------- section settings ----------
  var reload = document.querySelector("[data-rb-reload]");
  if (reload) reload.addEventListener("change", function () {
    window.location.search = "?parent_id=" + encodeURIComponent(reload.value);
  });
  // incidents: changing a start or end time sets the duration at once (totals follow on save)
  var MON = {jan: 0, feb: 1, mar: 2, apr: 3, may: 4, jun: 5, jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11};
  function parseWhen(t) {
    var m = /^\s*(\d{1,2}) ([A-Za-z]{3})[a-z]* (\d{4}),? ?(?:(\d{1,2}):(\d{2}) ?(AM|PM|am|pm)?)?\s*$/.exec(t || "");
    if (m && MON[m[2].toLowerCase()] !== undefined) {
      var h = m[4] ? parseInt(m[4], 10) : 0;
      if (m[6]) { h = h % 12 + (/pm/i.test(m[6]) ? 12 : 0); }
      return Date.UTC(+m[3], MON[m[2].toLowerCase()], +m[1], h, m[5] ? +m[5] : 0);
    }
    m = /^\s*(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(t || "");
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) : null;
  }
  document.querySelectorAll("[data-calc-dur]").forEach(function (box) {
    var si = box.getAttribute("data-calc-start"), ei = box.getAttribute("data-calc-end"),
        di = box.getAttribute("data-calc-dur");
    box.addEventListener("input", function (e) {
      var name = e.target.name || "";
      var m = /^t_incidents_r(\d+)_c(\d+)$/.exec(name);
      if (!m || (m[2] !== si && m[2] !== ei)) return;
      var pre = "t_incidents_r" + m[1] + "_c";
      var a = parseWhen(box.querySelector('[name="' + pre + si + '"]').value),
          b = parseWhen(box.querySelector('[name="' + pre + ei + '"]').value),
          d = box.querySelector('[name="' + pre + di + '"]');
      if (a !== null && b !== null && b >= a && d) {
        d.value = String(Math.round((b - a) / 60000));
        d.dispatchEvent(new Event("change", {bubbles: true}));
      }
    });
  });
  // find tickets: tick / untick every result
  document.querySelectorAll("[data-pick-all]").forEach(function (all) {
    all.addEventListener("change", function () {
      document.querySelectorAll('input[name="pick"]:not(:disabled)').forEach(function (x) { x.checked = all.checked; });
    });
  });
  // query builder: conditions appear one at a time
  document.querySelectorAll("[data-add-cond]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var box = btn.parentNode;
      var next = box.querySelector("[data-cond][hidden]");
      if (next) { next.hidden = false; var sel = next.querySelector("select"); if (sel) sel.focus(); }
      if (!box.querySelector("[data-cond][hidden]")) btn.hidden = true;
    });
  });
  // status grid: the dot next to a status follows the choice (first green, second amber, third red)
  var STATE = ["#1a7f37", "#b7791f", "#c62828"];
  document.querySelectorAll(".rb-state select").forEach(function (sel) {
    sel.addEventListener("change", function () {
      var dot = sel.parentNode.querySelector(".rb-dot");
      if (dot) dot.style.background = STATE[sel.selectedIndex] || "#8592a6";
    });
  });
  // a select that shows the block for its value: data-rb-switch="g" + data-rb-case="g:value"
  document.querySelectorAll("[data-rb-switch]").forEach(function (sel) {
    var g = sel.getAttribute("data-rb-switch");
    var show = function () {
      document.querySelectorAll('[data-rb-case^="' + g + ':"]').forEach(function (el) {
        var on = el.getAttribute("data-rb-case") === g + ":" + sel.value;
        el.hidden = !on;
        el.querySelectorAll("select, input").forEach(function (x) { x.disabled = !on; });
      });
    };
    sel.addEventListener("change", show);
    show();
  });
})();
