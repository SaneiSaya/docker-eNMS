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
export function renderEnvironmentMigrationReview(panel, result, resolutions, onReview, onApply) {
  const document = panel.ownerDocument;
  const append = (parent, tag, value) => {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = String(value);
    parent.appendChild(element);
    return element;
  };
  panel.replaceChildren();
  panel.hidden = false;
  append(panel, "h4", "Full environment migration review");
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
    const list = append(panel, "ul");
    for (const [model, count] of counts) {
      append(list, "li", `${model}: ${count.source} source, ${count.create} to create, ${count.reuse} to reuse unchanged`);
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

  const conflicts = Array.isArray(report.conflict_details) ? report.conflict_details.filter((item) => (
    typeof item?.model === "string" && typeof item?.name === "string" &&
    Array.isArray(item.actions) && item.actions.includes("rename")
  )) : [];
  const unresolvable = records(report.conflict_details, (item) => (
    typeof item?.model === "string" && typeof item?.name === "string" &&
    (!Array.isArray(item.actions) || !item.actions.includes("rename"))
  ));
  if (unresolvable.length) {
    append(panel, "h5", "Conflicts that cannot be renamed");
    append(panel, "p", "Resolve these conflicts at the source or use an isolated destination, then review again.");
    const list = append(panel, "ul");
    for (const {model, name} of unresolvable) append(list, "li", `${model}: ${name}`);
  }
  if (conflicts.length) {
    append(panel, "h5", "Resolve conflicts without overwriting destination records");
    append(panel, "p", "Give each incoming record a different name. Review the updated plan before applying.");
    const fields = conflicts.map(({model, name}, index) => {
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
      return {model, name, input};
    });
    const button = append(panel, "button", "Review renames");
    button.type = "button";
    button.className = "btn btn-primary";
    button.addEventListener("click", () => {
      const next = new Map([...resolutions].map(([model, names]) => [model, new Map(names)]));
      for (const {model, name, input} of fields) {
        const rename = input.value.trim();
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
    onApply && !result.alert && !["conflicts", "unsupported", "missing_dependencies", "errors"].some((key) => report[key]?.length) &&
    typeof result.review_token === "string" && result.review_token
  ) {
    append(panel, "p", "No data has been changed. Apply only after you have reviewed this plan and taken a backup.");
    const button = append(panel, "button", "Apply full environment migration");
    button.type = "button";
    button.className = "btn btn-danger";
    button.addEventListener("click", () => onApply(result.review_token), {once: true});
  } else if (typeof result.response === "string") {
    append(panel, "p", result.response);
  }
  panel.focus();
}
