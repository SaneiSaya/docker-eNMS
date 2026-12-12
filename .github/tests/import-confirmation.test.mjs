import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(
  new URL("../../eNMS/static/js/importConfirmation.js", import.meta.url),
  "utf8"
);
const { approveImportCompatibility, postImport } = await import(
  `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`
);

const result = {
  compatibility_confirmation: true,
  source_version: "4.5.0",
  target_version: "4.6.5",
  warning: "Confirm only after you have a backup.",
};

test("matching version and errors never ask for confirmation", () => {
  for (const response of [null, true, "Import successful", { alert: "Invalid archive" }]) {
    assert.equal(approveImportCompatibility(response, new FormData(), () => {
      assert.fail("unexpected prompt");
    }), "not-required");
  }
});

test("cancel leaves the request body unchanged", () => {
  const body = new FormData();
  body.append("name", "existing archive");
  assert.equal(approveImportCompatibility(result, body, (message) => {
    assert.match(message, /4\.5\.0.*4\.6\.5/);
    assert.match(message, /backup/);
    return false;
  }), "cancelled");
  assert.deepEqual([...body], [["name", "existing archive"]]);
});

test("approval preserves the upload and other form fields; repeated challenges fail", () => {
  const body = new FormData();
  body.append("file", new Blob(["archive bytes"]), "sample.tgz");
  body.append("import_export_types", "device");
  body.append("import_export_types", "service");
  const file = body.get("file");
  assert.equal(approveImportCompatibility(result, body, () => true), "approved");
  assert.equal(body.get("file"), file);
  assert.deepEqual(body.getAll("import_export_types"), ["device", "service"]);
  assert.equal(body.get("confirm_compatibility"), "true");
  assert.equal(approveImportCompatibility(result, body, () => {
    assert.fail("unexpected second prompt");
  }), "failed");
});

test("confirmed POST retains the same multipart body", () => {
  const body = new FormData();
  body.set("confirm_compatibility", "true");
  globalThis.$ = {
    ajax(options) {
      assert.equal(options.data, body);
      assert.equal(options.processData, false);
      assert.equal(options.contentType, false);
      assert.equal(options.url, "/import_services");
      assert.equal(options.timeout, 15000);
      options.success("Import successful");
    },
  };
  try {
    postImport("/import_services", body, (value) => assert.equal(value, "Import successful"),
      () => assert.fail("unexpected request failure"), 15000);
  } finally {
    delete globalThis.$;
  }
});

