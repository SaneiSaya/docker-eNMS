#!/usr/bin/env bash
# Isolate the real table module and DataTables from the eNMS page's other plugins.
set -euo pipefail
fixture=$1
cat > "$fixture/base.js" <<'JS'
export function configureNamespace(name, functions) {
  window.eNMS ||= {};
  window.eNMS[name] = Object.fromEntries(functions.map(fn => [fn.name, fn]));
}
export const sanitize = (value) => String(value);
export const call = () => {};
export const copyToClipboard = () => {};
export const createTooltip = () => {};
export const createTooltips = () => {};
export const downloadFile = () => {};
export const loadTypes = () => {};
export const notify = () => {};
export const openPanel = () => {};
export const serializeForm = () => {};
export const showConfirmationPanel = () => {};
export const userIsActive = true;
JS
cat > "$fixture/administration.js" <<'JS'
export const displayFolderPath = () => {};
export const folderPath = "";
JS
cat > "$fixture/automation.js" <<'JS'
export const exportServices = () => {};
JS
cat > "$fixture/networkBuilder.js" <<'JS'
export const updateNetworkRightClickBindings = () => {};
JS

