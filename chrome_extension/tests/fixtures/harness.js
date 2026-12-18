/* Test-only: runs the layout reader on this synthetic page after it renders. The settings
   arrive in the address fragment; the result is written into the page for the test to read. */
addEventListener("load", () => {
  let result;
  try {
    const settings = JSON.parse(decodeURIComponent(location.hash.slice(1)) || "{}");
    result = (settings.reads || [settings]).map(read => {
      try {
        return globalThis.WinGoHistoryExtractor.readLayout(document, read.layout, read.game);
      } catch (error) {
        return {error: error.message};
      }
    });
  } catch (error) {
    result = [{error: "Harness: " + error.message}];
  }
  const output = document.createElement("pre");
  output.id = "result";
  output.textContent = JSON.stringify(result);
  document.body.append(output);
});
