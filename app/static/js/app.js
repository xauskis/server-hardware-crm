/* Табличные формы позиций: добавление строк, подбор номенклатуры, итоги.
   Ванильный JS без сборки — приложение должно работать офлайн. */

(function () {
  "use strict";

  var PRODUCTS = window.PRODUCTS || [];
  var byKey = {};
  PRODUCTS.forEach(function (p) { byKey[p.key] = p; });

  function money(value) {
    var sign = value < 0 ? "-" : "";
    var parts = Math.abs(value).toFixed(2).split(".");
    return sign + parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, " ") + "," + parts[1];
  }

  function num(input) {
    if (!input) return 0;
    var raw = String(input.value).replace(/\s/g, "").replace(",", ".");
    var value = parseFloat(raw);
    return isNaN(value) ? 0 : value;
  }

  /* ------------------------------------------------------ подбор товара */

  function applyPick(row) {
    var pick = row.querySelector(".pick");
    var hidden = row.querySelector(".pick-id");
    if (!pick || !hidden) return;

    var product = byKey[pick.value];
    if (!product) {
      // Пустое поле — это просто незаполненная строка, а не ошибка.
      hidden.value = "";
      pick.classList.toggle("bad", pick.value.trim() !== "");
      return;
    }

    pick.classList.remove("bad");
    hidden.value = product.id;

    var price = row.querySelector(".f-price");
    if (price && !price.dataset.touched && num(price) === 0 && product.price) {
      price.value = product.price;
    }
    var unit = row.querySelector(".f-unit");
    if (unit) unit.textContent = product.unit;

    var serials = row.querySelector(".f-serials");
    if (serials) {
      serials.disabled = !product.serial;
      serials.placeholder = product.serial ? "S/N по одному в строке" : "не требуется";
      if (!product.serial) serials.value = "";
    }

    // Компонент сборки: один экземпляр — одна строка, количество фиксируется.
    var single = row.querySelector(".f-serial-one");
    if (single) {
      single.disabled = !product.serial;
      single.required = !!product.serial;
      single.placeholder = product.serial ? "S/N компонента" : "не требуется";
      if (!product.serial) single.value = "";
      var qty = row.querySelector(".f-qty");
      if (qty) {
        qty.readOnly = !!product.serial;
        if (product.serial) qty.value = 1;
      }
    }

    var serialCell = row.querySelector(".serial-hint");
    if (serialCell) serialCell.textContent = product.serial ? "по S/N" : "количественно";
  }

  /* --------------------------------------------------------------- итоги */

  function recalc(table) {
    var total = 0;
    table.querySelectorAll("tbody tr").forEach(function (row) {
      var qty = num(row.querySelector(".f-qty"));
      var price = num(row.querySelector(".f-price"));
      var discount = num(row.querySelector(".f-discount"));
      var line = qty * price * (1 - discount / 100);
      total += line;
      var cell = row.querySelector(".line-total");
      if (cell) cell.textContent = qty && price ? money(line) : "—";
    });

    var out = document.querySelector(table.dataset.total || ".items-total");
    if (out) out.textContent = money(total) + " ₽";
  }

  /* ---------------------------------------------------------- строки */

  function wire(row, table) {
    var pick = row.querySelector(".pick");
    if (pick) {
      pick.addEventListener("change", function () { applyPick(row); recalc(table); });
      pick.addEventListener("input", function () { applyPick(row); });
    }
    row.querySelectorAll(".f-qty, .f-price, .f-discount").forEach(function (input) {
      input.addEventListener("input", function () {
        if (input.classList.contains("f-price")) input.dataset.touched = "1";
        recalc(table);
      });
    });
    var del = row.querySelector(".del");
    if (del) {
      del.addEventListener("click", function () {
        var body = table.querySelector("tbody");
        row.remove();
        if (!body.querySelectorAll("tr").length) addRow(table);
        recalc(table);
      });
    }
    var serials = row.querySelector(".f-serials");
    if (serials) {
      serials.addEventListener("input", function () { checkSerials(row); });
      var qty = row.querySelector(".f-qty");
      if (qty) qty.addEventListener("input", function () { checkSerials(row); });
    }
  }

  function checkSerials(row) {
    var serials = row.querySelector(".f-serials");
    var qty = row.querySelector(".f-qty");
    var hint = row.querySelector(".serial-count");
    if (!serials || !qty || !hint) return;
    if (serials.disabled) { hint.textContent = ""; return; }

    var lines = serials.value.split(/[\n,;\t]+/).filter(function (s) { return s.trim(); });
    var need = num(qty);
    if (!lines.length) { hint.textContent = ""; hint.className = "serial-count sub"; return; }
    hint.textContent = lines.length + " / " + need;
    hint.className = "serial-count sub " + (lines.length === need ? "ok-text" : "err-text");
  }

  function addRow(table) {
    var tpl = document.getElementById(table.dataset.template);
    if (!tpl) return;
    var row = tpl.content.firstElementChild.cloneNode(true);
    table.querySelector("tbody").appendChild(row);
    wire(row, table);
    var pick = row.querySelector(".pick");
    if (pick) pick.focus();
    return row;
  }

  /* ------------------------------------------------------------- запуск */

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("table.items").forEach(function (table) {
      table.querySelectorAll("tbody tr").forEach(function (row) {
        wire(row, table);
        applyPick(row);
        checkSerials(row);
      });
      if (!table.querySelectorAll("tbody tr").length) addRow(table);
      recalc(table);

      var button = document.querySelector(table.dataset.add || ".add-row");
      if (button) {
        button.addEventListener("click", function (event) {
          event.preventDefault();
          addRow(table);
        });
      }
    });

    // Подтверждение необратимых действий
    document.querySelectorAll("[data-confirm]").forEach(function (element) {
      element.addEventListener("submit", function (event) {
        if (!window.confirm(element.dataset.confirm)) event.preventDefault();
      });
      if (element.tagName === "BUTTON" || element.tagName === "A") {
        element.addEventListener("click", function (event) {
          if (!window.confirm(element.dataset.confirm)) event.preventDefault();
        });
      }
    });

    // Фильтры применяются сразу при выборе
    document.querySelectorAll("form.auto select").forEach(function (select) {
      select.addEventListener("change", function () { select.form.submit(); });
    });
  });
})();
