/* iMessage Backup Viewer — JavaScript */
(function () {
  "use strict";

  /* ── Lazy-load images ─────────────────────────────── */
  function initLazyImages() {
    if (!("IntersectionObserver" in window)) {
      document.querySelectorAll("img[data-src]").forEach(function (img) {
        img.src = img.dataset.src;
        img.removeAttribute("data-src");
      });
      return;
    }
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          var img = entry.target;
          img.src = img.dataset.src;
          img.removeAttribute("data-src");
          img.classList.remove("lazy");
          io.unobserve(img);
        }
      });
    }, { rootMargin: "200px 0px" });
    document.querySelectorAll("img[data-src]").forEach(function (img) { io.observe(img); });
  }

  /* ── Search / filter messages ─────────────────────── */
  function initSearch() {
    var input = document.getElementById("search-input");
    if (!input) return;
    var rows = Array.from(document.querySelectorAll(".message-row"));
    var separators = Array.from(document.querySelectorAll(".date-separator"));

    input.addEventListener("input", function () {
      var query = input.value.trim().toLowerCase();
      if (!query) {
        rows.forEach(function (r) { r.classList.remove("hidden"); });
        separators.forEach(function (s) { s.classList.remove("hidden"); });
        return;
      }
      rows.forEach(function (row) {
        var text = (row.textContent || "").toLowerCase();
        row.classList.toggle("hidden", !text.includes(query));
      });
      separators.forEach(function (sep) {
        var next = sep.nextElementSibling;
        var hasVisible = false;
        while (next && !next.classList.contains("date-separator")) {
          if (next.classList.contains("message-row") && !next.classList.contains("hidden")) {
            hasVisible = true; break;
          }
          next = next.nextElementSibling;
        }
        sep.classList.toggle("hidden", !hasVisible);
      });
    });

    document.addEventListener("keydown", function (e) {
      if (e.key === "/" && document.activeElement !== input) {
        e.preventDefault(); input.focus();
      }
      if (e.key === "Escape" && document.activeElement === input) {
        input.value = ""; input.dispatchEvent(new Event("input")); input.blur();
      }
    });
  }

  /* ── Conversation list search (index page) ─────────── */
  function initConvoSearch() {
    var input = document.getElementById("convo-search");
    if (!input) return;
    var cards = Array.from(document.querySelectorAll(".convo-card"));
    input.addEventListener("input", function () {
      var q = input.value.trim().toLowerCase();
      cards.forEach(function (card) {
        var text = (card.textContent || "").toLowerCase();
        card.classList.toggle("hidden", q !== "" && !text.includes(q));
      });
    });
  }

  /* ── Image lightbox ──────────────────────────────── */
  function initLightbox() {
    var overlay = null;
    document.addEventListener("click", function (e) {
      var img = e.target.closest("img.attachment-image");
      if (!img) return;
      e.preventDefault();
      if (overlay) { overlay.remove(); overlay = null; return; }
      overlay = document.createElement("div");
      overlay.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,0.85);display:flex;align-items:center;justify-content:center;z-index:9999;cursor:zoom-out";
      var big = document.createElement("img");
      big.src = img.src;
      big.style.cssText = "max-width:90vw;max-height:90vh;border-radius:8px;box-shadow:0 8px 40px #000";
      overlay.appendChild(big);
      document.body.appendChild(overlay);
      overlay.addEventListener("click", function () { overlay.remove(); overlay = null; });
    });
  }

  /* ── Init ─────────────────────────────────────────── */
  document.addEventListener("DOMContentLoaded", function () {
    initLazyImages();
    initSearch();
    initConvoSearch();
    initLightbox();
    // Scroll to bottom of conversation
    if (document.querySelector(".conversation")) {
      window.scrollTo({ top: document.body.scrollHeight });
    }
  });
})();
