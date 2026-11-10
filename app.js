"use strict";

const $ = (id) => document.getElementById(id);
const storage = {
  get(key, session = false) { try { return (session ? sessionStorage : localStorage).getItem(`windrop.${key}`); } catch { return null; } },
  set(key, value, session = false) { try { (session ? sessionStorage : localStorage).setItem(`windrop.${key}`, value); } catch { /* Browsing without storage still works. */ } }
};
const app = {
  token: storage.get("token", true), snapshot: null, selected: null, files: [], view: "nearby", mode: "send",
  filter: "all", online: false, polling: false, uploading: false, downloading: new Map(),
  deviceSignature: "", transferSignature: "", knownTransfers: new Map(), firstSnapshot: true, timer: null
};
const pendingCode = new URLSearchParams(location.hash.slice(1)).get("connect");
if (pendingCode) history.replaceState(null, "", location.pathname + location.search);
const themeMedia = matchMedia("(prefers-color-scheme: dark)");

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function button(text, className, action) {
  const node = el("button", className, text);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}
function toast(message, error = false, action) {
  const node = el("div", `toast${error ? " error" : ""}`);
  node.append(icon(error ? "help" : "check"), el("span", "", message));
  if (action) node.append(button("Voir", "text-button", () => { action(); node.remove(); }));
  const close = button("", "icon-button", () => node.remove());
  close.setAttribute("aria-label", "Fermer la notification");
  close.append(icon("close"));
  node.append(close);
  $("toasts").append(node);
  while ($("toasts").children.length > 3) $("toasts").firstChild.remove();
  setTimeout(() => node.remove(), error ? 10000 : 6500);
}
function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} o`;
  if (bytes < 1024 ** 2) return `${new Intl.NumberFormat("fr", { maximumFractionDigits: 1 }).format(bytes / 1024)} Ko`;
  return `${new Intl.NumberFormat("fr", { maximumFractionDigits: 1 }).format(bytes / 1024 ** 2)} Mo`;
}
function kindInfo() {
  const ua = navigator.userAgent;
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return { kind: "tablet", name: "Mon iPad" };
  if (/iPhone|Android.*Mobile/.test(ua)) return { kind: "phone", name: /iPhone/.test(ua) ? "Mon iPhone" : "Mon téléphone" };
  if (/Android/.test(ua)) return { kind: "tablet", name: "Ma tablette" };
  return { kind: "computer", name: /Macintosh/.test(ua) ? "Mon Mac" : "Mon PC" };
}
async function api(path, { method = "GET", body, timeout = 15000, auth = true } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(path, {
      method, signal: controller.signal,
      headers: { ...(auth && app.token ? { Authorization: `Bearer ${app.token}` } : {}), ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {})
    });
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.error || "Cette opération n’a pas abouti.");
      error.status = response.status;
      throw error;
    }
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("La connexion prend trop de temps. Réessayez.");
    if (error instanceof TypeError) throw new Error("Serveur injoignable. Vérifiez votre connexion et le lancement de WinDrop.");
    throw error;
  } finally { clearTimeout(timer); }
}
function setOnline(online) {
  app.online = online;
  $("offlineBanner").hidden = online;
  $("connectionStatus").classList.toggle("offline", !online);
  $("connectionStatus").lastElementChild.textContent = online ? "Réseau local" : "Hors connexion";
  document.querySelectorAll('[data-action="pair"]').forEach(node => { node.disabled = !online; });
  renderSelection();
}
async function register() {
  const inferred = kindInfo();
  const data = await api("/api/session", { method: "POST", body: { name: storage.get("name") || inferred.name, kind: inferred.kind }, auth: false });
  app.token = data.token;
  storage.set("token", data.token, true);
}
async function poll() {
  if (app.polling) return;
  app.polling = true;
  clearTimeout(app.timer);
  try {
    if (!app.token) await register();
    let snapshot;
    try { snapshot = await api("/api/state"); }
    catch (error) {
      if (error.status !== 401) throw error;
      await register();
      snapshot = await api("/api/state");
      app.selected = null;
      app.knownTransfers.clear();
      app.firstSnapshot = true;
      toast("Nouvelle session ouverte. Reconnectez vos appareils.");
    }
    app.snapshot = snapshot;
    setOnline(true);
    renderSnapshot();
  } catch { setOnline(false); }
  finally {
    app.polling = false;
    app.timer = setTimeout(poll, 3000);
  }
}
function renderSnapshot() {
  const snapshot = app.snapshot;
  $("profileName").textContent = snapshot.device.name;
  $("profileName").title = snapshot.device.name;
  if (document.activeElement !== $("deviceName")) $("deviceName").value = snapshot.device.name;
  $("ownCode").textContent = `${snapshot.code.slice(0, 3)} ${snapshot.code.slice(3)}`;
  if (!snapshot.devices.some(device => device.id === app.selected)) app.selected = null;
  if (!app.selected && snapshot.devices.length === 1) app.selected = snapshot.devices[0].id;
  renderDevices();
  renderSelection();
  updatePairAddress();
  renderTransfers();
  for (const item of snapshot.transfers) {
    const previous = app.knownTransfers.get(item.id);
    if (!app.firstSnapshot && previous === undefined && item.direction === "received" && item.status === "pending") {
      toast(`${item.sender_name} vous envoie ${item.filename}.`, false, () => { setView("nearby"); setMode("receive"); });
    }
    if (!app.firstSnapshot && previous && previous !== "completed" && item.status === "completed") {
      if (item.direction === "sent") toast(`${item.recipient_name} a reçu ${item.filename}.`);
      $("radar").classList.add("success");
      setTimeout(() => $("radar").classList.remove("success"), 2500);
    }
    app.knownTransfers.set(item.id, item.status);
  }
  app.firstSnapshot = false;
}
function renderDevices() {
  const devices = app.snapshot?.devices || [];
  const signature = JSON.stringify([devices, app.selected, app.uploading]);
  if (app.deviceSignature === signature) return;
  app.deviceSignature = signature;
  $("devicesList").replaceChildren();
  for (const device of devices) {
    const node = button("", `device-card${device.id === app.selected ? " selected" : ""}`, () => {
      app.selected = device.id;
      renderDevices(); renderSelection();
    });
    node.disabled = app.uploading;
    node.setAttribute("aria-pressed", String(device.id === app.selected));
    node.setAttribute("aria-label", `Envoyer vers ${device.name}`);
    const glyph = el("span", "device-glyph");
    glyph.append(icon(device.kind));
    node.append(glyph, el("strong", "", device.name), el("small", "", device.id === app.selected ? "Sélectionné" : "Disponible"));
    if (device.id === app.selected) {
      const check = el("span", "device-selected"); check.append(icon("check")); node.append(check);
    }
    $("devicesList").append(node);
  }
  $("discoveryEmpty").hidden = devices.length > 0;
  $("nearbyDot").hidden = devices.length === 0;
  $("discoveryStatus").textContent = devices.length ? `${devices.length} appareil${devices.length > 1 ? "s" : ""} connecté${devices.length > 1 ? "s" : ""}` : "Prêt à vous connecter";
  $("radarTitle").textContent = devices.length ? "Si proches. Si simples." : "Le lien commence ici.";
  $("radarSubtitle").textContent = devices.length ? "Choisissez un appareil. Un nouveau partage vous attend." : "Connectez un appareil, puis laissez vos fichiers voyager.";
}
function setView(view) {
  if (!["nearby", "history", "settings"].includes(view)) return;
  app.view = view;
  document.querySelectorAll(".view").forEach(node => { node.hidden = node.id !== `view-${view}`; });
  document.querySelectorAll(".nav-item").forEach(node => {
    node.classList.toggle("active", node.dataset.view === view);
    if (node.dataset.view === view) node.setAttribute("aria-current", "page"); else node.removeAttribute("aria-current");
  });
  $("toolbarTitle").textContent = { nearby: "À proximité", history: "Transferts", settings: "Réglages" }[view];
  $("mainContent").scrollTop = 0;
  window.scrollTo(0, 0);
  if (view === "history") renderTransfers(true);
}
function setMode(mode, focus = false) {
  app.mode = mode;
  document.querySelectorAll("[data-mode]").forEach(node => {
    const active = node.dataset.mode === mode;
    node.setAttribute("aria-selected", String(active)); node.tabIndex = active ? 0 : -1;
    if (focus && active) node.focus();
  });
  document.querySelector(".segmented-control").classList.toggle("receiving", mode === "receive");
  $("sendContent").hidden = mode !== "send";
  $("receiveContent").hidden = mode !== "receive";
  if (matchMedia("(max-width: 930px)").matches) {
    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches || $("reduceMotion").checked;
    $("sendPanel").scrollIntoView({ block: "start", behavior: reduced ? "auto" : "smooth" });
  }
}
function addFiles(files) {
  if (app.uploading) return;
  let rejected = 0;
  let oversized = false;
  for (const file of files) {
    if (file.size > (app.snapshot?.max_file_size || 100 * 1024 ** 2)) { rejected++; oversized = true; continue; }
    if (app.files.length >= 20) { rejected++; continue; }
    if (!app.files.some(existing => existing.name === file.name && existing.size === file.size && existing.lastModified === file.lastModified)) app.files.push(file);
  }
  if (rejected) toast(oversized ? "Certains fichiers dépassent 100 Mo et n’ont pas été ajoutés." : "Choisissez jusqu’à 20 fichiers à la fois.", true);
  setMode("send"); renderSelection(true);
}
let selectionSignature = "";
function renderSelection(force = false) {
  const files = app.files;
  $("dropzone").hidden = files.length > 0 || app.uploading;
  $("selection").hidden = !files.length || app.uploading;
  $("uploadStatus").hidden = !app.uploading;
  $("sendButton").disabled = !files.length || !app.selected || !app.online || app.uploading;
  const recipient = app.snapshot?.devices.find(device => device.id === app.selected);
  $("recipientName").textContent = recipient?.name || "Connectez et choisissez un appareil";
  $("sendButton").firstElementChild.textContent = `Envoyer ${files.length} fichier${files.length > 1 ? "s" : ""}`;
  $("selectionTitle").textContent = `${files.length} fichier${files.length > 1 ? "s" : ""} · ${formatSize(files.reduce((sum, file) => sum + file.size, 0))}`;
  const signature = files.map(file => `${file.name}:${file.size}:${file.lastModified}`).join("|");
  if (!force && signature === selectionSignature) return;
  selectionSignature = signature;
  $("fileList").replaceChildren();
  files.forEach((file, index) => {
    const row = el("li", "file-row");
    const glyph = el("span", "file-symbol"); glyph.append(icon("file"));
    const info = el("span", "file-description");
    const name = el("strong", "", file.name); name.title = file.name;
    info.append(name, el("small", "", formatSize(file.size)));
    const remove = button("", "icon-button", () => { app.files.splice(index, 1); renderSelection(true); });
    remove.setAttribute("aria-label", `Retirer ${file.name}`); remove.append(icon("close"));
    row.append(glyph, info, remove); $("fileList").append(row);
  });
}
function uploadFile(file, target, onProgress) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const query = new URLSearchParams({ target_id: target, filename: file.name });
    request.open("POST", `/api/transfers?${query}`);
    request.timeout = 300000;
    request.setRequestHeader("Authorization", `Bearer ${app.token}`);
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.upload.onprogress = event => { if (event.lengthComputable) onProgress(event.loaded); };
    request.onload = () => {
      try {
        const data = JSON.parse(request.responseText);
        if (request.status >= 200 && request.status < 300) resolve(data);
        else reject(new Error(data.error || "L’envoi a échoué."));
      } catch { reject(new Error("Réponse du serveur inattendue.")); }
    };
    request.onerror = () => reject(new Error("Envoi interrompu. Vérifiez votre connexion."));
    request.ontimeout = () => reject(new Error("L’envoi a pris trop de temps. Réessayez."));
    request.onabort = () => reject(new Error("Envoi interrompu."));
    request.send(file);
  });
}
async function sendFiles() {
  if (!app.files.length || !app.selected || app.uploading || !app.online) return;
  const target = app.selected;
  const recipient = app.snapshot.devices.find(device => device.id === target);
  const queue = [...app.files];
  const total = queue.reduce((sum, file) => sum + file.size, 0);
  let sent = 0, finished = 0;
  app.uploading = true;
  $("radar").classList.add("transferring");
  $("uploadProgress").value = 0; $("uploadPercent").textContent = "0 %";
  renderSelection(); renderDevices();
  try {
    for (const file of queue) {
      $("uploadLabel").textContent = `Envoi ${finished + 1} sur ${queue.length}`;
      $("uploadDetail").textContent = file.name;
      await uploadFile(file, target, loaded => {
        const percent = total ? Math.round((sent + loaded) / total * 100) : 100;
        $("uploadProgress").value = percent;
        $("uploadPercent").textContent = `${percent} %`;
      });
      sent += file.size; finished++;
      app.files = app.files.filter(existing => existing !== file);
    }
    toast(`Prêt pour ${recipient.name}. Acceptez les fichiers sur cet appareil.`, false, () => setView("history"));
  } catch (error) { toast(`${finished ? `${finished} fichier(s) proposé(s). ` : ""}${error.message}`, true); }
  finally {
    app.uploading = false;
    $("radar").classList.remove("transferring");
    renderSelection(true); renderDevices();
    await poll();
  }
}
function transferRow(item, compact = false) {
  const row = el("div", "transfer-row");
  const glyph = el("span", "file-symbol"); glyph.append(icon("file"));
  const info = el("div", "transfer-info");
  const name = el("strong", "", item.filename); name.title = item.filename;
  const target = item.direction === "sent" ? `Vers ${item.recipient_name}` : `De ${item.sender_name}`;
  info.append(name, el("small", "", `${target} · ${formatSize(item.size)}`));
  const meta = el("div", "transfer-meta");
  const labels = { pending: "En attente d’acceptation", downloading: "Réception en cours", completed: item.direction === "sent" ? "Reçu par l’appareil" : "Reçu", declined: "Refusé", cancelled: "Annulé", expired: "Expiré" };
  const status = el("span", `transfer-status ${item.status}`);
  if (item.status === "completed") status.append(icon("check"));
  status.append(document.createTextNode(labels[item.status] || item.status));
  meta.append(status, el("span", "transfer-time", new Intl.DateTimeFormat("fr", { hour: "2-digit", minute: "2-digit" }).format(new Date(item.created_at * 1000))));
  row.append(glyph, info, meta);
  if (!compact && item.status === "pending") {
    row.append(button(item.direction === "sent" ? "Annuler" : "Recevoir", "text-button transfer-action", () => {
      if (item.direction === "sent") changeTransfer(item.id, "cancel");
      else { setView("nearby"); setMode("receive"); }
    }));
  }
  return row;
}
function renderTransfers(force = false) {
  const transfers = app.snapshot?.transfers || [];
  const signature = JSON.stringify([transfers, app.filter, [...app.downloading]]);
  if (!force && signature === app.transferSignature) return;
  app.transferSignature = signature;
  const incoming = transfers.filter(item => item.direction === "received" && ["pending", "downloading"].includes(item.status));
  for (const id of ["inboxBadge", "transferBadge"]) {
    $(id).hidden = !incoming.length; $(id).textContent = incoming.length;
  }
  $("historyCount").textContent = `${transfers.length} transfert${transfers.length > 1 ? "s" : ""}`;
  $("recentCount").textContent = transfers.length ? `(${transfers.length})` : "";
  $("historyList").replaceChildren();
  const filtered = transfers.filter(item => app.filter === "all" || item.direction === app.filter);
  if (!filtered.length) {
    const empty = el("div", "history-empty");
    const glyph = el("span", "soft-icon"); glyph.append(icon("history"));
    empty.append(glyph, el("h3", "", "Une page prête à s’écrire."), el("p", "", app.filter === "all" ? "Vos envois et réceptions apparaîtront ici." : "Aucun transfert dans cette catégorie."));
    empty.append(button("Partager un fichier", "button secondary", () => setView("nearby")));
    $("historyList").append(empty);
  } else filtered.forEach(item => $("historyList").append(transferRow(item)));
  if (transfers.length) $("recentList").replaceChildren(...transfers.slice(0, 2).map(item => transferRow(item, true)));
  else {
    const empty = el("div", "recent-empty");
    const glyph = el("span", "soft-icon"); glyph.append(icon("history"));
    const text = el("span", "", "Les petits échanges font les grandes connexions."); text.append(el("small", "", "Votre premier transfert apparaîtra ici."));
    empty.append(glyph, text); $("recentList").replaceChildren(empty);
  }
  $("inboxList").replaceChildren();
  for (const item of incoming) {
    const node = el("div", "inbox-item");
    node.append(el("strong", "", item.filename), el("p", "", `De ${item.sender_name} · ${formatSize(item.size)}`));
    const actions = el("div", "inbox-actions");
    const progress = app.downloading.get(item.id);
    const accept = button(progress || (item.status === "downloading" ? "Reprendre le téléchargement" : "Accepter et télécharger"), "button primary", () => download(item));
    accept.disabled = !!progress;
    actions.append(accept);
    if (item.status === "pending") {
      const decline = button("Refuser", "text-button", () => changeTransfer(item.id, "decline"));
      decline.disabled = !!progress;
      actions.append(decline);
    }
    node.append(actions); $("inboxList").append(node);
  }
}
async function changeTransfer(id, action) {
  try { await api(`/api/transfers/${id}/${action}`, { method: "POST", body: {} }); await poll(); }
  catch (error) { toast(error.message, true); }
}
async function download(item) {
  if (app.downloading.has(item.id)) return;
  app.downloading.set(item.id, "Réception en cours…"); renderTransfers(true);
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 300000);
  try {
    const response = await fetch(`/api/transfers/${item.id}/download`, { headers: { Authorization: `Bearer ${app.token}` }, signal: controller.signal });
    if (!response.ok) throw new Error((await response.json()).error || "Réception impossible.");
    const blob = await response.blob();
    if (blob.size !== item.size) throw new Error("Réception incomplète. Réessayez.");
    const url = URL.createObjectURL(blob);
    const link = el("a"); link.href = url; link.download = item.filename;
    document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    await api(`/api/transfers/${item.id}/complete`, { method: "POST", body: {} });
    toast(`${item.filename} reçu. Téléchargement lancé dans votre navigateur.`);
  } catch (error) { toast(error.name === "AbortError" ? "La réception prend trop de temps. Réessayez." : error.message, true); }
  finally { clearTimeout(timeout); app.downloading.delete(item.id); await poll(); renderTransfers(true); }
}
function updatePairAddress() {
  const snapshot = app.snapshot;
  if (!snapshot) return;
  const addresses = snapshot.addresses;
  const select = $("addressSelect");
  const previous = select.value;
  if (JSON.stringify(addresses) !== select.dataset.addresses) {
    select.replaceChildren(...addresses.map(address => { const option = el("option", "", address); option.value = address; return option; }));
    select.dataset.addresses = JSON.stringify(addresses);
    if (addresses.includes(previous)) select.value = previous;
    else if (addresses.includes(location.origin)) select.value = location.origin;
  }
  select.hidden = addresses.length < 2;
  const address = select.value || addresses[0];
  $("shareAddress").value = address ? `${address}/#connect=${snapshot.code}` : "Aucune adresse réseau disponible";
  $("copyAddress").disabled = !address;
  $("addressHint").textContent = address ? "Le lien connecte automatiquement vos deux appareils." : "Connectez le PC à votre réseau, puis réessayez.";
  if ($("pairDialog").open && address) updateQR(address, $("shareAddress").value);
}
async function updateQR(address, link) {
  if ($("pairQR").dataset.link === link) return;
  $("pairQR").dataset.link = link;
  try {
    const data = await api(`/api/qr?${new URLSearchParams({ address })}`);
    if ($("pairQR").dataset.link !== link) return;
    $("pairQR").src = `data:image/svg+xml,${encodeURIComponent(data.svg)}`;
    $("qrRow").hidden = false;
  } catch { $("qrRow").hidden = true; delete $("pairQR").dataset.link; }
}
function showPair() {
  if (!app.online || !app.snapshot) { toast("Lancez le serveur WinDrop pour connecter un appareil.", true); return; }
  $("connectError").hidden = true;
  $("pairDialog").showModal(); updatePairAddress();
}
async function connect(code, fromLink = false) {
  $("connectButton").disabled = true; $("connectError").hidden = true;
  try {
    const data = await api("/api/connect", { method: "POST", body: { code: code.replace(/\s/g, "") } });
    app.selected = data.device.id;
    if ($("pairDialog").open) $("pairDialog").close();
    $("pairCode").value = "";
    toast(`${data.device.name} est connecté. À vous de partager.`);
    await poll();
  } catch (error) {
    if (fromLink) { toast(error.message, true); showPair(); }
    else { $("connectError").textContent = error.message; $("connectError").hidden = false; }
  } finally { $("connectButton").disabled = false; }
}
function applyAppearance() {
  const preference = storage.get("theme") || "light";
  document.documentElement.dataset.theme = preference === "system" ? (themeMedia.matches ? "dark" : "light") : preference;
  document.documentElement.dataset.reducedMotion = String(storage.get("reduceMotion") === "true");
  $("themeSelect").value = preference;
  $("reduceMotion").checked = storage.get("reduceMotion") === "true";
  document.querySelector('meta[name="theme-color"]').content = document.documentElement.dataset.theme === "dark" ? "#1c1e24" : "#f4f5f8";
}

document.querySelectorAll("[data-view]").forEach(node => node.addEventListener("click", () => setView(node.dataset.view)));
document.querySelectorAll('[data-action="pair"]').forEach(node => node.addEventListener("click", showPair));
document.querySelectorAll('[data-action="help"]').forEach(node => node.addEventListener("click", () => $("helpDialog").showModal()));
document.querySelectorAll("[data-close]").forEach(node => node.addEventListener("click", () => $(node.dataset.close).close()));
document.querySelectorAll("dialog").forEach(dialog => dialog.addEventListener("click", event => {
  const rect = dialog.getBoundingClientRect();
  if (event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom)) dialog.close();
}));
document.querySelectorAll("[data-mode]").forEach(node => {
  node.addEventListener("click", () => setMode(node.dataset.mode));
  node.addEventListener("keydown", event => {
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
      event.preventDefault(); setMode(event.key === "Home" ? "send" : event.key === "End" ? "receive" : app.mode === "send" ? "receive" : "send", true);
    }
  });
});
document.querySelectorAll("[data-filter]").forEach(node => node.addEventListener("click", () => {
  app.filter = node.dataset.filter;
  document.querySelectorAll("[data-filter]").forEach(filter => { const active = filter === node; filter.classList.toggle("active", active); filter.setAttribute("aria-pressed", String(active)); });
  renderTransfers(true);
}));
$("sidebarToggle").addEventListener("click", () => {
  const hidden = $("appWindow").classList.toggle("sidebar-hidden");
  $("sidebarToggle").setAttribute("aria-expanded", String(!hidden));
  document.querySelector(".sidebar").inert = hidden;
});
matchMedia("(max-width: 620px)").addEventListener("change", () => {
  $("appWindow").classList.remove("sidebar-hidden"); document.querySelector(".sidebar").inert = false; $("sidebarToggle").setAttribute("aria-expanded", "true");
});
$("dropzone").addEventListener("click", () => $("fileInput").click());
$("dropzone").addEventListener("keydown", event => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); $("fileInput").click(); } });
$("fileInput").addEventListener("change", event => { addFiles([...event.target.files]); event.target.value = ""; });
$("addMore").addEventListener("click", () => $("fileInput").click());
$("clearSelection").addEventListener("click", () => { app.files = []; renderSelection(true); });
$("sendButton").addEventListener("click", sendFiles);
for (const event of ["dragenter", "dragover"]) $("sendPanel").addEventListener(event, e => {
  e.preventDefault(); if (!app.uploading) $("dropzone").classList.add("drag-over");
});
$("sendPanel").addEventListener("dragleave", e => { if (!$("sendPanel").contains(e.relatedTarget)) $("dropzone").classList.remove("drag-over"); });
$("sendPanel").addEventListener("drop", e => { e.preventDefault(); $("dropzone").classList.remove("drag-over"); addFiles([...e.dataTransfer.files]); });
window.addEventListener("dragover", event => event.preventDefault());
window.addEventListener("drop", event => event.preventDefault());
$("connectForm").addEventListener("submit", event => { event.preventDefault(); connect($("pairCode").value); });
$("pairCode").addEventListener("input", event => { event.target.value = event.target.value.replace(/[^\d ]/g, ""); });
$("addressSelect").addEventListener("change", updatePairAddress);
$("copyAddress").addEventListener("click", async () => {
  const field = $("shareAddress");
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(field.value);
    else { field.focus(); field.select(); if (!document.execCommand("copy")) throw new Error(); }
    toast("Lien de connexion copié.");
  } catch { field.focus(); field.select(); toast("Sélectionnez le lien puis copiez-le avec votre navigateur.", true); }
});
$("profileForm").addEventListener("submit", async event => {
  event.preventDefault();
  const name = $("deviceName").value.trim();
  const submit = event.target.querySelector("button"); submit.disabled = true;
  try { await api("/api/profile", { method: "POST", body: { name } }); storage.set("name", name); await poll(); toast("Le nom de votre appareil a été mis à jour."); }
  catch (error) { toast(error.message, true); }
  finally { submit.disabled = false; }
});
$("themeSelect").addEventListener("change", event => { storage.set("theme", event.target.value); applyAppearance(); });
$("reduceMotion").addEventListener("change", event => { storage.set("reduceMotion", String(event.target.checked)); applyAppearance(); });
themeMedia.addEventListener("change", applyAppearance);
$("retryConnection").addEventListener("click", poll);
window.addEventListener("online", poll);
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
window.addEventListener("beforeunload", event => { if (app.uploading || app.downloading.size) { event.preventDefault(); event.returnValue = ""; } });
applyAppearance(); renderTransfers(true);
poll().then(() => { if (pendingCode && app.online) connect(pendingCode, true); });
