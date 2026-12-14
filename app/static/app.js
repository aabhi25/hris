// KJS HRMS - small helpers, no libraries.
(function () {
  "use strict";

  // Every form that changes data carries the session's security token.
  var meta = document.querySelector('meta[name="csrf-token"]');
  if (meta) {
    document.querySelectorAll('form[method="post"], form[method="POST"]').forEach(function (f) {
      if (f.querySelector('input[name="_csrf"]')) return;
      var i = document.createElement("input");
      i.type = "hidden"; i.name = "_csrf"; i.value = meta.content;
      f.appendChild(i);
    });
  }

  // Account menu: close on outside click or Escape.
  document.querySelectorAll("details.usermenu").forEach(function (m) {
    document.addEventListener("click", function (e) { if (m.open && !m.contains(e.target)) m.open = false; });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") m.open = false; });
  });

  // Selects with data-autosubmit submit their form on change (top bar company / month).
  document.querySelectorAll("select[data-autosubmit]").forEach(function (s) {
    s.addEventListener("change", function () { s.form.submit(); });
  });

  // Confirm before destructive actions: <form data-confirm="Are you sure?">
  document.querySelectorAll("form[data-confirm]").forEach(function (f) {
    f.addEventListener("submit", function (e) {
      if (!window.confirm(f.getAttribute("data-confirm"))) e.preventDefault();
    });
  });

  // Tabs: <nav class="tabs"><a data-tab="x"> ... <section class="tabpane" id="tab-x">
  var tabs = document.querySelectorAll(".tabs a[data-tab]");
  function show(name) {
    tabs.forEach(function (a) { a.classList.toggle("on", a.getAttribute("data-tab") === name); });
    document.querySelectorAll(".tabpane").forEach(function (p) { p.classList.toggle("on", p.id === "tab-" + name); });
  }
  tabs.forEach(function (a) {
    a.addEventListener("click", function (e) {
      e.preventDefault();
      var name = a.getAttribute("data-tab");
      show(name);
      var url = new URL(window.location);
      url.searchParams.set("tab", name);
      history.replaceState(null, "", url);
    });
  });

  // Instant table filter: <input data-filter="#tableId">
  document.querySelectorAll("input[data-filter]").forEach(function (inp) {
    var table = document.querySelector(inp.getAttribute("data-filter"));
    if (!table) return;
    inp.addEventListener("input", function () {
      var q = inp.value.trim().toLowerCase();
      table.querySelectorAll("tbody tr").forEach(function (tr) {
        if (tr.classList.contains("group") || tr.classList.contains("total")) return;
        tr.style.display = !q || tr.textContent.toLowerCase().indexOf(q) >= 0 ? "" : "none";
      });
    });
  });

  // Clickable rows: <tr data-href="/x">
  document.querySelectorAll("tr[data-href]").forEach(function (tr) {
    tr.classList.add("click");
    tr.addEventListener("click", function (e) {
      if (e.target.closest("a, button, input, select, form")) return;
      window.location = tr.getAttribute("data-href");
    });
  });

  // Dialogs: <button data-open="dlgId">
  document.querySelectorAll("[data-open]").forEach(function (b) {
    b.addEventListener("click", function () {
      var d = document.getElementById(b.getAttribute("data-open"));
      if (d && d.showModal) d.showModal();
    });
  });
  document.querySelectorAll("dialog [data-close]").forEach(function (b) {
    b.addEventListener("click", function () { b.closest("dialog").close(); });
  });

  // PF / ESI toggles hide the number fields when not applicable.
  document.querySelectorAll("input[data-toggles]").forEach(function (cb) {
    var target = document.getElementById(cb.getAttribute("data-toggles"));
    function sync() { if (target) target.style.opacity = cb.checked ? "1" : ".45"; }
    cb.addEventListener("change", sync);
    sync();
  });

  // Workbook import: upload with progress, then follow the server-side job until it finishes.
  var imp = document.querySelector("form[data-import-progress]");
  if (imp) {
    var box = document.querySelector(".import-progress");
    var title = box.querySelector(".ip-title"), eta = box.querySelector(".ip-eta");
    var fill = box.querySelector(".ip-fill"), detail = box.querySelector(".ip-detail");
    var stages = box.querySelectorAll(".ip-stages li");

    function fmtTime(sec) {
      if (sec == null || !isFinite(sec)) return "estimating time left…";
      sec = Math.max(1, Math.round(sec));
      if (sec < 60) return "about " + sec + " second" + (sec === 1 ? "" : "s") + " left";
      var m = Math.round(sec / 60);
      return "about " + m + " minute" + (m === 1 ? "" : "s") + " left";
    }
    function mb(b) { return (b / 1048576).toFixed(1) + " MB"; }
    function stage(name) {
      var reached = false;
      stages.forEach(function (li) {
        var s = li.getAttribute("data-stage");
        if (s === name) { li.className = "active"; reached = true; }
        else li.className = reached ? "" : "done";
      });
    }
    // Overall bar: upload is the first 40%, the import the remaining 60%.
    function setBar(f) { fill.style.width = Math.round(Math.max(0, Math.min(1, f)) * 100) + "%"; }
    function fail(msg) {
      box.classList.add("error");
      title.textContent = "The import did not finish";
      eta.textContent = "";
      detail.textContent = msg || "Something went wrong.";
      imp.querySelector("button").disabled = false;
    }

    function poll(url) {
      fetch(url, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (s) {
        if (s.state === "running") {
          stage("import");
          title.textContent = "Importing: " + s.step;
          setBar(0.4 + 0.6 * s.fraction);
          eta.textContent = fmtTime(s.eta);
          detail.textContent = Math.round(s.fraction * 100) + "% of the import done · " + s.elapsed + " s so far";
          setTimeout(function () { poll(url); }, 600);
        } else if (s.state === "done") {
          stage("done");
          box.classList.add("done");
          setBar(1);
          title.textContent = "Import complete";
          eta.textContent = "";
          detail.textContent = "Finished in " + s.elapsed + " seconds. Opening the summary…";
          setTimeout(function () { window.location = s.done_url; }, 700);
        } else {
          fail(s.error);
        }
      }).catch(function () { setTimeout(function () { poll(url); }, 2000); });
    }

    var running = imp.getAttribute("data-running");
    if (running) {
      box.classList.remove("hidden");
      poll(imp.getAttribute("data-status-base").replace("JOB", running));
    }

    imp.addEventListener("submit", function (e) {
      if (!window.XMLHttpRequest || !window.FormData) return;   // plain form post still works
      e.preventDefault();
      var file = imp.querySelector('input[type="file"]').files[0];
      if (!file) return;
      imp.querySelector("button").disabled = true;
      box.classList.remove("hidden", "error", "done");
      stage("upload");
      title.textContent = "Uploading the workbook…";
      setBar(0);
      var started = Date.now();
      var xhr = new XMLHttpRequest();
      xhr.open("POST", imp.getAttribute("action") || window.location.pathname);
      xhr.setRequestHeader("X-Requested-With", "fetch");
      xhr.upload.onprogress = function (ev) {
        if (!ev.lengthComputable) return;
        var f = ev.loaded / ev.total, secs = (Date.now() - started) / 1000;
        var rate = ev.loaded / Math.max(secs, 0.001);
        setBar(0.4 * f);
        eta.textContent = secs > 0.5 && f < 1 ? fmtTime((ev.total - ev.loaded) / rate) : (f >= 1 ? "" : "estimating time left…");
        detail.textContent = mb(ev.loaded) + " of " + mb(ev.total) + " uploaded (" + Math.round(f * 100) + "%)";
        if (f >= 1) { title.textContent = "Upload complete, starting the import…"; }
      };
      xhr.onload = function () {
        var data = {};
        try { data = JSON.parse(xhr.responseText); } catch (err) { /* not JSON */ }
        if (xhr.status === 200 && data.status_url) {
          stage("import");
          setBar(0.4);
          poll(data.status_url);
        } else {
          fail(data.error || ("The server answered with an error (" + xhr.status + ")."));
        }
      };
      xhr.onerror = function () { fail("The upload was interrupted. Check the internet connection and try again."); };
      xhr.send(new FormData(imp));
    });
  }

  // Download pop-ups: remember the ticked heads per page; select all / clear.
  document.querySelectorAll("form[data-heads]").forEach(function (f) {
    var key = "kjs-heads-" + f.getAttribute("data-heads");
    var boxes = f.querySelectorAll('input[name="h"]');
    try {
      var saved = JSON.parse(localStorage.getItem(key) || "null");
      if (saved && saved.length) boxes.forEach(function (b) { b.checked = saved.indexOf(b.value) >= 0; });
    } catch (e) { /* storage unavailable: keep the defaults */ }
    function save() {
      try {
        localStorage.setItem(key, JSON.stringify(Array.prototype.filter.call(boxes, function (b) { return b.checked; })
          .map(function (b) { return b.value; })));
      } catch (e) { /* ignore */ }
    }
    boxes.forEach(function (b) { b.addEventListener("change", save); });
    var all = f.querySelector("[data-heads-all]"), none = f.querySelector("[data-heads-none]");
    if (all) all.addEventListener("click", function () { boxes.forEach(function (b) { b.checked = true; }); save(); });
    if (none) none.addEventListener("click", function () { boxes.forEach(function (b) { b.checked = false; }); save(); });
    f.addEventListener("submit", function () { setTimeout(function () { var d = f.closest("dialog"); if (d) d.close(); }, 50); });
  });

  // Pick rows: <input type="checkbox" data-check-all="wid"> ticks every shown box named "wid" in its form;
  // <span data-count="wid"> shows how many are ticked. Rows hidden by the search box are left out when sending.
  document.querySelectorAll("input[data-check-all]").forEach(function (all) {
    var name = all.getAttribute("data-check-all"), form = all.form;
    if (!form) return;
    function shown() {
      return Array.prototype.filter.call(form.querySelectorAll('input[name="' + name + '"]'), function (c) {
        var tr = c.closest("tr");
        return !tr || tr.style.display !== "none";
      });
    }
    function count() {
      var boxes = shown(), n = boxes.filter(function (c) { return c.checked; }).length;
      form.querySelectorAll('[data-count="' + name + '"]').forEach(function (s) { s.textContent = n; });
      var sum = boxes.reduce(function (t, c) { return t + (c.checked ? parseFloat(c.getAttribute("data-amount") || 0) : 0); }, 0);
      form.querySelectorAll('[data-sum="' + name + '"]').forEach(function (s) {
        s.textContent = sum.toLocaleString("en-IN", { maximumFractionDigits: 0 });
      });
      form.querySelectorAll("button:not([type=button])").forEach(function (b) { b.disabled = n === 0; });
      all.checked = n > 0 && n === boxes.length;
      all.indeterminate = n > 0 && n < boxes.length;
    }
    all.addEventListener("change", function () {
      shown().forEach(function (c) { c.checked = all.checked; });
      count();
    });
    form.addEventListener("change", function (e) { if (e.target !== all) count(); });
    document.querySelectorAll("input[data-filter]").forEach(function (inp) {
      inp.addEventListener("input", function () { setTimeout(count, 0); });
    });
    form.addEventListener("submit", function () {
      var hidden = Array.prototype.filter.call(form.querySelectorAll('input[name="' + name + '"]'), function (c) {
        return shown().indexOf(c) < 0;
      });
      hidden.forEach(function (c) { c.disabled = true; });
      setTimeout(function () { hidden.forEach(function (c) { c.disabled = false; }); }, 100);
    });
    count();
  });
  // Save one field of a worker as soon as it changes: <select|input data-save="/url" data-field="name">.
  // Photo upload straight from a list: <input type="file" data-photo-upload="/url"> inside a [data-photo-cell].
  function post(url, body) {
    return fetch(url, { method: "POST", body: body, credentials: "same-origin",
                        headers: { "X-Requested-With": "fetch", "X-CSRF-Token": meta ? meta.content : "" } })
      .then(function (r) {
        return r.json().catch(function () { return { ok: false, error: "Could not save (" + r.status + ")." }; });
      })
      .catch(function () { return { ok: false, error: "Could not reach the server. Try again." }; });
  }
  function mark(el, ok, msg) {
    el.classList.remove("saved", "save-err");
    void el.offsetWidth;
    el.classList.add(ok ? "saved" : "save-err");
    el.title = msg || "";
    if (ok) setTimeout(function () { el.classList.remove("saved"); }, 1600);
  }
  document.querySelectorAll("[data-save]").forEach(function (el) {
    var last = el.value;
    function save() {
      if (el.value === last || el.disabled) return;          // unchanged, or already saving
      var fd = new FormData();
      fd.append(el.getAttribute("data-field"), el.value);
      el.disabled = true;
      post(el.getAttribute("data-save"), fd).then(function (res) {
        el.disabled = false;
        if (res.ok) {
          var v = res[el.getAttribute("data-field")];
          if (typeof v === "string") el.value = v;
          last = el.value;
          mark(el, true, "Saved");
        } else {
          mark(el, false, res.error);
          if (window.alert) alert(res.error);
          el.focus();
        }
      });
    }
    el.addEventListener("change", save);
    el.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); save(); }     // never submit the surrounding form
    });
  });
  document.querySelectorAll("input[data-photo-upload]").forEach(function (inp) {
    inp.addEventListener("change", function () {
      if (!inp.files.length) return;
      var cell = inp.closest("[data-photo-cell]"), label = inp.closest("label");
      var fd = new FormData();
      fd.append("file", inp.files[0]);
      label.classList.add("disabled");
      post(inp.getAttribute("data-photo-upload"), fd).then(function (res) {
        label.classList.remove("disabled");
        inp.value = "";
        if (!res.ok) { alert(res.error); return; }
        var img = cell.querySelector("img.idthumb");
        if (!img) { img = document.createElement("img"); img.className = "idthumb"; img.alt = "Photo"; cell.insertBefore(img, cell.firstChild); }
        img.src = res.thumb;
        label.classList.add("ghost");
        label.title = "Replace the photo";
        label.childNodes.forEach(function (n) { if (n !== inp) label.removeChild(n); });
        label.insertBefore(document.createTextNode("Change"), inp);
        mark(img, true, "Photo saved");
      });
    });
  });
  // "Next number" links: <a data-fill="#input" data-value="...">
  document.querySelectorAll("a[data-fill]").forEach(function (a) {
    a.addEventListener("click", function (e) {
      e.preventDefault();
      var t = document.querySelector(a.getAttribute("data-fill"));
      if (t) { t.value = a.getAttribute("data-value"); t.dispatchEvent(new Event("input", { bubbles: true })); }
    });
  });

  // Bill made by hand: client details, line items, live totals.
  var ob = document.getElementById("obill");
  if (ob) {
    var tbody = ob.querySelector("#blines tbody"), ourState = (ob.getAttribute("data-our-state") || "").replace(/^0+/, "");
    var sel = ob.querySelector("#cl"), clients = {};
    try { JSON.parse(sel.getAttribute("data-clients") || "[]").forEach(function (c) { clients[c.id] = c; }); } catch (e) { /* none */ }
    function n(v) { v = String(v || "").replace(/[,₹\s]/g, ""); return v === "" || isNaN(+v) ? null : +v; }
    function r2(x) { return Math.round((x + (x >= 0 ? 1 : -1) * 1e-9) * 100) / 100; }
    function money(x, d) {
      return x.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
    }
    function theirState() {
      var s = (ob.querySelector("#bs").value || "").trim().replace(/^0+/, "");
      var g = (ob.querySelector("#bg").value || "").trim();
      if (!s && /^\d{2}/.test(g)) s = g.slice(0, 2).replace(/^0+/, "");
      return s;
    }
    function recalc() {
      var taxable = 0;
      tbody.querySelectorAll("tr").forEach(function (tr, i) {
        tr.querySelector(".n").textContent = i + 1;
        var q = n(tr.querySelector("[name=l_qty]").value), r = n(tr.querySelector("[name=l_rate]").value);
        var amt = tr.querySelector("[name=l_amount]");
        if (q !== null && r !== null) { amt.value = r2(q * r).toFixed(2); amt.readOnly = true; } else { amt.readOnly = false; }
        taxable += n(amt.value) || 0;
      });
      taxable = r2(taxable);
      var rate = n(ob.querySelector("#gr").value) || 0, st = theirState(), intra = !st || st === ourState;
      var cgst = intra ? r2(taxable * rate / 2) : 0, igst = intra ? 0 : r2(taxable * rate);
      var total = Math.round(taxable + 2 * cgst + igst);
      ob.querySelector("#t-taxable").textContent = money(taxable, 2);
      ob.querySelector("#t-cgst").textContent = money(cgst, 2);
      ob.querySelector("#t-sgst").textContent = money(cgst, 2);
      ob.querySelector("#t-igst").textContent = money(igst, 2);
      ob.querySelector("#t-total").textContent = money(total, 0);
      ob.querySelectorAll(".t-intra").forEach(function (r) { r.style.display = intra ? "" : "none"; });
      ob.querySelectorAll(".t-inter").forEach(function (r) { r.style.display = intra ? "none" : ""; });
      ob.querySelector("#taxkind").textContent = !st ? "No state given: CGST + SGST (within the state)."
        : intra ? "Same state as yours: CGST + SGST." : "Other state: IGST.";
    }
    function blankRow() {
      var tr = tbody.querySelector("tr").cloneNode(true);
      tr.querySelectorAll("input").forEach(function (i) { i.value = ""; i.readOnly = false; });
      return tr;
    }
    ob.querySelector("#addline").addEventListener("click", function () {
      var tr = blankRow(); tbody.appendChild(tr); tr.querySelector("[name=l_desc]").focus(); recalc();
    });
    tbody.addEventListener("click", function (e) {
      var b = e.target.closest("[data-remove-line]");
      if (!b) return;
      var tr = b.closest("tr");
      if (tbody.querySelectorAll("tr").length > 1) tr.remove();
      else tr.querySelectorAll("input").forEach(function (i) { i.value = ""; });
      recalc();
    });
    ob.querySelector("#bg").addEventListener("input", function () {
      var g = this.value.trim();
      if (/^\d{2}/.test(g)) ob.querySelector("#bs").value = g.slice(0, 2);   // GSTIN starts with the state code
    });
    ob.addEventListener("input", recalc);
    ob.addEventListener("change", recalc);
    sel.addEventListener("change", function () {
      var c = clients[sel.value];
      if (!c) return;
      ob.querySelector("#bn").value = c.bill_to_name || c.name || "";
      ob.querySelector("#ba").value = [c.bill_to_line1, c.bill_to_line2, c.bill_to_line3].filter(Boolean).join("\n");
      ob.querySelector("#bg").value = c.gstin || "";
      ob.querySelector("#bs").value = c.state_code == null ? "" : String(c.state_code);
      var po = ob.querySelector("[name=po_no]");
      if (!po.value && c.default_po) po.value = c.default_po;
      recalc();
    });
    recalc();
  }
  // Show parts of a form for the chosen radio: <div data-when="value"> next to <input type=radio name=source>.
  document.querySelectorAll("form").forEach(function (form) {
    var parts = form.querySelectorAll("[data-when]"), radios = form.querySelectorAll("input[type=radio][name=source]");
    if (!parts.length || !radios.length) return;
    function sync() {
      var v = (form.querySelector("input[type=radio][name=source]:checked") || {}).value;
      parts.forEach(function (p) { p.style.display = p.getAttribute("data-when") === v ? "" : "none"; });
    }
    radios.forEach(function (r) { r.addEventListener("change", sync); });
    sync();
  });

  // Bonus register: show or hide the monthly day columns (remembered).
  var sm = document.getElementById("showmonths"), bt = document.getElementById("bt");
  if (sm && bt) {
    try { if (localStorage.getItem("bonusMonths") === "0") sm.checked = false; } catch (e) { /* no storage */ }
    function syncMonths() {
      bt.classList.toggle("months-on", sm.checked);
      try { localStorage.setItem("bonusMonths", sm.checked ? "1" : "0"); } catch (e) { /* no storage */ }
    }
    sm.addEventListener("change", syncMonths);
    syncMonths();
  }
})();
