// Editable list of rows in a form (no framework, no dependencies).
//
// A widget marks itself `data-tap-rows="<field name>"` and draws: a hidden presence marker
// (`data-tap-rows-marker`), a tbody of rows (`data-tap-rows-body`, each `data-tap-rows-row`), a
// `<template data-tap-rows-template>` holding one empty row whose inputs carry
// `data-tap-rows-field="<property>"` and no name, an Add button (`data-tap-rows-add`) and a Remove
// button per row (`data-tap-rows-remove`). Adding clones the template and names each input
// `<field name>__<row>__<property>`, the row number taken from `data-tap-rows-next`, which only
// grows, so a removed row's number is never reused within the page. Adding or removing a row sets
// the marker, so a list emptied on purpose is posted as empty rather than as unset.
//
// Listeners are delegated from the document, so widgets swapped in by HTMX need no setup.
// The first user is tap_cares's run-configuration form (req-tap-cares-runconfig-web-7).
(function () {
  "use strict";

  function widgetOf(el) {
    return el.closest("[data-tap-rows]");
  }

  function markSet(widget) {
    var marker = widget.querySelector("[data-tap-rows-marker]");
    if (marker) {
      marker.value = "1";
    }
  }

  function addRow(widget) {
    var template = widget.querySelector("template[data-tap-rows-template]");
    var body = widget.querySelector("[data-tap-rows-body]");
    if (!template || !body) {
      return;
    }
    var name = widget.getAttribute("data-tap-rows");
    var next = Number.parseInt(widget.getAttribute("data-tap-rows-next") || "0", 10);
    if (Number.isNaN(next) || next < 0) {
      next = 0;
    }
    var row = template.content.firstElementChild.cloneNode(true);
    row.querySelectorAll("[data-tap-rows-field]").forEach(function (input) {
      input.name = name + "__" + next + "__" + input.getAttribute("data-tap-rows-field");
    });
    body.appendChild(row);
    widget.setAttribute("data-tap-rows-next", String(next + 1));
    markSet(widget);
    var first = row.querySelector("input, select");
    if (first) {
      first.focus();
    }
  }

  document.addEventListener("click", function (e) {
    var add = e.target.closest("[data-tap-rows-add]");
    if (add && widgetOf(add)) {
      e.preventDefault();
      addRow(widgetOf(add));
      return;
    }
    var remove = e.target.closest("[data-tap-rows-remove]");
    if (remove && widgetOf(remove)) {
      e.preventDefault();
      var widget = widgetOf(remove);
      var row = remove.closest("[data-tap-rows-row]");
      if (row) {
        row.remove();
      }
      markSet(widget);
    }
  });
})();
