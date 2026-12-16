"use strict";
const status = document.getElementById("status");
const start = document.getElementById("start");
async function refresh() {
  const current = await chrome.runtime.sendMessage({type: "wingo:status"});
  status.textContent = current.error || current.status || "Not started";
}
start.addEventListener("click", async () => {
  start.disabled = true;
  try {
    const result = await chrome.runtime.sendMessage({
      type: "wingo:start",
      endpoint: document.getElementById("endpoint").value.trim(),
      token: document.getElementById("token").value.trim(),
      selector: document.getElementById("selector").value,
      authorized: document.getElementById("authorized").checked
    });
    if (result.error) status.textContent = result.error; else await refresh();
    document.getElementById("token").value = "";
  } catch (error) { status.textContent = String(error.message || error); }
  finally { start.disabled = false; }
});
document.getElementById("stop").addEventListener("click", async () => {
  await chrome.runtime.sendMessage({type: "wingo:stop-request"});
  await refresh();
});
void refresh();
setInterval(() => refresh().catch(() => {}), 1000);
