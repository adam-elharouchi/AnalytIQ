/* The institutional page is static by design — one element is not worth
   hardcoding into a year that will be wrong in January. No inline handlers,
   so the page satisfies the same CSP the rest of the site is held to. */
document.addEventListener('DOMContentLoaded', function () {
  var year = document.getElementById('mk-year');
  if (year) year.textContent = new Date().getFullYear();
});
