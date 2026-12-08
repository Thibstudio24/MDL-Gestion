/* menage.js — limite à trois le nombre de tâches refusées dans la réponse à une campagne.
   Le serveur refuse aussi plus de trois refus : ce script évite simplement de le découvrir
   après avoir validé. */
(function () {
  'use strict';

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll('form[data-max-refusals]'), function (form) {
      var max = parseInt(form.getAttribute('data-max-refusals'), 10) || 3;
      var boxes = Array.prototype.slice.call(form.querySelectorAll('input[name="refused"]'));
      if (!boxes.length) { return; }
      function refresh() {
        var checked = boxes.filter(function (box) { return box.checked; }).length;
        boxes.forEach(function (box) { box.disabled = !box.checked && checked >= max; });
      }
      boxes.forEach(function (box) { box.addEventListener('change', refresh); });
      refresh();
    });
  }

  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', init); }
  else { init(); }
})();
