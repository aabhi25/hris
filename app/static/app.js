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
})();
