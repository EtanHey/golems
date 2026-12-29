// Shows the one screen state named in the URL hash.
const wanted = location.hash.slice(1);
for (const el of document.querySelectorAll("[data-state]")) {
  if (el.dataset.state === wanted) el.style.display = "block";
}
