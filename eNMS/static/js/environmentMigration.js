const migrationModes = {
  portable: {
    defaults: ["service", "workflow_edge"],
    excludes: ["user", "group", "file"],
    summary: "Bring in services and workflows under your account. Source accounts and historical automation ownership and grants are not restored. Private values are not imported.",
  },
  environment: {
    defaults: ["user", "group", "credential", "device", "link", "network", "pool", "service", "workflow_edge"],
    excludes: ["file"],
    summary: "Preserve supported users, groups, permissions and relationships, without replacing the destination administrator. Imported users, including administrators, must be provisioned before they can sign in.",
  },
  export: {
    defaults: ["service", "workflow_edge"],
    excludes: [],
    summary: "Write selected data to a server folder. Private properties are excluded unless explicitly selected.",
  },
};

export function migrationSelectionIssue(mode, types) {
  if (!Object.hasOwn(migrationModes, mode)) return "Choose a supported migration mode.";
  if (!types.length) return "Select at least one object type.";
  if (types.some((type) => migrationModes[mode].excludes.includes(type))) {
    return "Unselect unsupported types. Use Full environment for users and groups; transfer files separately.";
  }
  if (mode !== "export" && types.includes("workflow_edge") && !types.includes("service")) {
    return "Select Services with Workflow edges, or unselect Workflow edges.";
  }
  return "";
}

export function configureMigrationForm(form, refreshOptions = () => {}) {
  const byId = (name) => form.querySelector("#" + name);
  const mode = byId("migration-purpose");
  const models = form.elements.namedItem("import_export_types");
  const credentials = byId("migration-credential-policy");
  const privateExport = form.elements.namedItem("export_private_properties");
  function update(reset = false) {
    if (!Object.hasOwn(migrationModes, mode.value)) return;
    const chosen = migrationModes[mode.value];
    for (const option of models.options) {
      option.disabled = chosen.excludes.includes(option.value);
      if (reset) option.selected = !option.disabled && chosen.defaults.includes(option.value);
    }
    if (reset) {
      credentials.value = "definitions_only";
      privateExport.checked = false;
      refreshOptions(models);
    }
    const exporting = mode.value === "export";
    credentials.disabled = mode.value !== "environment";
    privateExport.disabled = !exporting;
    byId("migration-purpose-summary").textContent = chosen.summary;
    byId("migration-credential-options").hidden = credentials.disabled;
    byId("migration-private-export").hidden = !exporting;
    byId("migration-import-help").hidden = exporting;
    const issue = migrationSelectionIssue(mode.value, [...models.selectedOptions].map(({value}) => value));
    const warning = byId("migration-selection-warning");
    warning.hidden = !issue;
    warning.textContent = issue;
    byId("migration-review-button").hidden = exporting;
    byId("migration-review-button").disabled = Boolean(issue);
    byId("migration-export-button").hidden = !exporting;
    byId("migration-export-button").disabled = Boolean(issue);
  }
  mode.addEventListener("change", () => update(true));
  models.addEventListener("change", () => update());
  update(true);
}

export function portableMigrationRequest(body, reviewToken) {
  body.set("import_mode", "portable");
  body.set("credential_policy", "definitions_only");
  for (const key of ["review_token", "conflict_resolutions", "empty_database_before_import",
    "export_private_properties", "skip_pool_update", "confirm_compatibility", "preflight_only"]) {
    body.delete(key);
  }
  if (typeof reviewToken === "string" && reviewToken) {
    body.set("confirm_compatibility", "true");
    body.set("review_token", reviewToken);
  } else {
    body.set("preflight_only", "true");
  }
  return body;
}

const postMigrationChecklist = [
  "Provision credentials and Vault bindings through your approved secrets process.",
  "Provision account authentication and MFA before enabling users; verify administrative roles.",
  "Check permissions, pool memberships and execution targets.",
  "Test representative automation before enabling any schedule.",
];

export function environmentMigrationRequest(body, resolutions = new Map(), reviewToken) {
  body.set("import_mode", "environment");
  body.delete("confirm_compatibility");
  body.delete("review_token");
  body.delete("conflict_resolutions");
  body.delete("empty_database_before_import");
  body.delete("export_private_properties");
  body.set("preflight_only", "true");
  if (resolutions.size) {
    const mapping = Object.create(null);
    for (const [model, names] of resolutions) mapping[model] = Object.fromEntries(names);
    body.set("conflict_resolutions", JSON.stringify(mapping));
  }
  if (typeof reviewToken === "string" && reviewToken) {
    body.delete("preflight_only");
    body.set("confirm_compatibility", "true");
    body.set("review_token", reviewToken);
  }
  return body;
}

const reportLists = [
  ["warnings", "Warnings"],
  ["transformations", "Planned changes"],
  ["conflicts", "Conflicts"],
  ["unsupported", "Unsupported data"],
  ["missing_dependencies", "Missing dependencies"],
  ["errors", "Errors"],
];

// Do not render archive values as markup, selectors, or JavaScript.
export function renderEnvironmentMigrationReview(panel, result, resolutions, onReview, onApply, {mode = "environment", applied = false} = {}) {
  const document = panel.ownerDocument;
  const append = (parent, tag, value) => {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = String(value);
    parent.appendChild(element);
    return element;
  };
  panel.replaceChildren();
  panel.hidden = false;
  append(panel, "h4", mode === "environment" ? "Full environment migration review" : "Portable automation review");
  const report = result?.compatibility_report;
  if (typeof result?.alert === "string") append(panel, "p", result.alert);
  if (result?.invalid_form) {
    append(panel, "p", "The migration form did not validate. Check the folder and selected object types.");
    panel.focus();
    return;
  }
  if (!report) {
    append(panel, "p", "No compatibility report was returned. Nothing can be applied from this review.");
    panel.focus();
    return;
  }
  const policy = report.credential_policy === "restore"
    ? "Restore supported private values" : "Import definitions only; provision secrets separately";
  append(panel, "p", `Source: eNMS ${report.source_application ?? "unknown"} (schema ${report.source_schema ?? "unknown"}). ` +
    `Destination: eNMS ${report.target_application ?? "unknown"} (schema ${report.target_schema ?? "unknown"}).`);
  append(panel, "p", `Credential policy: ${policy}.`);
  const records = (item, predicate) => Array.isArray(item) ? item.filter(predicate) : [];
  const strings = (items) => records(items, (item) => typeof item === "string");
  const names = (values) => strings(values).join(", ") || "None listed";
  const sectionList = (heading, entries, render) => {
    if (!entries.length) return;
    const section = append(panel, "details");
    append(section, "summary", `${heading} (${entries.length})`);
    const list = append(section, "ul");
    for (const entry of entries) render(list, entry);
  };
  const permissions = (parent, values) => {
    const entries = Object.entries(values || {}).filter(([, options]) => Array.isArray(options));
    if (!entries.length) {
      append(parent, "div", "No explicit permissions listed.");
      return;
    }
    const list = append(parent, "ul");
    for (const [field, options] of entries) append(list, "li", `${field}: ${names(options)}`);
  };
  const counts = Object.entries(report.object_counts || {}).filter(([, count]) => (
    ["source", "create", "reuse"].every((key) => Number.isSafeInteger(count?.[key]) && count[key] >= 0)
  ));
  if (counts.length) {
    append(panel, "h5", "Records reviewed");
    if (report.workflow_edge_review?.excluded?.length) {
      const total = (key) => counts.reduce((sum, [, count]) => sum + (count[key] || 0), 0);
      append(panel, "p", `${total("source")} reviewed; ${total("create")} to create; ${total("reuse")} to reuse unchanged; ${total("excluded")} explicitly excluded.`);
    }
    const list = append(panel, "ul");
    for (const [model, count] of counts) {
      append(list, "li", `${model}: ${count.source} source, ${count.create} to create, ${count.reuse} to reuse unchanged` + (count.excluded ? `, ${count.excluded} explicitly excluded` : ""));
    }
  }
  sectionList(
    "Incoming administrators",
    records(report.privileged_users, (item) => typeof item?.name === "string"),
    (list, item) => append(list, "li", `${item.name} (${item.authentication ?? "unknown authentication"})`),
  );
  sectionList(
    "Group permissions and memberships",
    records(report.group_policies, (item) => typeof item?.name === "string"),
    (list, item) => {
      const row = append(list, "li");
      append(row, "strong", item.name);
      append(row, "div", `Members: ${names(item.members)}`);
      append(row, "div", `Force read access: ${item.force_read_access === true ? "Yes" : "No"}`);
      permissions(row, item.permissions);
    },
  );
  sectionList(
    "Object owners and access grants",
    records(report.object_grants, (item) => typeof item?.model === "string" && typeof item.name === "string"),
    (list, item) => {
      const row = append(list, "li");
      append(row, "strong", `${item.model}: ${item.name}`);
      append(row, "div", `Owners: ${names(item.owners)}`);
      permissions(row, item.permissions);
    },
  );
  sectionList(
    "Incoming objects renamed",
    records(report.renamed_objects, (item) => (
      typeof item?.model === "string" && typeof item.from === "string" && typeof item.to === "string"
    )),
    (list, item) => append(list, "li", `${item.model}: ${item.from} → ${item.to}`),
  );
  for (const [key, title] of reportLists) {
    const entries = report[key];
    if (!Array.isArray(entries) || !entries.length) continue;
    append(panel, "h5", title);
    const list = append(panel, "ul");
    for (const entry of entries) if (typeof entry === "string") append(list, "li", entry);
  }

  const edgeReview = report.workflow_edge_review;
  if (Number.isSafeInteger(edgeReview?.checked) && edgeReview.checked > 0) {
    const edgeConflicts = records(edgeReview.conflicts, (item) => Number.isSafeInteger(item?.row));
    append(panel, "h5", "Workflow edge relationships");
    append(panel, "p", `${edgeReview.checked} edges checked; ${edgeConflicts.length} with conflicts.`);
    const excluded = records(edgeReview.excluded, (item) => Number.isSafeInteger(item?.row));
    if (excluded.length) {
      const section = append(panel, "details");
      section.open = true;
      append(section, "summary", `${excluded.length} ${result.applied ? "applied" : "proposed"} exclusions; ${edgeReview.retained} edges retained`);
      const list = append(section, "ul");
      for (const item of excluded) {
        append(list, "li", `Row ${item.row}, source ID ${item.id}: ${item.name}. Workflow, source and destination foreign keys were null in the verified backup.`);
      }
    }
    const unverified = edgeReview.unverified_orphan_candidates;
    if (Array.isArray(unverified) && unverified.length) {
      append(panel, "p", `${unverified.length} edges have no relationship references in the export, but lack matching backup evidence. Ask the server operator to stage verified evidence, then review again. Migration remains blocked.`);
    }
    const reasons = new Map([
      ["absent_reference", "No source reference was exported"],
      ["invalid_reference", "Reference is not a valid name or positive source ID"],
      ["missing_id", "Source ID does not identify an exported service"],
      ["ambiguous_id", "Source ID identifies more than one exported service"],
      ["reference_id_mismatch", "The source name and ID disagree"],
      ["noncanonical_name", "No exact name; similar names are suggestions only"],
      ["missing_name", "Named dependency is missing from the export"],
      ["not_workflow", "The exact name identifies a service, not a workflow"],
      ["invalid_membership", "Workflow member list is missing or invalid"],
      ["outside_workflow", "Endpoint is not a member of the owning workflow"],
      ["inverse_mismatch", "Explicit reverse relationship disagrees"],
      ["duplicate_path", "Another edge has the same workflow, endpoints and subtype"],
    ]);
    const shown = (value) => value == null || value === "" ? "(not exported)" : JSON.stringify(value);
    for (const item of edgeConflicts) {
      const detail = append(panel, "details");
      append(detail, "summary", `Edge row ${item.row}: ${shown(item.name)}`);
      append(detail, "p", `Edge ID: ${shown(item.id)}; subtype: ${shown(item.subtype)}`);
      const list = append(detail, "ul");
      for (const field of ["workflow", "source", "destination"]) {
        const ref = item.references?.[field];
        append(list, "li", `${field}: ${shown(ref?.value)}; source ID: ${shown(ref?.id)}`);
      }
      for (const problem of records(item.problems, (entry) => typeof entry?.field === "string")) {
        const candidates = strings(problem.candidates);
        append(list, "li", `${problem.field}: ${reasons.get(problem.reason) ?? "Review required"}` +
          (candidates.length ? ` (${candidates.join(", ")})` : ""));
      }
    }
  }
  sectionList(
    "Scheduled task associations not restored",
    records(report.omitted_task_associations, (item) =>
      typeof item?.model === "string" && typeof item?.name === "string" &&
      typeof item?.task === "string" && Number.isInteger(item?.row)),
    (parent, item) => append(parent, "li",
      `${item.model} row ${item.row} (${item.name}) → ${item.task}: Tasks not selected.`),
  );
  const permissionDetails = records(report.permission_details, (item) =>
    typeof item?.group === "string" && typeof item?.field === "string");
  if (permissionDetails.length) {
    append(panel, "h5", "Group permission compatibility");
    const list = append(panel, "ul");
    const reasons = new Map([
      ["legacy_no_grant", "Obsolete in standard eNMS 4.6; no grant will be applied"],
      ["unavailable", "Not registered in the destination; migration blocked"],
      ["invalid_entry", "Invalid permission entry; migration blocked"],
      ["invalid_list", "Expected a list of permissions; migration blocked"],
    ]);
    for (const item of permissionDetails) {
      const position = Number.isSafeInteger(item.position) ? ` entry ${item.position}` : "";
      const permission = typeof item.permission === "string" ? ` ${JSON.stringify(item.permission)}` : "";
      append(list, "li", `${item.group} (row ${item.row}), ${item.field}${position}${permission}: ${reasons.get(item.status) ?? "Review required"}.`);
    }
  }

  const detailedConflicts = records(report.conflict_details, (item) => (
    typeof item?.model === "string" && typeof item?.name === "string"
  ));
  const descriptions = new Map([
    ["source_duplicate", "Duplicate name in the source export"],
    ["destination_conflict", "Name already in use at the destination"],
    ["source_collation_conflict", "Source names compare equal in the destination database"],
    ["ambiguous_service_identity", "Service identity or workflow reference is ambiguous in the source"],
  ]);
  const appendConflictDetails = (parent, item) => {
    if (descriptions.has(item.type)) append(parent, "div", descriptions.get(item.type));
    if (typeof item.destination_name === "string") {
      append(parent, "div", `Existing destination name: ${item.destination_name}`);
    }
    const sourceRows = records(item.source_rows, (row) => typeof row?.name === "string");
    if (!sourceRows.length) return;
    append(parent, "div", "Source records:");
    const list = append(parent, "ul");
    for (const row of sourceRows) {
      const sourceName = Number.isSafeInteger(row.row) ? `Row ${row.row}: ${row.name}` : row.name;
      const detail = append(list, "li", sourceName);
      if (Number.isSafeInteger(row.id) || typeof row.id === "string") append(detail, "div", `Source ID: ${row.id}`);
      if (typeof row.scoped_name === "string" && row.scoped_name) {
        append(detail, "div", `Scoped name: ${row.scoped_name}`);
      }
      const parents = strings(row.parents);
      if (parents.length) append(detail, "div", `Parent workflows: ${parents.join(", ")}`);
    }
  };
  const canRename = (item) => (
    (!item.type || ["destination_conflict", "source_collation_conflict"].includes(item.type)) &&
    Array.isArray(item.actions) && item.actions.includes("rename")
  );
  const conflicts = detailedConflicts.filter(canRename);
  const unresolvable = detailedConflicts.filter((item) => !canRename(item));
  if (unresolvable.length) {
    append(panel, "h5", "Conflicts that cannot be renamed");
    append(panel, "p", "Resolve these conflicts at the source or use an isolated destination, then review again.");
    const list = append(panel, "ul");
    for (const item of unresolvable) {
      const entry = append(list, "li", `${item.model}: ${item.name}`);
      appendConflictDetails(entry, item);
    }
  }
  if (conflicts.length) {
    append(panel, "h5", "Resolve conflicts without overwriting destination records");
    append(panel, "p", "Choose a different name for incoming records that collide. When two source names compare equal, you can keep one unchanged. Review again before applying.");
    const fields = conflicts.map((item, index) => {
      const {model, name} = item;
      const row = append(panel, "div");
      row.className = "form-group";
      const field = append(row, "label", `Incoming ${model}: ${name}`);
      field.htmlFor = `migration-conflict-${index}`;
      const input = append(row, "input");
      input.id = field.htmlFor;
      input.type = "text";
      input.className = "form-control";
      input.value = resolutions.get(model)?.get(name) || "";
      input.maxLength = 255;
      input.autocomplete = "off";
      appendConflictDetails(row, item);
      return {model, name, input, optional: item.type === "source_collation_conflict"};
    });
    const button = append(panel, "button", "Review renames");
    button.type = "button";
    button.className = "btn btn-primary";
    button.addEventListener("click", () => {
      const next = new Map([...resolutions].map(([model, names]) => [model, new Map(names)]));
      for (const {model, name, input, optional} of fields) {
        const rename = input.value.trim();
        if (!rename && optional) {
          next.get(model)?.delete(name);
          continue;
        }
        if (!rename || rename === name) {
          input.setCustomValidity("Enter a different name for the incoming record.");
          input.reportValidity();
          input.setCustomValidity("");
          return;
        }
        if (!next.has(model)) next.set(model, new Map());
        next.get(model).set(name, rename);
      }
      onReview(next);
    });
  } else if (
    onApply && !result.alert && !edgeReview?.conflicts?.length && !detailedConflicts.length && !["conflicts", "unsupported", "missing_dependencies", "errors"].some((key) => report[key]?.length) &&
    typeof result.review_token === "string" && result.review_token
  ) {
    append(panel, "p", "No data has been changed. Apply only after you have reviewed this plan and taken a backup.");
    const excludedCount = report.workflow_edge_review?.excluded?.length;
    const button = append(panel, "button", excludedCount
      ? `Apply migration and exclude ${excludedCount} verified ${excludedCount === 1 ? "orphan" : "orphans"}`
      : mode === "environment" ? "Apply full environment migration" : "Apply portable automation import");
    button.type = "button";
    button.className = "btn btn-danger";
    button.addEventListener("click", () => onApply(result.review_token), {once: true});
  } else if (typeof result.response === "string") {
    append(panel, "p", result.response);
  }
  if (applied && result?.response && !result.alert) {
    append(panel, "h5", "After you apply");
    const checklist = append(panel, "ol");
    for (const step of postMigrationChecklist) append(checklist, "li", step);
  }
  panel.focus();
}
