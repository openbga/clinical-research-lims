// A language change must never submit, copy or erase an unfinished form.
(function () {
  "use strict";

  var form = document.querySelector("[data-vr-language]");
  if (!form || !window.bootstrap) { return; }
  form.hidden = false;

  function hasEdits() {
    // Never reload a POST response (refused save, signed preview) or restored typing.
    if (form.hasAttribute("data-vr-preserve") || document.querySelector("[data-vr-kept-bound]")) {
      return true;
    }
    var fields = document.querySelectorAll("input:not([type=hidden]), textarea, select");
    return Array.from(fields).some(function (field) {
      if (field.type === "radio" || field.type === "checkbox") {
        return field.checked !== field.defaultChecked;
      }
      if (field.tagName === "SELECT") {
        return Array.from(field.options).some(function (option) {
          var initial = option.defaultSelected ||
            (!field.multiple && !option.index && !field.querySelector("option[selected]"));
          return option.selected !== initial;
        });
      }
      // controls.js displays a space in place of the native datetime-local separator.
      var initial = field.vrDateField
        ? field.vrDateField.display(field.defaultValue) : field.defaultValue;
      return field.value !== initial;
    });
  }

  // Mark the saved choice even when the page must wait, so the old language can be reselected.
  function markChoice(button) {
    var previous = form.querySelector("[aria-current]");
    previous.removeAttribute("aria-current");
    previous.disabled = false;
    button.append(previous.querySelector(".vr-icon"));
    button.setAttribute("aria-current", "true");
    button.disabled = true;
    var code = button.value.toUpperCase();
    var toggle = form.querySelector("[data-bs-toggle]");
    toggle.querySelector("[data-vr-language-code]").textContent = code;
    toggle.setAttribute("aria-label", form.getAttribute("aria-label") + " (" + code + ")");
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (form.getAttribute("aria-busy") === "true") { return; }
    form.setAttribute("aria-busy", "true");
    var choice = new FormData();
    choice.set("csrfmiddlewaretoken", form.elements.csrfmiddlewaretoken.value);
    choice.set("language", event.submitter.value);
    choice.set("stay", "1");
    var saved = false;
    try {
      var response = await fetch(form.action, {
        method: "POST", body: choice, redirect: "error", referrerPolicy: "origin",
      });
      saved = response.status === 204;
    } catch (error) { /* A failed request leaves the original page available. */ }
    // Recheck after the request in case typing began while waiting for the server.
    // Reloading here preserves the URL without disclosing its contents to the language view.
    if (saved && !hasEdits()) {
      window.location.reload();
      return;
    }
    form.removeAttribute("aria-busy");
    var state = "error";
    if (saved) {
      markChoice(event.submitter);
      state = event.submitter.value === document.documentElement.lang ? "restored" : "saved";
    }
    var template = form.querySelector("[data-vr-language-" + state + "]");
    var notice = template.content.firstElementChild.cloneNode(true);
    notice.id = "vr-language-notice";
    var previous = document.getElementById(notice.id);
    if (previous) { previous.remove(); }
    document.querySelector(".vr-entrance-panel, .vr-main").prepend(notice);
    notice.focus();
  });
})();
