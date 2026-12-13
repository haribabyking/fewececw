document.addEventListener("click", function (e) {
  var ask = e.target.closest("[data-confirm]");
  if (ask && !confirm(ask.dataset.confirm)) e.preventDefault();
  var peek = e.target.closest("[data-peek]");
  if (peek) {
    var box = peek.parentElement.querySelector("input");
    box.type = box.type === "password" ? "text" : "password";
    peek.textContent = box.type === "password" ? "Show" : "Hide";
  }
});
