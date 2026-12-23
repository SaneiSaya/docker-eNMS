import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(
  new URL("../../eNMS/static/js/importConfirmation.js", import.meta.url),
  "utf8"
);
const { approveImportCompatibility, importSummary, offerMissingGroupSetup, postImport } = await import(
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


test("missing group setup is optional and opens only the exact reviewed form", () => {
  const outcome = { compatibility_report: { group_setup: [
    { name: "Original Read Operators", permissions: "review_source" },
  ]}};
  const opened = [];
  assert.equal(offerMissingGroupSetup(outcome, (name) => opened.push(name), (message) => {
    assert.match(message, /Original Read Operators/);
    assert.match(message, /original permissions/);
    return false;
  }), false);
  assert.deepEqual(opened, []);
  assert.equal(offerMissingGroupSetup(outcome, (name) => opened.push(name), () => true), true);
  assert.deepEqual(opened, ["Original Read Operators"]);
});

test("the user cannot substitute an unrelated group name", () => {
  const outcome = { compatibility_report: { group_setup: [{ name: "A" }, { name: "B" }] }};
  assert.equal(offerMissingGroupSetup(outcome, () => assert.fail("unrelated group"), null, () => "C"), false);
});

test("terminal success describes owner-only import without claiming old grants", () => {
  const result = { response: "Import successful.", compatibility_report: {
    ownership_reassignment: {owner: "operator"}
  }};
  assert.match(importSummary(result), /owned by operator.*historical permissions were not applied/i);
});

const environmentSource = await readFile(
  new URL("../../eNMS/static/js/environmentMigration.js", import.meta.url),
  "utf8"
);
const { configureMigrationForm, environmentMigrationRequest, migrationSelectionIssue, portableMigrationRequest, renderEnvironmentMigrationReview } = await import(
  `data:text/javascript;base64,${Buffer.from(environmentSource).toString("base64")}`
);

test("full environment preflight preserves model selection and cannot send apply flags", () => {
  const body = new FormData();
  body.set("name", "legacy-archive");
  body.set("credential_policy", "definitions_only");
  body.set("confirm_compatibility", "true");
  body.set("review_token", "stale");
  body.set("empty_database_before_import", "true");
  body.set("export_private_properties", "true");
  body.append("import_export_types", "user");
  body.append("import_export_types", "service");
  assert.equal(environmentMigrationRequest(body), body);
  assert.equal(body.get("import_mode"), "environment");
  assert.equal(body.get("preflight_only"), "true");
  assert.equal(body.get("credential_policy"), "definitions_only");
  assert.equal(body.get("name"), "legacy-archive");
  assert.deepEqual(body.getAll("import_export_types"), ["user", "service"]);
  for (const field of ["review_token", "confirm_compatibility", "empty_database_before_import", "export_private_properties"]) {
    assert.equal(body.has(field), false, field);
  }
});

test("apply sends the reviewed token and exact per-model rename map", () => {
  const body = new FormData();
  const resolutions = new Map([["device", new Map([["__proto__", "legacy-device"]])]]);
  environmentMigrationRequest(body, resolutions, "exact-review-token");
  assert.equal(body.get("confirm_compatibility"), "true");
  assert.equal(body.get("review_token"), "exact-review-token");
  assert.equal(body.has("preflight_only"), false);
  assert.equal(JSON.parse(body.get("conflict_resolutions")).device.__proto__, "legacy-device");
});

function fakeReviewPanel() {
  const document = {createElement: (tag) => element(tag)};
  function element(tag) {
    return {
      tag, children: [], listeners: {}, ownerDocument: document,
      appendChild(child) { this.children.push(child); },
      replaceChildren() { this.children = []; },
      focus() {},
      addEventListener(name, handler) { this.listeners[name] = handler; },
      setCustomValidity(message) { this.validity = message; },
      reportValidity() { this.reported = this.validity; },
      set innerHTML(html) { assert.fail(`archive content must not use HTML: ${html}`); },
    };
  }
  return element("section");
}

test("a collision blocks apply and submits only operator-reviewed renames for review", () => {
  const panel = fakeReviewPanel();
  const archiveName = "<group & operators>";
  let revised;
  renderEnvironmentMigrationReview(panel, {
    review_token: "must-not-apply",
    compatibility_report: {
      conflicts: ["A group already exists."],
      conflict_details: [{model: "group", name: archiveName, actions: ["rename"]}],
    },
  }, new Map(), (resolutions) => { revised = resolutions; }, () => assert.fail("applied on conflict"));
  const controls = panel.children.filter(({tag}) => tag === "button");
  assert.deepEqual(controls.map(({textContent}) => textContent), ["Review renames"]);
  const row = panel.children.find(({className}) => className === "form-group");
  assert.match(row.children[0].textContent, /<group & operators>/);
  const input = row.children[1];
  controls[0].listeners.click();
  assert.equal(revised, undefined);
  assert.match(input.reported, /different name/);
  input.value = "Legacy operators";
  controls[0].listeners.click();
  assert.equal(revised.get("group").get(archiveName), "Legacy operators");
});

test("only a successful server review offers a separate apply action", () => {
  const panel = fakeReviewPanel();
  const report = {object_counts: {user: 12}, transformations: ["Tasks are inactive."]};
  const applyTokens = [];
  const apply = (token) => applyTokens.push(token);
  const review = () => assert.fail("unexpected conflict");
  renderEnvironmentMigrationReview(panel, {compatibility_report: report}, new Map(), review, apply);
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
  renderEnvironmentMigrationReview(panel, {
    review_token: "unused-with-blocker", compatibility_report: {...report, unsupported: ["A field is not supported."]},
  }, new Map(), review, apply);
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
  renderEnvironmentMigrationReview(panel, {
    review_token: "reviewed", compatibility_report: report,
  }, new Map(), review, apply);
  assert.deepEqual(applyTokens, []);
  const button = panel.children.find(({tag}) => tag === "button");
  assert.equal(button.textContent, "Apply full environment migration");
  button.listeners.click();
  assert.deepEqual(applyTokens, ["reviewed"]);
});

test("the full preflight displays permission, membership and rename changes literally", () => {
  const panel = fakeReviewPanel();
  renderEnvironmentMigrationReview(panel, {compatibility_report: {
    import_mode: "environment",
    object_counts: {user: {source: 12, create: 11, reuse: 1}},
    privileged_users: [{name: "directory <admin>", authentication: "ldap"}],
    group_policies: [{name: "Operators", members: ["local <user>"], force_read_access: true,
      permissions: {pages: ["view_devices"], service_access: ["run"]}}],
    object_grants: [{model: "service", name: "Daily", owners: ["directory <admin>"],
      permissions: {rbac_run: ["Operators"]}}],
    renamed_objects: [{model: "device", from: "old demo switch", to: "legacy switch"}],
    conflict_details: [{model: "user", name: "external user", actions: []}],
  }}, new Map(), () => assert.fail("unexpected rename"), () => assert.fail("unexpected apply"));
  const flatten = (element) => [element.textContent || "", ...element.children.flatMap(flatten)];
  const visible = flatten(panel).join("\n");
  assert.match(visible, /user: 12 source, 11 to create, 1 to reuse unchanged/);
  assert.match(visible, /directory <admin> \(ldap\)/);
  assert.match(visible, /Operators\nMembers: local <user>\nForce read access: Yes/);
  assert.match(visible, /pages: view_devices/);
  assert.match(visible, /service_access: run/);
  assert.match(visible, /service: Daily\nOwners: directory <admin>/);
  assert.match(visible, /rbac_run: Operators/);
  assert.match(visible, /device: old demo switch → legacy switch/);
  assert.match(visible, /Conflicts that cannot be renamed/);
  assert.match(visible, /user: external user/);
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
});

test("conflict evidence distinguishes export duplicates from destination collisions without guessing a rename", () => {
  const panel = fakeReviewPanel();
  const flatten = (element) => [element.textContent || "", ...element.children.flatMap(flatten)];
  const source = {model: "service", name: "Workflow <same>", actions: []};
  const duplicate = {...source, type: "source_duplicate", source_rows: [
    {name: "Workflow <same>", row: 2, id: 41, scoped_name: "case-a", parents: ["[Shared] Parent <one>"]},
    {name: "Workflow <same>", row: 8, id: "9a", scoped_name: "case-b", parents: ["Parent two"]},
  ]};
  const collation = {...source, type: "source_collation_conflict"};
  const ambiguous = {...source, type: "ambiguous_service_identity", actions: ["rename"]};
  const destination = {type: "destination_conflict", model: "group", name: "Operators",
    destination_name: "OPERATORS", actions: ["rename"]};
  const review = () => assert.fail("unexpected rename");
  const apply = () => assert.fail("attempted apply with unresolved conflict");
  renderEnvironmentMigrationReview(panel, {review_token: "do-not-apply",
    compatibility_report: {conflict_details: [duplicate, collation, ambiguous]}}, new Map(), review, apply);
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
  renderEnvironmentMigrationReview(panel, {
    compatibility_report: {conflict_details: [duplicate, collation, ambiguous, destination]},
  }, new Map(), review, apply);
  const text = flatten(panel).join("\n");
  assert.match(text, /Duplicate name in the source export/);
  assert.match(text, /Row 2: Workflow <same>\nSource ID: 41\nScoped name: case-a\nParent workflows: \[Shared\] Parent <one>/);
  assert.match(text, /Row 8: Workflow <same>\nSource ID: 9a\nScoped name: case-b\nParent workflows: Parent two/);
  assert.match(text, /Source names compare equal in the destination database/);
  assert.match(text, /Service identity or workflow reference is ambiguous in the source/);
  assert.match(text, /Name already in use at the destination\nExisting destination name: OPERATORS/);
  const inputs = panel.children.flatMap(({children}) => children.filter(({tag}) => tag === "input"));
  assert.equal(inputs.length, 1);
  assert.equal(inputs[0].value, "");
});

test("legacy group entries name the group, field, and exact permission without enabling apply", () => {
  const panel = fakeReviewPanel();
  const details = [
    {group: "Operations <legacy>", row: 1, field: "get_requests", position: 2,
      permission: "/custom_<form>", status: "unavailable"},
    {group: "Operations <legacy>", row: 1, field: "get_requests", position: 3,
      permission: "/settings_panel_form", status: "legacy_no_grant"},
  ];
  const lines = (node) => [node.textContent || "", ...node.children.flatMap(lines)];
  renderEnvironmentMigrationReview(panel, {review_token: "must-not-apply",
    compatibility_report: {permission_details: details, unsupported: ["Unknown group permission."]}},
    new Map(), () => assert.fail("unexpected rename"), () => assert.fail("unexpected apply"));
  const displayed = lines(panel).join("\n");
  assert.match(displayed, /Operations <legacy> \(row 1\), get_requests entry 2 "\/custom_<form>": Not registered/);
  assert.match(displayed, /"\/settings_panel_form": Obsolete/);
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
});

test("mode defaults and help reset private options and prevent incompatible selections", () => {
  const control = (value) => ({
    value, listeners: {},
    addEventListener(type, handler) { this.listeners[type] = handler; },
  });
  const options = ["user", "group", "device", "file", "link", "service", "network",
    "workflow_edge", "task", "credential", "pool"].map((value) => ({value}));
  const models = Object.assign(control(), {options});
  Object.defineProperty(models, "selectedOptions", { get: () => options.filter((option) => option.selected) });
  const controls = new Map();
  const byId = (id) => {
    if (!controls.has(id)) controls.set(id, control());
    return controls.get(id);
  };
  const mode = byId("#migration-purpose");
  mode.value = "portable";
  const privateExport = control();
  const refreshed = [];
  configureMigrationForm({
    querySelector: byId,
    elements: {namedItem: (name) => name === "import_export_types" ? models : privateExport},
  }, (select) => refreshed.push(select));
  assert.deepEqual(refreshed, [models]);
  const selected = () => models.selectedOptions.map(({value}) => value);
  assert.deepEqual(selected(), ["service", "workflow_edge"]);
  assert.equal(options.find(({value}) => value === "user").disabled, true);
  assert.equal(byId("#migration-credential-policy").disabled, true);

  mode.value = "environment";
  mode.listeners.change();
  assert.deepEqual(selected(), ["user", "group", "device", "link", "service", "network", "workflow_edge", "credential", "pool"]);
  assert.equal(byId("#migration-credential-policy").value, "definitions_only");
  options.find(({value}) => value === "service").selected = false;
  models.listeners.change();
  assert.equal(byId("#migration-review-button").disabled, true);
  assert.match(byId("#migration-selection-warning").textContent, /Select Services/);

  byId("#migration-credential-policy").value = "restore";
  mode.value = "export";
  mode.listeners.change();
  assert.equal(byId("#migration-review-button").hidden, true);
  assert.equal(byId("#migration-export-button").hidden, false);
  assert.equal(privateExport.checked, false);
  assert.equal(byId("#migration-credential-policy").value, "definitions_only");
  assert.equal(refreshed.length, 3);
  assert.match(migrationSelectionIssue("portable", ["group"]), /Full environment/);
});

test("portable requires reviewed token, keeps secrets off, and shows post-apply steps", () => {
  const body = new FormData();
  body.set("credential_policy", "restore");
  body.set("confirm_compatibility", "true");
  body.set("empty_database_before_import", "true");
  body.append("import_export_types", "service");
  portableMigrationRequest(body);
  assert.equal(body.get("credential_policy"), "definitions_only");
  assert.equal(body.get("preflight_only"), "true");
  assert.equal(body.has("confirm_compatibility"), false);
  assert.equal(body.has("empty_database_before_import"), false);
  portableMigrationRequest(body, "approved-preview");
  assert.equal(body.get("review_token"), "approved-preview");
  assert.equal(body.get("confirm_compatibility"), "true");
  assert.equal(body.has("preflight_only"), false);
  assert.equal(body.get("import_export_types"), "service");

  const panel = fakeReviewPanel();
  const report = {source_application: "4.6.5"};
  const applied = [];
  const apply = (token) => applied.push(token);
  renderEnvironmentMigrationReview(panel, {response: "Checked", compatibility_report: report}, new Map(), null, apply, {mode: "portable"});
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
  renderEnvironmentMigrationReview(panel, {response: "Checked", review_token: "approved-preview", compatibility_report: report}, new Map(), null, apply, {mode: "portable"});
  const button = panel.children.find(({tag}) => tag === "button");
  assert.equal(button.textContent, "Apply portable automation import");
  button.listeners.click();
  assert.deepEqual(applied, ["approved-preview"]);
  renderEnvironmentMigrationReview(panel, {response: "Applied", compatibility_report: report}, new Map(), null, null, {mode: "portable", applied: true});
  const checklist = panel.children.find(({tag}) => tag === "ol");
  assert.equal(checklist.children.length, 4);
  assert.match(checklist.children.at(-1).textContent, /before enabling/);
});

test("workflow review lists multiple edges, exact references and blocked Apply", () => {
  const panel = fakeReviewPanel();
  renderEnvironmentMigrationReview(panel, {review_token: "must-not-apply",
    compatibility_report: {workflow_edge_review: {checked: 605, conflicts: [
      {row: 15, name: "edge <legacy>", id: 92, subtype: "success",
        references: {source: {value: "[Shared] Start"}, destination: {value: "Child"}},
        problems: [{field: "workflow", reason: "absent_reference"}]},
      {row: 26, name: "another", references: {workflow: {value: "WRONG"}},
        problems: [{field: "workflow", reason: "noncanonical_name", candidates: ["Wrong"]}]},
    ]}}}, new Map(), () => assert.fail("unexpected rename"), () => assert.fail("unexpected apply"));
  const flatten = (node) => [node.textContent || "", ...node.children.flatMap(flatten)];
  const lines = flatten(panel).join("\n");
  assert.match(lines, /605 edges checked; 2 with conflicts/);
  assert.match(lines, /Edge row 15: "edge <legacy>"/);
  assert.match(lines, /source: "\[Shared\] Start"/);
  assert.match(lines, /workflow: No source reference was exported/);
  assert.match(lines, /Edge row 26/);
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
});

test("verified exclusions display literal identity and a distinct Apply action", () => {
  const panel = fakeReviewPanel();
  const applied = [];
  const result = {review_token: "reviewed", compatibility_report: {
    workflow_edge_review: {checked: 2, retained: 1, conflicts: [],
      excluded: [{row: 2, id: 123, name: "<b>old edge</b>", reason: "null_workflow_source_destination"}]},
  }};
  renderEnvironmentMigrationReview(panel, result, new Map(), null, (token) => applied.push(token));
  const detail = panel.children.find(({tag}) => tag === "details");
  assert.match(detail.children[0].textContent, /1 proposed exclusions/);
  assert.match(detail.children[1].children[0].textContent, /<b>old edge<\/b>/);
  const button = panel.children.find(({tag}) => tag === "button");
  assert.equal(button.textContent, "Apply migration and exclude 1 verified orphan");
  button.listeners.click();
  assert.deepEqual(applied, ["reviewed"]);
});

test("an unverified disconnected edge is visible but never offers Apply", () => {
  const panel = fakeReviewPanel();
  renderEnvironmentMigrationReview(panel, {alert: "Review the listed workflow edge conflicts",
    compatibility_report: {workflow_edge_review: {
      checked: 1, unverified_orphan_candidates: [1], conflicts: [{row: 1, name: "candidate"}],
    }}}, new Map(), null, () => {});
  assert.ok(panel.children.some(({textContent}) => textContent.includes("lack matching backup evidence")));
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
});

test("omitted task associations are listed as text in the signed review", () => {
  const panel = fakeReviewPanel();
  const applied = [];
  renderEnvironmentMigrationReview(panel, {review_token: "reviewed", compatibility_report: {
    omitted_task_associations: [
      {model: "pool", row: 1, name: "Pool <legacy>", task: "<b>old task</b>", reason: "tasks_not_selected"},
    ],
  }}, new Map(), null, (token) => applied.push(token));
  const section = panel.children.find(({tag}) => tag === "details");
  assert.match(section.children[0].textContent, /Scheduled task associations not restored/);
  assert.match(section.children[1].children[0].textContent, /Pool <legacy>.*<b>old task<\/b>.*Tasks not selected/);
  panel.children.find(({tag}) => tag === "button").listeners.click();
  assert.deepEqual(applied, ["reviewed"]);
});
test("missing archive files are shown together and block Apply", () => {
  const panel = fakeReviewPanel();
  const alert = "The selected export is missing these files: link.yaml, network.yaml. " +
    "Unselect the corresponding object types if they are not needed, or choose an export that includes them.";
  renderEnvironmentMigrationReview(panel, {alert, compatibility_report: {errors: [alert]}}, new Map(), null, () => {});
  assert.ok(panel.children.some(({textContent}) => textContent.includes("link.yaml, network.yaml")));
  assert.equal(panel.children.some(({tag}) => tag === "button"), false);
});
