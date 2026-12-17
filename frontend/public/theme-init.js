// Applies a stored Light or Dark preference before the first paint, so the page never flashes the
// wrong theme. System needs nothing: with no data-theme attribute the stylesheet follows the OS.
// A classic, same-origin script (no inline code), so a strict Content-Security-Policy can allow it.
// Keep the key and values in step with src/theme.ts (src/theme.test.ts checks this).
(function () {
  try {
    var theme = window.localStorage.getItem("agenttrace.theme");
    if (theme === "light" || theme === "dark") document.documentElement.setAttribute("data-theme", theme);
  } catch {
    // storage is blocked: stay on System
  }
})();
