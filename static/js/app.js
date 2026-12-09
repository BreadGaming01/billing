/* KWIC BILL — shared front-end helpers */
(function () {
  "use strict";

  const CURRENCY = document.body.dataset.currency || "\u20b9";
  const INR = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const qs = (sel, root = document) => root.querySelector(sel);
  const qsa = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function money(value) {
    const n = Number(value || 0);
    return CURRENCY + INR.format(Number.isFinite(n) ? n : 0);
  }

  function num(value) {
    const n = Number(value || 0);
    return INR.format(Number.isFinite(n) ? n : 0);
  }

  function qty(value) {
    const n = Number(value || 0);
    return Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, "");
  }

  function icon(name, cls = "") {
    return '<svg class="icon ' + cls + '"><use href="#i-' + name + '"/></svg>';
  }

  function debounce(fn, wait = 250) {
    let timer;
    return function (...args) {
      clearTimeout(timer);
      timer = setTimeout(() => fn.apply(this, args), wait);
    };
  }

  async function api(path, options = {}) {
    const opts = Object.assign({ headers: {} }, options);
    if (opts.body && !(opts.body instanceof FormData) && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    let response;
    try {
      response = await fetch(path, opts);
    } catch (err) {
      throw new Error("Network error — check that the server is running.");
    }
    let data = null;
    const text = await response.text();
    try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { ok: false, error: "Unexpected server response." }; }
    if (!response.ok || data.ok === false) {
      const message = data && (data.error || data.message) ? (data.error || data.message) : "Request failed (" + response.status + ").";
      const error = new Error(message);
      error.data = data;
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function toast(message, type = "info", timeout = 4200) {
    const stack = qs("#toastStack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = "toast " + type;
    const glyph = type === "success" ? "check-circle" : type === "error" ? "alert" : "info";
    el.innerHTML = icon(glyph) + "<div>" + esc(message) + "</div>";
    stack.appendChild(el);
    setTimeout(() => {
      el.style.transition = "opacity .25s ease, transform .25s ease";
      el.style.opacity = "0";
      el.style.transform = "translateY(6px)";
      setTimeout(() => el.remove(), 260);
    }, timeout);
  }

  const backdrop = qs("#modalBackdrop");
  const modalBox = qs("#modalBox");
  const modalTitle = qs("#modalTitle");
  const modalBody = qs("#modalBody");
  const modalFoot = qs("#modalFoot");
  let modalOnClose = null;

  function closeModal() {
    if (!backdrop) return;
    backdrop.classList.remove("show");
    modalBox.classList.remove("wide", "narrow");
    modalBody.innerHTML = "";
    modalFoot.innerHTML = "";
    document.body.style.overflow = "";
    if (modalOnClose) { const cb = modalOnClose; modalOnClose = null; cb(); }
  }

  function openModal(opts = {}) {
    if (!backdrop) return { close: () => {} };
    modalTitle.textContent = opts.title || "";
    modalBody.innerHTML = "";
    if (opts.body instanceof Node) modalBody.appendChild(opts.body);
    else modalBody.innerHTML = opts.body || "";
    modalFoot.innerHTML = "";
    modalBox.classList.toggle("wide", !!opts.wide);
    modalBox.classList.toggle("narrow", !!opts.narrow);
    (opts.footer || []).forEach((button) => {
      const el = document.createElement("button");
      el.type = "button";
      el.className = "btn " + (button.className || "ghost");
      el.textContent = button.label;
      el.addEventListener("click", () => {
        if (button.onClick) button.onClick(el);
        else closeModal();
      });
      modalFoot.appendChild(el);
    });
    modalOnClose = opts.onClose || null;
    backdrop.classList.add("show");
    document.body.style.overflow = "hidden";
    const focusable = modalBody.querySelector("input, select, textarea, button");
    if (focusable) setTimeout(() => focusable.focus(), 60);
    return { close: closeModal, body: modalBody };
  }

  function confirmDialog(opts = {}) {
    return new Promise((resolve) => {
      let settled = false;
      const done = (value) => { if (!settled) { settled = true; resolve(value); } };
      openModal({
        title: opts.title || "Please confirm",
        narrow: true,
        body: '<p style="margin:0;color:#475569">' + esc(opts.message || "Are you sure?") + "</p>",
        footer: [
          { label: opts.cancelText || "Cancel", className: "ghost", onClick: () => { done(false); closeModal(); } },
          { label: opts.confirmText || "Confirm", className: opts.danger ? "danger" : "", onClick: () => { done(true); closeModal(); } },
        ],
        onClose: () => done(false),
      });
    });
  }

  function busy(button, label) {
    if (!button) return () => {};
    const original = button.innerHTML;
    const wasDisabled = button.disabled;
    button.disabled = true;
    button.innerHTML = '<span class="spin"></span>' + (label || "Working…");
    return () => { button.disabled = wasDisabled; button.innerHTML = original; };
  }

  function formToObject(form) {
    const result = {};
    new FormData(form).forEach((value, key) => {
      if (key.endsWith("[]")) {
        const clean = key.slice(0, -2);
        (result[clean] = result[clean] || []).push(value);
      } else if (Object.prototype.hasOwnProperty.call(result, key)) {
        if (!Array.isArray(result[key])) result[key] = [result[key]];
        result[key].push(value);
      } else {
        result[key] = value;
      }
    });
    qsa('input[type="checkbox"]', form).forEach((box) => {
      result[box.name] = box.checked;
    });
    return result;
  }

  function initials(name) {
    return String(name || "?").trim().split(/\s+/).slice(0, 2)
      .map((part) => part.charAt(0).toUpperCase()).join("");
  }

  function statusBadge(status) {
    const value = String(status || "open").toLowerCase();
    const map = { paid: "paid", partial: "partial", pending: "pending", open: "open", failed: "failed", cancelled: "cancelled" };
    return '<span class="badge ' + (map[value] || "neutral") + '">' + esc(value.charAt(0).toUpperCase() + value.slice(1)) + "</span>";
  }

  function methodBadge(method) {
    const value = String(method || "cash").toLowerCase();
    return '<span class="badge plain ' + value + '">' + (value === "cfb" ? "CFB" : "Cash") + "</span>";
  }

  function copy(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(() => toast("Copied to clipboard.", "success"));
    }
    const area = document.createElement("textarea");
    area.value = text; area.style.position = "fixed"; area.style.opacity = "0";
    document.body.appendChild(area); area.select();
    try { document.execCommand("copy"); toast("Copied to clipboard.", "success"); } catch (e) { toast("Copy failed.", "error"); }
    area.remove();
    return Promise.resolve();
  }

  // Sidebar
  const sidebar = qs("#sidebar");
  const overlay = qs("#sidebarOverlay");
  const hamburger = qs("#hamburger");
  function closeSidebar() { if (sidebar) sidebar.classList.remove("open"); if (overlay) overlay.classList.remove("show"); }
  if (hamburger) hamburger.addEventListener("click", () => {
    sidebar.classList.toggle("open");
    overlay.classList.toggle("show", sidebar.classList.contains("open"));
  });
  if (overlay) overlay.addEventListener("click", closeSidebar);
  qsa(".nav a").forEach((link) => link.addEventListener("click", closeSidebar));
  window.addEventListener("resize", () => { if (window.innerWidth > 1024) closeSidebar(); });

  if (backdrop) {
    backdrop.addEventListener("click", (event) => { if (event.target === backdrop) closeModal(); });
    qsa("[data-close-modal]", backdrop).forEach((btn) => btn.addEventListener("click", closeModal));
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && backdrop.classList.contains("show")) closeModal();
    });
  }

  window.KB = {
    currency: CURRENCY, qs, qsa, esc, money, num, qty, icon, api, toast,
    openModal, closeModal, confirm: confirmDialog, busy, debounce,
    formToObject, initials, statusBadge, methodBadge, copy, closeSidebar,
  };
})();
