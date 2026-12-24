/* Ticket reports: ticket lookup, template filter, dialogs, pasted screenshots, field order. */
(function () {
  "use strict";

  // ---------- new report: templates of the chosen ticket type, ticket lookup ----------
  var nf = document.querySelector("[data-tr-new]");
  if (nf) {
    var type = nf.querySelector("[data-tr-type]"), tpl = nf.querySelector("[data-tr-tpl]");
    var ticket = nf.querySelector("[data-tr-ticket]"), found = nf.querySelector("[data-tr-found]");
    var filter = function () {
      Array.prototype.forEach.call(tpl.options, function (o) {
        if (!o.value) return;
        o.hidden = o.disabled = o.getAttribute("data-parent") !== type.value;
        if (o.hidden && o.selected) tpl.value = "";
      });
    };
    var timer = null;
    var look = function () {
      clearTimeout(timer);
      found.textContent = "";
      if (!type.value || ticket.value.trim().length < 2) return;
      timer = setTimeout(function () {
        var url = nf.getAttribute("data-lookup") + "?parent_id=" + encodeURIComponent(type.value) + "&q=" + encodeURIComponent(ticket.value.trim());
        fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } }).then(function (r) { return r.json(); }).then(function (d) {
          found.textContent = d.found ? (d.number + (d.title ? " · " + d.title : "") + (d.has_report ? " · already has a report: it opens" : "")) : "No ticket of this type with that number or ID.";
        }).catch(function () {});
      }, 350);
    };
    type.addEventListener("change", function () { filter(); look(); });
    ticket.addEventListener("input", look);
    filter();
  }

  // ---------- dialogs ----------
  document.querySelectorAll("[data-open-dialog]").forEach(function (b) {
    b.addEventListener("click", function () {
      var d = document.getElementById(b.getAttribute("data-open-dialog"));
      if (d && d.showModal) d.showModal();
    });
  });
  document.querySelectorAll("[data-close-dialog]").forEach(function (b) {
    b.addEventListener("click", function () { var d = b.closest("dialog"); if (d) d.close(); });
  });
  document.querySelectorAll("form[data-close-on-submit]").forEach(function (f) {
    f.addEventListener("submit", function () { var d = f.closest("dialog"); if (d) setTimeout(function () { d.close(); }, 50); });
  });

  // ---------- section editor ----------
  var form = document.querySelector("[data-tr-form]");
  if (!form) return;
  var send = form.querySelector("[data-upload-submit]");
  var submit = function () { if (form.requestSubmit) form.requestSubmit(send); else send.click(); };
  var imgInput = form.querySelector("[data-image-input]");
  var zone = form.querySelector("[data-paste-zone]"), msg = form.querySelector("[data-paste-msg]");
  var addImages = function (files) {
    var imgs = Array.prototype.filter.call(files || [], function (f) { return /^image\//.test(f.type); });
    if (!imgs.length) { if (msg) msg.textContent = "No image found on the clipboard."; return false; }
    var dt = new DataTransfer();
    imgs.forEach(function (f, i) {
      var name = f.name && f.name !== "image.png" ? f.name : "screenshot-" + (i + 1) + ".png";
      dt.items.add(new File([f], name, { type: f.type }));
    });
    imgInput.files = dt.files;
    if (msg) msg.textContent = "Adding " + imgs.length + " image" + (imgs.length === 1 ? "" : "s") + "…";
    submit();
    return true;
  };
  if (imgInput) imgInput.addEventListener("change", function () { if (imgInput.files.length) submit(); });
  form.querySelectorAll("[data-auto-submit]").forEach(function (i) {
    i.addEventListener("change", function () { if (i.files.length) submit(); });
  });
  if (zone) {
    zone.addEventListener("click", function (e) { if (e.target === zone) zone.focus(); });
    zone.addEventListener("dragover", function (e) { e.preventDefault(); zone.classList.add("over"); });
    zone.addEventListener("dragleave", function () { zone.classList.remove("over"); });
    zone.addEventListener("drop", function (e) { e.preventDefault(); zone.classList.remove("over"); addImages(e.dataTransfer.files); });
  }
  // paste: anywhere on the page except while typing in a text box
  document.addEventListener("paste", function (e) {
    var t = e.target, typing = t && (t.tagName === "TEXTAREA" || (t.tagName === "INPUT" && /text|search|url|number/.test(t.type || "text")));
    var files = e.clipboardData && e.clipboardData.files;
    if (!files || !files.length) return;
    if (typing && t !== zone) {
      var hasImg = Array.prototype.some.call(files, function (f) { return /^image\//.test(f.type); });
      if (!hasImg) return;
    }
    if (addImages(files)) e.preventDefault();
  });

  // fields: search, order of ticked fields
  var search = form.querySelector("[data-field-search]");
  if (search) search.addEventListener("input", function () {
    var q = search.value.trim().toLowerCase();
    form.querySelectorAll("[data-field-label]").forEach(function (l) { l.hidden = q && l.getAttribute("data-field-label").indexOf(q) < 0; });
  });
  var order = form.querySelector("[data-fields-order]"), list = form.querySelector("[data-order-list]"), box = form.querySelector("[data-order-box]");
  var sync = function () {
    var keys = Array.prototype.map.call(list.children, function (li) { return li.getAttribute("data-key"); });
    order.value = keys.join(",");
    box.hidden = !keys.length;
  };
  var chip = function (key, label) {
    var li = document.createElement("li");
    li.setAttribute("data-key", key);
    var s = document.createElement("span"); s.textContent = label; li.appendChild(s);
    [["↑", "data-chip-up", "up"], ["↓", "data-chip-down", "down"]].forEach(function (b) {
      var btn = document.createElement("button");
      btn.type = "button"; btn.className = "rb-mv"; btn.textContent = b[0]; btn.setAttribute(b[1], "");
      btn.setAttribute("aria-label", "Move " + label + " " + b[2]);
      li.appendChild(btn);
    });
    return li;
  };
  if (list) {
    form.querySelectorAll('input[name="fields"]').forEach(function (cb) {
      cb.addEventListener("change", function () {
        cb.closest("label").classList.toggle("on", cb.checked);
        var li = list.querySelector('[data-key="' + cb.value + '"]');
        if (cb.checked && !li) list.appendChild(chip(cb.value, cb.getAttribute("data-label")));
        if (!cb.checked && li) li.remove();
        var cols = form.querySelector('[data-cols-for="' + cb.value + '"]');
        if (cols) cols.hidden = !cb.checked;
        sync();
      });
    });
    list.addEventListener("click", function (e) {
      var b = e.target.closest("button"); if (!b) return;
      var li = b.closest("li");
      if (b.hasAttribute("data-chip-up") && li.previousElementSibling) list.insertBefore(li, li.previousElementSibling);
      if (b.hasAttribute("data-chip-down") && li.nextElementSibling) list.insertBefore(li.nextElementSibling, li);
      sync();
      form.dispatchEvent(new Event("change"));
    });
  }

  // columns of a table field or CSV table: ticked ones are sent in the order they stand here
  form.querySelectorAll("[data-tr-cols]").forEach(function (box) {
    var warn = box.querySelector("[data-col-msg]");
    box.addEventListener("change", function (e) {
      var none = !box.querySelector("input[type=checkbox]:checked");
      if (none) e.target.checked = true;
      warn.textContent = none ? "A table needs at least one column." : "";
      e.target.closest("li").classList.toggle("off", !e.target.checked);
    });
    box.addEventListener("click", function (e) {
      var b = e.target.closest("button"); if (!b) return;
      var li = b.closest("li"), up = b.hasAttribute("data-chip-up"), other = up ? li.previousElementSibling : li.nextElementSibling;
      if (!other) return;
      li.parentNode.insertBefore(up ? li : other, up ? other : li);
      b.focus();
      form.dispatchEvent(new Event("change"));
    });
  });
})();
