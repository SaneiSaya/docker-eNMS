/*
global
$: false
*/

// A native confirmation dialog displays server text literally, never as HTML.
export function approveImportCompatibility(result, body, prompt = (message) => window.confirm(message)) {
  if (!result || result.compatibility_confirmation !== true) return "not-required";
  if (!body || body.has("confirm_compatibility")) return "failed";
  const source = String(result.source_version ?? "unknown");
  const target = String(result.target_version ?? "unknown");
  const warning = String(result.warning || "Compatibility is not guaranteed.");
  const report = result.compatibility_report || {};
  const details = [
    ...(Array.isArray(report.warnings) ? report.warnings : []),
    ...(Array.isArray(report.transformations) ? report.transformations : []),
  ].map((item) => "- " + String(item)).join("\n");
  if (!prompt(`Import eNMS ${source} data into eNMS ${target}?\n\n${warning}\n${details}`)) {
    return "cancelled";
  }
  body.set("confirm_compatibility", "true");
  return "approved";
}

export function postImport(url, body, success, failure, timeout) {
  $.ajax({
    type: "POST",
    url,
    data: body,
    processData: false,
    contentType: false,
    timeout,
    success,
    error: (xhr) => failure(xhr.responseJSON || `Error HTTP ${xhr.status}.`),
  });
}


export function importSummary(result, fallback) {
  const message = typeof result === "string" ? result : (result?.response || fallback);
  const ownership = result?.compatibility_report?.ownership_reassignment;
  if (!ownership?.owner) return message;
  return `${message} New automation is owned by ${ownership.owner}; historical permissions were not applied.`;
}

// Opening the existing group editor is not a permission grant or a save.
export function offerMissingGroupSetup(
  result, openGroup,
  confirm = (message) => window.confirm(message),
  prompt = (message) => window.prompt(message),
) {
  const raw = result?.compatibility_report?.group_setup;
  if (!Array.isArray(raw) || !raw.length) return false;
  const names = [...new Set(raw.map((item) => item?.name).filter((name) => typeof name === "string" && name))];
  const advice = "Review the original permissions from the source installation; no permissions will be guessed or saved automatically.";
  let selected;
  if (names.length === 1) {
    const grants = result?.compatibility_report?.ownership_reassignment?.historical_grants;
    const rights = Array.isArray(grants)
      ? [...new Set(grants.filter((grant) => grant.group === names[0]).map((grant) => grant.permission))]
      : [];
    const evidence = rights.length ? `\nArchived object grants: ${rights.join(", ")}. These are not the complete group policy.` : "";
    if (!confirm(`Group "${names[0]}" is missing. Open its setup form?\n\n${advice}${evidence}`)) return false;
    [selected] = names;
  } else if (names.length > 1) {
    selected = prompt(`Choose the exact name of a missing group to review:\n${names.join("\n")}\n\n${advice}`);
    if (!names.includes(selected)) return false;
  } else {
    return false;
  }
  openGroup(selected);
  return true;
}
