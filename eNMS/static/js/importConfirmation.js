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

