/* Applique le theme (clair / sombre) avant l'affichage pour eviter tout flash. */
(function () {
  try {
    var saved = localStorage.getItem("docvault-theme");
    var dark = saved ? saved === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  } catch (e) { /* stockage indisponible : theme clair */ }
})();
