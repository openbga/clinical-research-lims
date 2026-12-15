// Copy a published example into the ordinary sign-in fields. Only the visitor submits.
(() => {
  const picker = document.querySelector("[data-demo-choice]");
  if (!picker) return;
  const role = picker.querySelector("select");
  const login = document.querySelector('input[name="login"]');
  const password = document.querySelector('input[name="password"]');
  if (!role || !login || !password) return;
  picker.hidden = false;
  role.addEventListener("change", () => {
    login.value = role.value;
    password.value = role.value ? picker.dataset.demoChoice : "";
  });
})();
