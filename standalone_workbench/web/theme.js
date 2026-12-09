(function () {
  var STORAGE_KEY = "r2p-workbench-theme";
  var media = typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-color-scheme: dark)")
    : null;

  function readStored() {
    try {
      var val = window.localStorage.getItem(STORAGE_KEY);
      return val === "dark" || val === "light" ? val : null;
    } catch (_err) {
      return null;
    }
  }

  function writeStored(theme) {
    try {
      window.localStorage.setItem(STORAGE_KEY, theme);
    } catch (_err) {
      // Ignore storage quota or privacy-mode errors.
    }
  }

  function resolveTheme() {
    var stored = readStored();
    if (stored) return stored;
    return media && media.matches ? "dark" : "light";
  }

  function syncButtons(theme) {
    var isDark = theme === "dark";
    var label = isDark ? "切换到浅色模式" : "切换到深色模式";
    var buttons = document.querySelectorAll("#theme-toggle, [data-theme-toggle]");
    for (var i = 0; i < buttons.length; i++) {
      var btn = buttons[i];
      btn.setAttribute("aria-pressed", String(isDark));
      btn.setAttribute("aria-label", label);
      btn.title = label;
    }
  }

  function applyTheme(theme) {
    var normalized = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = normalized;
    syncButtons(normalized);
  }

  // Apply synchronously before first paint to prevent light/dark flash.
  applyTheme(resolveTheme());

  function bindToggle() {
    syncButtons(document.documentElement.dataset.theme || resolveTheme());
    var buttons = document.querySelectorAll("#theme-toggle, [data-theme-toggle]");
    for (var i = 0; i < buttons.length; i++) {
      (function (btn) {
        if (btn.dataset.themeBound === "true") return;
        btn.dataset.themeBound = "true";
        btn.addEventListener("click", function () {
          var current = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
          var next = current === "dark" ? "light" : "dark";
          writeStored(next);
          applyTheme(next);
        });
      })(buttons[i]);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindToggle, { once: true });
  } else {
    bindToggle();
  }

  if (media && typeof media.addEventListener === "function") {
    media.addEventListener("change", function () {
      if (!readStored()) applyTheme(resolveTheme());
    });
  }

  window.addEventListener("storage", function (event) {
    if (event.key === STORAGE_KEY) {
      applyTheme(resolveTheme());
    }
  });
})();
