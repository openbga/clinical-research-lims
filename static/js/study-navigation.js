// Study selection is explicit. Leave the current record in place while choosing.
(function () {
  "use strict";

  var picker = document.querySelector(".vr-study-picker");
  var select = picker.querySelector("select");
  var submit = picker.querySelector("button[type=submit]");
  function updatePicker() {
    submit.disabled = !select.value;
  }
  select.addEventListener("change", updatePicker);
  window.addEventListener("pageshow", updatePicker);
  updatePicker();

  var schedule = document.querySelector(".vr-schedule");
  if (!schedule) return;

  var visits = Array.from(schedule.querySelectorAll(".vr-planned-visit"));
  var toggle = schedule.querySelector("[data-schedule-toggle]");
  if (toggle) {
    function allOpen() {
      return visits.every(function (visit) { return visit.open; });
    }

    function updateLabel() {
      toggle.textContent = allOpen() ? toggle.dataset.collapse : toggle.dataset.expand;
    }

    toggle.hidden = false;
    visits.forEach(function (visit) { visit.addEventListener("toggle", updateLabel); });
    toggle.addEventListener("click", function () {
      var open = !allOpen();
      visits.forEach(function (visit) { visit.open = open; });
    });
    updateLabel();
  }

  // Follow a visit link or resume at the visit just saved, even after a day change.
  function reveal(summary) {
    if (summary && summary.matches(".vr-planned-visit > summary")) {
      summary.parentElement.open = true;
      summary.focus({ preventScroll: true });
      summary.parentElement.scrollIntoView({ block: "nearest" });
    }
  }

  function followLink() {
    reveal(document.getElementById(location.hash.slice(1)));
  }

  window.addEventListener("hashchange", followLink);
  // The same link can be followed again after the visit has been collapsed.
  document.addEventListener("click", function (event) {
    var link = event.target.closest('a[href^="#plan-"]');
    if (link && link.hash === location.hash) followLink();
  });
  if (location.hash) {
    followLink();
  } else {
    reveal(schedule.querySelector("[data-selected-plan]"));
  }
}());
