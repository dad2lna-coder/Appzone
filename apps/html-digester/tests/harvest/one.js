/** Builds a CSV line from cells. */
function toCsv(cells) {
  return cells.join(",");
}

function add(a, b) {
  return a + b;
}

// Shifts a number up.
function pad(n) {
  return n + 1;
}

const label = (s) => s.trim();

function showPanel() {
  var el = document.getElementById("panel");
  return el ? el.textContent : "";
}
