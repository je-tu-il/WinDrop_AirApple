"use strict";

const $ = (id) => document.getElementById(id);
const store = {
  get(key, session = false) { try { return (session ? sessionStorage : localStorage).getItem(`windrop.${key}`); } catch { return null; } },
  set(key, value, session = false) { try { (session ? sessionStorage : localStorage).setItem(`windrop.${key}`, value); } catch { /* Private browsing. */ } },
  remove(key) { try { localStorage.removeItem(`windrop.${key}`); } catch { /* Private browsing. */ } }
};

const hash = new URLSearchParams(location.hash.slice(1));
const pendingCode = hash.get("connect");
if (hash.get("join")) store.set("join", hash.get("join"), true);
if (location.hash) history.replaceState(null, "", location.pathname + location.search);

const app = {
  token: store.get("token"),
  snapshot: null,
  online: false,
  polling: false,
  timer: null,
  view: "airdrop",
  filter: "all",
  staged: [],
  pickTarget: null,
  outgoing: new Map(),      // device id -> { phase, loaded, total, ids }
  downloads: new Map(),     // transfer id -> percent
  known: new Map(),         // transfer id -> status
  dismissed: new Set(),     // incoming alerts closed with "later"
  alertId: null,
  first: true,
  pairTab: null,
  signatures: {}
};
const themeMedia = matchMedia("(prefers-color-scheme: dark)");
const KIND_LABEL = { computer: "Ordinateur", phone: "Téléphone", tablet: "Tablette" };
const STATUS_LABEL = {
  pending: "En attente", downloading: "Réception…", completed: "Terminé",
  declined: "Refusé", cancelled: "Annulé", expired: "Expiré"
};

/* ---------- Helpers ---------- */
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
function btn(text, className, action) {
  const node = el("button", className, text);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}
function once(key, value) {
  const signature = JSON.stringify(value);
  if (app.signatures[key] === signature) return false;
  app.signatures[key] = signature;
  return true;
}
const nf = new Intl.NumberFormat("fr", { maximumFractionDigits: 1 });
function formatSize(bytes) {
  if (bytes < 1000) return `${bytes} octet${bytes > 1 ? "s" : ""}`;
  if (bytes < 1000 ** 2) return `${nf.format(bytes / 1000)} Ko`;
  if (bytes < 1000 ** 3) return `${nf.format(bytes / 1000 ** 2)} Mo`;
  return `${nf.format(bytes / 1000 ** 3)} Go`;
}
function formatTime(seconds) {
  const date = new Date(seconds * 1000);
  const today = new Date().toDateString() === date.toDateString();
  return new Intl.DateTimeFormat("fr", today ? { hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(date);
}
function fileKind(name) {
  const ext = (name.split(".").pop() || "").toLowerCase();
  if (["jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "bmp", "tif", "tiff", "svg", "raw", "dng"].includes(ext)) return { icon: "photo", tint: "#ff9f0a" };
  if (["mp4", "mov", "m4v", "avi", "mkv", "webm"].includes(ext)) return { icon: "film", tint: "#af52de" };
  if (["mp3", "m4a", "wav", "aac", "flac", "ogg"].includes(ext)) return { icon: "music", tint: "#ff2d55" };
  if (["zip", "rar", "7z", "tar", "gz"].includes(ext)) return { icon: "archive", tint: "#8e8e93" };
  if (ext === "pdf") return { icon: "doc", tint: "#ff3b30" };
  return { icon: "doc", tint: "#007aff" };
}
function fileGlyph(name, className = "file-glyph") {
  const kind = fileKind(name);
  const node = el("span", className);
  node.style.setProperty("--tint", kind.tint);
  node.append(icon(kind.icon));
  return node;
}
function deviceInfo() {
  const ua = navigator.userAgent;
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return { kind: "tablet", name: "iPad" };
  if (/iPhone/.test(ua)) return { kind: "phone", name: "iPhone" };
  if (/Android.*Mobile/.test(ua)) return { kind: "phone", name: "Téléphone Android" };
  if (/Android/.test(ua)) return { kind: "tablet", name: "Tablette Android" };
  if (/Macintosh/.test(ua)) return { kind: "computer", name: "Mac" };
  return { kind: "computer", name: "PC Windows" };
}
function plural(count, word) { return `${count} ${word}${count > 1 ? "s" : ""}`; }
function reducedMotion() { return matchMedia("(prefers-reduced-motion: reduce)").matches || document.documentElement.dataset.reducedMotion === "true"; }

/* ---------- Banners (macOS notifications) ---------- */
function banner(title, text = "", { error = false, action, actionLabel = "Afficher" } = {}) {
  const node = el("div", `banner${error ? " error" : ""}`);
  const logo = el("img"); logo.src = "/app-icon.png"; logo.alt = "";
  const body = el("div", "banner-text");
  body.append(el("strong", "", title));
  if (text) body.append(el("span", "", text));
  node.append(logo, body);
  const close = () => { node.classList.add("leaving"); setTimeout(() => node.remove(), 300); };
  if (action) node.append(btn(actionLabel, "link-button", () => { action(); close(); }));
  node.addEventListener("click", event => { if (event.target === node || event.target === body) close(); });
  $("banners").append(node);
  while ($("banners").children.length > 3) $("banners").firstElementChild.remove();
  setTimeout(close, error ? 9000 : 5500);
}

/* ---------- Server API ---------- */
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
      const error = new Error(data.error || "L’opération n’a pas abouti.");
      error.status = response.status;
      throw error;
    }
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("La connexion prend trop de temps.");
    if (error instanceof TypeError) throw new Error("WinDrop est injoignable.");
    throw error;
  } finally { clearTimeout(timer); }
}

async function register() {
  const info = deviceInfo();
  const data = await api("/api/session", {
    method: "POST", auth: false,
    body: { name: store.get("name") || info.name, kind: info.kind, visibility: store.get("visibility") || "everyone", join: store.get("join", true) || undefined }
  });
  app.token = data.token;
  store.set("token", data.token);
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
      app.token = null;
      await register();
      snapshot = await api("/api/state");
      app.known.clear(); app.first = true;
    }
    app.snapshot = snapshot;
    setOnline(true);
    render();
  } catch (error) {
    setOnline(false, error);
  } finally {
    app.polling = false;
    app.timer = setTimeout(poll, document.hidden ? 6000 : 2500);
  }
}

function setOnline(online, error) {
  const changed = app.online !== online;
  app.online = online;
  $("meStatus").textContent = online ? (app.snapshot?.network === "internet" ? "Connecté via Internet" : "Connecté") : "Hors connexion";
  document.querySelectorAll('[data-action="pair"]').forEach(node => { node.disabled = !online; });
  if (!online) {
    $("beacon").classList.add("idle");
    $("airdropLead").textContent = error?.status === 403 ? error.message : "Connexion à WinDrop perdue. Nouvelle tentative…";
  }
  if (changed && online) renderLead();
}

/* ---------- Rendering ---------- */
function render() {
  const s = app.snapshot;
  $("meName").textContent = s.device.name;
  $("meAvatar").replaceChildren(icon(s.device.kind));
  if (document.activeElement !== $("deviceName")) $("deviceName").value = s.device.name;
  const code = `${s.code.slice(0, 3)} ${s.code.slice(3)}`;
  $("ownCode").textContent = code; $("settingsCode").textContent = code;
  const preference = store.get("visibility") || "everyone";
  const shown = s.visibility === "everyone" || preference !== "everyone" ? s.visibility : "contacts";
  if (document.activeElement !== $("visibilitySelect")) $("visibilitySelect").value = shown;
  if (document.activeElement !== $("settingsVisibility")) $("settingsVisibility").value = shown;
  $("netPill").hidden = s.internet.status !== "on";
  renderLead();
  renderPeers();
  renderSidebar();
  renderTransfers();
  renderSettings();
  if ($("pairDialog").open) renderPair();
  handleTransferEvents();
}

function renderLead() {
  const s = app.snapshot;
  if (!s) return;
  const beacon = $("beacon");
  beacon.classList.toggle("idle", s.visibility === "off" && !s.devices.length);
  beacon.classList.toggle("sending", [...app.outgoing.values()].some(item => item.phase === "upload"));
  $("airdropLead").textContent = s.devices.length
    ? "Touchez un appareil pour lui envoyer des fichiers, ou glissez-les sur son icône."
    : "WinDrop vous permet de partager instantanément avec vos appareils, qu’ils soient à côté de vous ou sur un autre réseau.";
  const minutes = Math.ceil(s.everyone_remaining / 60);
  $("discoverNote").textContent = s.visibility === "everyone" ? `Visible par tout le monde encore ${plural(minutes, "minute")}.`
    : s.visibility === "contacts" ? "Seuls vos appareils associés vous voient."
    : "Personne ne peut vous envoyer de fichiers.";
}

function peerStatus(device) {
  const out = app.outgoing.get(device.id);
  if (out) {
    if (out.phase === "upload") return { text: `Envoi… ${Math.round(out.loaded / Math.max(out.total, 1) * 100)} %`, tone: "blue" };
    if (out.phase === "waiting") return { text: "En attente…", tone: "blue" };
    if (out.phase === "receiving") return { text: "Réception…", tone: "blue" };
    if (out.phase === "sent") return { text: "Envoyé", tone: "green" };
    if (out.phase === "declined") return { text: "Refusé", tone: "red" };
    if (out.phase === "failed") return { text: "Échec", tone: "red" };
  }
  if (device.network === "internet") return { text: "Via Internet", tone: "" };
  return { text: device.contact ? KIND_LABEL[device.kind] : "À proximité", tone: "" };
}

function progressRing(out) {
  const circumference = 2 * Math.PI * 38;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 82 82");
  svg.setAttribute("class", `progress-ring${out.phase !== "upload" ? " waiting" : ""}`);
  for (const name of ["track", "bar"]) {
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("cx", "41"); circle.setAttribute("cy", "41"); circle.setAttribute("r", "38");
    circle.setAttribute("class", name);
    if (name === "bar") {
      const ratio = out.phase === "upload" ? out.loaded / Math.max(out.total, 1) : .22;
      circle.setAttribute("stroke-dasharray", String(circumference));
      circle.setAttribute("stroke-dashoffset", String(circumference * (1 - ratio)));
    }
    svg.append(circle);
  }
  return svg;
}

function renderPeers(force = false) {
  const devices = app.snapshot?.devices || [];
  const outgoing = [...app.outgoing.entries()].map(([id, item]) => [id, item.phase, Math.round(item.loaded / Math.max(item.total, 1) * 50)]);
  if (!once("peers", [devices, outgoing]) && !force) return;
  const container = $("peers");
  const existing = new Map([...container.querySelectorAll(".peer")].map(node => [node.dataset.id, node]));
  const nodes = devices.map(device => {
    const status = peerStatus(device);
    const node = existing.get(device.id) || btn("", "peer", () => chooseFor(device.id));
    if (!existing.has(device.id)) {
      node.dataset.id = device.id;
      node.setAttribute("role", "listitem");
      for (const type of ["dragenter", "dragover"]) node.addEventListener(type, event => { event.preventDefault(); node.classList.add("drop-target"); });
      node.addEventListener("dragleave", () => node.classList.remove("drop-target"));
      node.addEventListener("drop", async event => {
        event.preventDefault(); event.stopPropagation();
        node.classList.remove("drop-target"); $("dropOverlay").hidden = true; dragDepth = 0;
        sendFiles(device.id, await itemsFromDrop(event.dataTransfer));
      });
    }
    const avatar = el("span", "avatar");
    avatar.append(icon(device.kind));
    if (device.network === "internet") { const badge = el("span", "avatar-badge"); badge.append(icon("globe")); avatar.append(badge); }
    const out = app.outgoing.get(device.id);
    if (out && ["upload", "waiting", "receiving"].includes(out.phase)) avatar.append(progressRing(out));
    node.replaceChildren(avatar, el("span", "peer-name", device.name), el("span", `peer-status ${status.tone}`, status.text));
    node.setAttribute("aria-label", `Envoyer à ${device.name}, ${status.text}`);
    return node;
  });
  if (!devices.length) {
    const empty = el("p", "peers-empty", app.online ? "Aucun appareil pour l’instant. Ouvrez WinDrop sur un autre appareil ou touchez +." : "");
    container.replaceChildren(empty);
  } else container.replaceChildren(...nodes);
}

function renderSidebar() {
  const s = app.snapshot;
  const list = [...s.contacts];
  for (const device of s.devices) if (!device.contact) list.push({ ...device, online: true });
  if (!once("sidebar", list)) return;
  $("sidebarDevices").replaceChildren(...list.map(device => {
    const item = el("li");
    const node = btn("", "sidebar-device", () => { setView("airdrop"); if (device.online) chooseFor(device.id); });
    const glyph = el("span", "nav-icon"); glyph.append(icon(device.kind));
    const dot = el("small", device.online ? "online" : "");
    dot.title = device.online ? "Disponible" : "Hors ligne";
    node.append(glyph, el("span", "", device.name), dot);
    node.disabled = !device.online;
    item.append(node);
    return item;
  }));
  if (!list.length) $("sidebarDevices").replaceChildren(el("li", "sidebar-device", "Aucun pour l’instant"));
  $("sidebarDevices").querySelector("li.sidebar-device")?.style.setProperty("color", "var(--label-3)");
}

function transferRow(item) {
  const row = el("div", "list-row");
  const main = el("div", "list-main");
  const name = el("strong", "", item.filename); name.title = item.filename;
  const who = item.direction === "sent" ? `À ${item.recipient_name}` : `De ${item.sender_name}`;
  main.append(name, el("small", "", `${who} · ${formatSize(item.size)} · ${formatTime(item.created_at)}`));
  const side = el("div", "list-side");
  const percent = app.downloads.get(item.id);
  if (item.direction === "received" && ["pending", "downloading"].includes(item.status)) {
    if (percent !== undefined) side.append(el("span", "status downloading", `${percent} %`));
    else {
      if (item.status === "pending") side.append(btn("Refuser", "push-button small", () => changeTransfer(item.id, "decline")));
      side.append(btn(item.status === "downloading" ? "Réessayer" : "Accepter", "push-button small primary", () => accept(item)));
    }
  } else {
    const status = el("span", `status ${item.status}`);
    if (item.status === "completed") status.append(icon("check"));
    status.append(document.createTextNode(item.direction === "sent" && item.status === "completed" ? "Envoyé" : item.direction === "received" && item.status === "completed" ? "Reçu" : STATUS_LABEL[item.status] || item.status));
    side.append(status);
    if (item.direction === "sent" && item.status === "pending") side.append(btn("Annuler", "push-button small", () => changeTransfer(item.id, "cancel")));
  }
  row.append(fileGlyph(item.filename), main, side);
  return row;
}

function renderTransfers(force = false) {
  const transfers = app.snapshot?.transfers || [];
  const incoming = transfers.filter(item => item.direction === "received" && ["pending", "downloading"].includes(item.status));
  $("transferBadge").hidden = !incoming.length; $("transferBadge").textContent = incoming.length;
  $("tabBadge").hidden = !incoming.length;
  document.title = incoming.length ? `(${incoming.length}) WinDrop` : "WinDrop";
  if (!once("transfers", [transfers, app.filter, [...app.downloads]]) && !force) return;
  const filtered = transfers.filter(item => app.filter === "all" || item.direction === app.filter);
  if (!filtered.length) {
    const empty = el("div", "list-empty");
    empty.append(icon("clock"), el("strong", "", "Aucun transfert"), el("span", "", app.filter === "all" ? "Les fichiers envoyés et reçus apparaîtront ici." : "Rien dans cette catégorie."));
    $("transferList").replaceChildren(empty);
  } else $("transferList").replaceChildren(...filtered.map(transferRow));
}

function renderSettings() {
  const s = app.snapshot;
  $("hostSettings").hidden = !s.host;
  if (s.host) {
    const internet = s.internet;
    const switchNode = $("internetSwitch");
    switchNode.checked = ["on", "starting"].includes(internet.status);
    switchNode.disabled = !internet.available || internet.status === "starting";
    $("internetDetail").textContent = !internet.available
      ? "Nécessite cloudflared : winget install Cloudflare.cloudflared"
      : internet.status === "starting" ? "Ouverture du tunnel sécurisé… (jusqu’à une minute, le temps que le lien soit joignable partout)"
      : internet.status === "on" ? "Actif. Ajoutez un appareil avec « Autre réseau »."
      : internet.error || "Partagez avec un iPhone en 4G/5G ou un appareil sur un autre Wi-Fi.";
    $("internetLinkRow").hidden = !internet.url;
    $("internetUrl").textContent = internet.url || "";
    const wifi = s.offline.wifi;
    $("hotspotRow").hidden = !wifi.available;
    $("hotspotSwitch").checked = ["on", "starting"].includes(wifi.status);
    $("hotspotDetail").textContent = wifi.status === "on" ? `Actif : « ${wifi.ssid} » (mot de passe ${wifi.password}).`
      : wifi.status === "starting" ? "Création du réseau…"
      : wifi.error || "Le PC crée son propre Wi-Fi : partagez sans box ni Internet.";
    $("startupRow").hidden = s.startup === null || s.startup === undefined;
    $("startupSwitch").checked = !!s.startup;
  }
  if (once("contacts", s.contacts)) {
    $("contactsGroup").replaceChildren(...(s.contacts.length ? s.contacts.map(device => {
      const row = el("div", "row");
      const label = el("span", "row-label");
      label.append(document.createTextNode(device.name), el("small", "", `${KIND_LABEL[device.kind]} · ${device.online ? "disponible" : "hors ligne"}`));
      row.append(label, btn("Oublier", "push-button small", () => forget(device)));
      return row;
    }) : [el("div", "row", "")]));
    if (!s.contacts.length) $("contactsGroup").firstElementChild.append(el("span", "row-value", "Aucun appareil associé"));
  }
  if (once("addresses", [s.addresses, s.internet.url])) {
    const rows = s.addresses.map(address => {
      const row = el("div", "row");
      row.append(el("span", "row-label", s.address_labels[address] || "Réseau"), el("span", "row-value selectable", address));
      return row;
    });
    if (s.internet.url) {
      const row = el("div", "row");
      row.append(el("span", "row-label", "Internet (tunnel)"), el("span", "row-value selectable", s.internet.url));
      rows.push(row);
    }
    if (!rows.length) { const row = el("div", "row"); row.append(el("span", "row-value", "Aucune adresse réseau")); rows.push(row); }
    $("addressGroup").replaceChildren(...rows);
  }
}

/* ---------- Views ---------- */
function setView(view) {
  app.view = view;
  document.querySelectorAll(".view").forEach(node => { node.hidden = node.id !== `view-${view}`; });
  document.querySelectorAll("[data-view]").forEach(node => {
    const active = node.dataset.view === view && !node.classList.contains("sidebar-me");
    node.classList.toggle("active", active);
    if (active) node.setAttribute("aria-current", "page"); else node.removeAttribute("aria-current");
  });
  $("toolbarTitle").textContent = { airdrop: "AirDrop", transfers: "Transferts", settings: "Réglages" }[view];
  $("main").scrollTop = 0;
  if (view === "transfers") renderTransfers(true);
}

/* ---------- Folders ----------
   A folder travels as one uncompressed ZIP built here (no copy: the Blob only
   references the original files). The receiver rebuilds the folder when the
   browser can write to disk, and otherwise saves the ZIP (opened natively by
   Windows, macOS and the iPhone Files app). */
function makeFolder(name, entries) {
  return { isFolder: true, name, files: entries, size: entries.reduce((sum, entry) => sum + entry.file.size, 0) };
}
function foldersFromInput(fileList) {
  const groups = new Map();
  for (const file of fileList) {
    const parts = (file.webkitRelativePath || file.name).split("/");
    const root = parts.length > 1 ? parts.shift() : "Dossier";
    if (!groups.has(root)) groups.set(root, []);
    groups.get(root).push({ path: parts.join("/"), file });
  }
  return [...groups].map(([name, entries]) => makeFolder(name, entries));
}
async function readEntry(entry, prefix, out) {
  if (entry.isFile) {
    const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
    out.push({ path: prefix + entry.name, file });
    return;
  }
  const reader = entry.createReader();
  for (;;) {
    const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
    if (!batch.length) break;
    for (const child of batch) await readEntry(child, `${prefix}${entry.name}/`, out);
  }
}
async function itemsFromDrop(dataTransfer) {
  const entries = [...dataTransfer.items || []].map(item => item.webkitGetAsEntry?.()).filter(Boolean);
  if (!entries.some(entry => entry.isDirectory)) return [...dataTransfer.files];
  const items = [];
  for (const entry of entries) {
    if (entry.isFile) { items.push(await new Promise((resolve, reject) => entry.file(resolve, reject))); continue; }
    const files = [];
    await readEntry(entry, "", files);
    items.push(makeFolder(entry.name, files.map(item => ({ path: item.path.slice(entry.name.length + 1), file: item.file }))));
  }
  return items;
}
const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; table[n] = c >>> 0; }
  return table;
})();
async function crc32(file) {
  let crc = 0xffffffff;
  const step = 8 * 1024 * 1024;
  for (let offset = 0; offset < file.size; offset += step) {
    const bytes = new Uint8Array(await file.slice(offset, offset + step).arrayBuffer());
    for (let i = 0; i < bytes.length; i++) crc = CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}
const ZIP_MAX = 0xffffffff;
function zip64Extra(values) {
  const extra = new DataView(new ArrayBuffer(4 + values.length * 8));
  extra.setUint16(0, 0x0001, true); extra.setUint16(2, values.length * 8, true);
  values.forEach((value, index) => extra.setBigUint64(4 + index * 8, BigInt(value), true));
  return extra;
}
async function packFolder(folder, onProgress) {
  // Uncompressed ZIP built from file references (no copy in memory). ZIP64 above 4 Go / 65 535 files.
  const encoder = new TextEncoder();
  const parts = [], central = [];
  let offset = 0, done = 0;
  const now = new Date();
  const time = (now.getHours() << 11) | (now.getMinutes() << 5) | (now.getSeconds() >> 1);
  const date = ((now.getFullYear() - 1980) << 9) | ((now.getMonth() + 1) << 5) | now.getDate();
  for (const { path, file } of folder.files) {
    const name = encoder.encode(`${folder.name}/${path}`);
    const crc = await crc32(file);
    const big = file.size >= ZIP_MAX || offset >= ZIP_MAX;
    const localExtra = file.size >= ZIP_MAX ? zip64Extra([file.size, file.size]) : null;
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true); local.setUint16(4, big ? 45 : 20, true); local.setUint16(6, 0x0800, true);
    local.setUint16(10, time, true); local.setUint16(12, date, true); local.setUint32(14, crc, true);
    local.setUint32(18, localExtra ? ZIP_MAX : file.size, true); local.setUint32(22, localExtra ? ZIP_MAX : file.size, true);
    local.setUint16(26, name.length, true); local.setUint16(28, localExtra ? localExtra.byteLength : 0, true);
    parts.push(local, name, ...(localExtra ? [localExtra] : []), file);
    const values = [];
    if (file.size >= ZIP_MAX) values.push(file.size, file.size);
    if (offset >= ZIP_MAX) values.push(offset);
    const extra = values.length ? zip64Extra(values) : null;
    const record = new DataView(new ArrayBuffer(46));
    record.setUint32(0, 0x02014b50, true); record.setUint16(4, 45, true); record.setUint16(6, big ? 45 : 20, true); record.setUint16(8, 0x0800, true);
    record.setUint16(12, time, true); record.setUint16(14, date, true); record.setUint32(16, crc, true);
    record.setUint32(20, file.size >= ZIP_MAX ? ZIP_MAX : file.size, true); record.setUint32(24, file.size >= ZIP_MAX ? ZIP_MAX : file.size, true);
    record.setUint16(28, name.length, true); record.setUint16(30, extra ? extra.byteLength : 0, true);
    record.setUint32(42, offset >= ZIP_MAX ? ZIP_MAX : offset, true);
    central.push(record, name, ...(extra ? [extra] : []));
    offset += 30 + name.length + (localExtra ? localExtra.byteLength : 0) + file.size;
    done += file.size; onProgress?.(done);
  }
  const count = folder.files.length;
  const centralSize = central.reduce((sum, part) => sum + part.byteLength, 0);
  const tail = [];
  if (count >= 0xffff || offset >= ZIP_MAX || centralSize >= ZIP_MAX) {
    const record = new DataView(new ArrayBuffer(56));
    record.setUint32(0, 0x06064b50, true); record.setBigUint64(4, 44n, true); record.setUint16(12, 45, true); record.setUint16(14, 45, true);
    record.setBigUint64(24, BigInt(count), true); record.setBigUint64(32, BigInt(count), true);
    record.setBigUint64(40, BigInt(centralSize), true); record.setBigUint64(48, BigInt(offset), true);
    const locator = new DataView(new ArrayBuffer(20));
    locator.setUint32(0, 0x07064b50, true); locator.setBigUint64(8, BigInt(offset + centralSize), true); locator.setUint32(16, 1, true);
    tail.push(record, locator);
  }
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, Math.min(count, 0xffff), true); end.setUint16(10, Math.min(count, 0xffff), true);
  end.setUint32(12, Math.min(centralSize, ZIP_MAX), true); end.setUint32(16, Math.min(offset, ZIP_MAX), true);
  return new File([...parts, ...central, ...tail, end], `${folder.name}.zip`, { type: "application/zip" });
}
async function extractFolder(blob, directory) {
  const view = async (start, length) => new DataView(await blob.slice(start, start + length).arrayBuffer());
  const end = await view(blob.size - 22, 22);
  if (end.getUint32(0, true) !== 0x06054b50) throw new Error("Dossier illisible.");
  let count = end.getUint16(10, true), tableSize = end.getUint32(12, true), tableStart = end.getUint32(16, true);
  if (count === 0xffff || tableSize === ZIP_MAX || tableStart === ZIP_MAX) {
    const locator = await view(blob.size - 42, 20);
    if (locator.getUint32(0, true) === 0x07064b50) {
      const record = await view(Number(locator.getBigUint64(8, true)), 56);
      count = Number(record.getBigUint64(32, true)); tableSize = Number(record.getBigUint64(40, true)); tableStart = Number(record.getBigUint64(48, true));
    }
  }
  const table = new Uint8Array(await blob.slice(tableStart, tableStart + tableSize).arrayBuffer());
  const records = new DataView(table.buffer);
  const decoder = new TextDecoder();
  let position = 0;
  for (let index = 0; index < count; index++) {
    let size = records.getUint32(position + 20, true);
    const nameLength = records.getUint16(position + 28, true);
    const extra = records.getUint16(position + 30, true), comment = records.getUint16(position + 32, true);
    let local = records.getUint32(position + 42, true);
    for (let at = position + 46 + nameLength; at + 4 <= position + 46 + nameLength + extra;) {
      const id = records.getUint16(at, true), length = records.getUint16(at + 2, true);
      if (id === 0x0001) {
        let field = at + 4;
        if (size === ZIP_MAX) { size = Number(records.getBigUint64(field, true)); field += 8; }
        if (records.getUint32(position + 24, true) === ZIP_MAX) field += 8;
        if (local === ZIP_MAX) local = Number(records.getBigUint64(field, true));
      }
      at += 4 + length;
    }
    const name = decoder.decode(table.subarray(position + 46, position + 46 + nameLength));
    position += 46 + nameLength + extra + comment;
    const segments = name.split("/").filter(part => part && part !== "." && part !== "..");
    if (!segments.length || name.endsWith("/")) continue;
    const header = await view(local, 30);
    const start = local + 30 + header.getUint16(26, true) + header.getUint16(28, true);
    let dir = directory;
    for (const part of segments.slice(0, -1)) dir = await dir.getDirectoryHandle(part, { create: true });
    const handle = await dir.getFileHandle(segments.at(-1), { create: true });
    const writable = await handle.createWritable();
    await writable.write(blob.slice(start, start + size));
    await writable.close();
  }
}

/* ---------- Sending ---------- */
function chooseFor(deviceId) {
  const out = app.outgoing.get(deviceId);
  if (out && ["upload"].includes(out.phase)) return;
  if (app.staged.length) { const files = app.staged; stage([]); sendFiles(deviceId, files); return; }
  app.pickTarget = deviceId;
  $("fileInput").click();
}
function stage(files) {
  app.staged = files;
  $("stagedBar").hidden = !files.length;
  if (files.length) $("stagedTitle").textContent = `${describeItems(files)} · ${formatSize(files.reduce((sum, file) => sum + file.size, 0))}`;
}
function describeItems(items) {
  const folders = items.filter(item => item.isFolder).length, files = items.length - folders;
  if (folders === 1 && !files) return `Dossier « ${items[0].name} »`;
  return [folders && plural(folders, "dossier"), files && plural(files, "fichier")].filter(Boolean).join(" et ");
}
function acceptable(files) {
  // No size or count limit: only empty folders are skipped.
  const ok = files.filter(item => !item.isFolder || item.files.length);
  if (ok.length < files.length) banner("Dossiers vides ignorés", "Un dossier vide n’a rien à envoyer.", { error: true });
  return ok;
}
function postBinary(url, body, onProgress) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", url);
    request.timeout = 600000;
    request.setRequestHeader("Authorization", `Bearer ${app.token}`);
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.upload.onprogress = event => { if (event.lengthComputable) onProgress?.(event.loaded); };
    request.onload = () => {
      let data = {};
      try { data = JSON.parse(request.responseText); } catch { return reject(Object.assign(new Error("Réponse inattendue de WinDrop."), { retry: true })); }
      if (request.status >= 200 && request.status < 300) resolve(data);
      else reject(Object.assign(new Error(data.error || "L’envoi a échoué."), { status: request.status, data, retry: request.status >= 500 && request.status !== 507 }));
    };
    request.onerror = () => reject(Object.assign(new Error("Envoi interrompu. Vérifiez la connexion."), { retry: true }));
    request.ontimeout = () => reject(Object.assign(new Error("L’envoi a pris trop de temps."), { retry: true }));
    request.send(body);
  });
}
async function uploadFile(file, target, onProgress, folder = false) {
  const params = { target_id: target, filename: file.name, ...(folder ? { folder: "1" } : {}) };
  const chunk = app.snapshot?.chunk_size || 32 * 1024 ** 2;
  // Small files go in one request. Larger ones in parts: no size limit, Cloudflare-compatible
  // (100 MB per request max) and a network hiccup only resends the current part.
  if (file.size <= chunk) return postBinary(`/api/transfers?${new URLSearchParams(params)}`, file, onProgress);
  const created = await postBinary(`/api/transfers?${new URLSearchParams({ ...params, size: file.size })}`, null);
  let offset = 0, failures = 0;
  while (offset < file.size) {
    const end = Math.min(offset + (created.chunk_size || chunk), file.size);
    try {
      const result = await postBinary(`/api/transfers/${created.id}/chunk?offset=${offset}`, file.slice(offset, end),
        loaded => onProgress(offset + loaded));
      offset = result.received; failures = 0;
    } catch (error) {
      if (error.status === 409 && Number.isFinite(error.data?.received)) { offset = error.data.received; error.retry = true; }
      if (!error.retry || ++failures > 8) {
        api(`/api/transfers/${created.id}/cancel`, { method: "POST", body: {} }).catch(() => {});
        throw error;
      }
      await new Promise(resolve => setTimeout(resolve, Math.min(30000, 1000 * 2 ** failures)));
    }
    onProgress(offset);
  }
  return { id: created.id, status: "pending" };
}
async function sendFiles(deviceId, files) {
  files = acceptable(files);
  if (!files.length || !app.online) return;
  if (app.outgoing.get(deviceId)?.phase === "upload") { banner("Un envoi est déjà en cours vers cet appareil.", "", { error: true }); return; }
  const device = app.snapshot.devices.find(item => item.id === deviceId);
  const total = files.reduce((sum, file) => sum + file.size, 0);
  const out = { phase: "upload", loaded: 0, total, ids: [] };
  app.outgoing.set(deviceId, out);
  renderPeers(true); renderLead();
  let sent = 0;
  try {
    for (let file of files) {
      const folder = !!file.isFolder;
      if (folder) file = await packFolder(file);
      const result = await uploadFile(file, deviceId, loaded => { out.loaded = sent + Math.min(loaded, file.size); renderPeers(); }, folder);
      out.ids.push(result.id);
      sent += file.size;
    }
    out.phase = "waiting";
  } catch (error) {
    out.phase = out.ids.length ? "waiting" : "failed";
    banner(`Envoi vers ${device?.name || "l’appareil"} interrompu`, error.message, { error: true });
    if (!out.ids.length) setTimeout(() => { if (app.outgoing.get(deviceId) === out) { app.outgoing.delete(deviceId); renderPeers(true); } }, 4000);
  }
  renderPeers(true); renderLead();
  poll();
}
function updateOutgoing() {
  const transfers = new Map((app.snapshot?.transfers || []).map(item => [item.id, item]));
  for (const [deviceId, out] of app.outgoing) {
    if (!out.ids.length || out.phase === "upload") continue;
    const statuses = out.ids.map(id => transfers.get(id)?.status).filter(Boolean);
    if (!statuses.length) continue;
    let phase = out.phase;
    if (statuses.every(status => status === "completed")) phase = "sent";
    else if (statuses.every(status => ["declined", "cancelled", "expired"].includes(status))) phase = "declined";
    else if (statuses.some(status => status === "downloading")) phase = "receiving";
    else if (statuses.every(status => status !== "pending" && status !== "downloading")) phase = "sent";
    if (phase !== out.phase) {
      out.phase = phase;
      if (phase === "sent" || phase === "declined") {
        if (phase === "sent") { $("beacon").classList.add("sent"); setTimeout(() => $("beacon").classList.remove("sent"), 700); }
        setTimeout(() => { if (app.outgoing.get(deviceId) === out) { app.outgoing.delete(deviceId); renderPeers(true); } }, 5000);
      }
    }
  }
}

/* ---------- Receiving ---------- */
function handleTransferEvents() {
  updateOutgoing();
  renderPeers();
  for (const item of app.snapshot.transfers) {
    const before = app.known.get(item.id);
    if (!app.first && item.direction === "sent" && before && before !== "completed" && item.status === "completed") {
      banner(`${item.recipient_name} a reçu « ${item.filename} »`);
    }
    if (!app.first && item.direction === "sent" && before === "pending" && item.status === "declined") {
      banner(`${item.recipient_name} a refusé « ${item.filename} »`, "", { error: true });
    }
    app.known.set(item.id, item.status);
  }
  app.first = false;
  showNextIncoming();
}
function showNextIncoming() {
  if ($("incomingDialog").open || document.querySelector("dialog[open]")) return;
  const next = app.snapshot.transfers.find(item => item.direction === "received" && item.status === "pending" && !app.dismissed.has(item.id) && !app.downloads.has(item.id));
  if (!next) return;
  const siblings = app.snapshot.transfers.filter(item => item.direction === "received" && item.status === "pending" && item.sender_id === next.sender_id && !app.dismissed.has(item.id));
  app.alertId = next.id;
  app.alertBatch = siblings.map(item => item.id);
  const kind = fileKind(next.filename);
  $("incomingIcon").style.setProperty("--tint", kind.tint);
  $("incomingIcon").replaceChildren(icon(kind.icon));
  $("incomingTitle").textContent = "AirDrop";
  $("incomingText").textContent = siblings.length > 1
    ? `« ${next.sender_name} » souhaite partager ${plural(siblings.length, "élément")} (${formatSize(siblings.reduce((sum, item) => sum + item.size, 0))}).`
    : `« ${next.sender_name} » souhaite partager « ${next.filename} » (${formatSize(next.size)}).`;
  $("incomingDialog").showModal();
}
async function accept(item) {
  if (app.downloads.has(item.id)) return;
  let directory = null;
  if (item.folder && window.showDirectoryPicker) {
    try { directory = await window.showDirectoryPicker({ id: "windrop", mode: "readwrite", startIn: "downloads" }); }
    catch (error) { if (error.name === "AbortError") return; }
  }
  // Big files are written straight to disk instead of being held in memory.
  let saveHandle = null, scratch = null;
  if (!item.folder && item.size > 256 * 1024 ** 2 && window.showSaveFilePicker) {
    try { saveHandle = await window.showSaveFilePicker({ id: "windrop", suggestedName: item.filename, startIn: "downloads" }); }
    catch (error) { if (error.name === "AbortError") return; }
  }
  app.downloads.set(item.id, 0); renderTransfers(true);
  let writable = null;
  try {
    if (directory && item.size > 64 * 1024 ** 2) {
      try {
        const root = await navigator.storage.getDirectory();
        scratch = { root, name: `windrop-${item.id}.zip` };
        scratch.handle = await root.getFileHandle(scratch.name, { create: true });
        writable = await scratch.handle.createWritable();
      } catch { scratch = null; writable = null; }
    }
    if (saveHandle) writable = await saveHandle.createWritable();
    const response = await fetch(`/api/transfers/${item.id}/download`, { headers: { Authorization: `Bearer ${app.token}` } });
    if (!response.ok) throw new Error((await response.json()).error || "Réception impossible.");
    const chunks = [];
    let received = 0;
    if (response.body?.getReader) {
      const reader = response.body.getReader();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        if (writable) await writable.write(value); else chunks.push(value);
        received += value.length;
        const percent = Math.floor(received / Math.max(item.size, 1) * 100);
        if (percent !== app.downloads.get(item.id)) { app.downloads.set(item.id, percent); renderTransfers(true); }
      }
    } else { const data = new Uint8Array(await response.arrayBuffer()); if (writable) await writable.write(data); else chunks.push(data); received = data.length; }
    if (received !== item.size) throw new Error("Réception incomplète. Réessayez.");
    if (writable) { await writable.close(); writable = null; }
    const blob = scratch ? await scratch.handle.getFile() : saveHandle ? null : new Blob(chunks);
    const name = item.folder ? item.filename.replace(/\.zip$/i, "") : item.filename;
    if (directory) await extractFolder(blob, directory);
    else if (saveHandle) { /* already written where the user chose */ }
    else {
      const url = URL.createObjectURL(blob);
      const link = el("a"); link.href = url; link.download = item.filename;
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    }
    await api(`/api/transfers/${item.id}/complete`, { method: "POST", body: {} });
    banner(item.folder ? `Dossier « ${name} » reçu` : `« ${item.filename} » reçu`,
      directory ? `Enregistré dans « ${directory.name}/${name} ».` : saveHandle ? `Enregistré sous « ${saveHandle.name} ».` : item.folder ? "Enregistré en .zip dans vos téléchargements : ouvrez-le pour retrouver le dossier." : "Enregistré dans vos téléchargements.");
  } catch (error) {
    if (writable) try { await writable.abort(); } catch { /* already closed */ }
    banner("Réception impossible", error.message, { error: true });
  }
  finally {
    if (scratch) scratch.root.removeEntry(scratch.name).catch(() => {});
    app.downloads.delete(item.id); renderTransfers(true); poll();
  }
}
async function changeTransfer(id, action) {
  try { await api(`/api/transfers/${id}/${action}`, { method: "POST", body: {} }); poll(); }
  catch (error) { banner("Action impossible", error.message, { error: true }); }
}
async function forget(device) {
  try { await api("/api/forget", { method: "POST", body: { device_id: device.id } }); banner(`${device.name} a été oublié`); poll(); }
  catch (error) { banner("Action impossible", error.message, { error: true }); }
}

/* ---------- Pairing ---------- */
function openPair() {
  if (!app.online || !app.snapshot) { banner("WinDrop est injoignable", "Vérifiez que WinDrop est lancé sur le PC.", { error: true }); return; }
  $("connectError").hidden = true;
  if (!app.pairTab) app.pairTab = app.snapshot.network === "internet" ? "internet" : "local";
  const here = location.hostname;
  if (app.snapshot.offline?.bluetooth.url?.includes(here) || app.snapshot.offline?.wifi.url?.includes(here)) app.pairTab = "offline";
  $("pairDialog").showModal();
  renderPair();
}
function setPairTab(tab) { app.pairTab = tab; renderPair(); }
async function loadQR(image, params) {
  const key = JSON.stringify(params);
  if (image.dataset.key === key) return;
  image.dataset.key = key;
  image.removeAttribute("src");
  try {
    const data = await api(`/api/qr?${new URLSearchParams(params)}`);
    if (image.dataset.key === key) image.src = `data:image/svg+xml,${encodeURIComponent(data.svg)}`;
  } catch { delete image.dataset.key; }
}
function renderOffline() {
  const s = app.snapshot;
  const wifi = s.offline.wifi;
  const on = ["on", "starting"].includes(wifi.status);
  $("hotspotSteps").hidden = !on;
  $("hotspotStop").hidden = !on || !s.host;
  $("hotspotStart").hidden = on || !s.host || !wifi.available;
  $("hotspotText").textContent = on
    ? "Avec l’appareil photo, scannez le premier code pour rejoindre le réseau (acceptez « Pas de connexion Internet »), puis le second pour ouvrir WinDrop."
    : !s.host ? "Le PC qui héberge WinDrop peut créer un réseau Wi-Fi rien que pour vos appareils."
    : !wifi.available ? "Module Wi-Fi Direct manquant : pip install -r requirements-offline.txt"
    : wifi.error || "Le PC crée son propre Wi-Fi, que l’iPhone rejoint comme n’importe quel réseau. Idéal sans box, en voyage ou dans le train.";
  if (on) {
    $("hotspotSsid").textContent = wifi.ssid;
    $("hotspotPassword").textContent = wifi.password;
    $("hotspotUrl").textContent = wifi.url;
    loadQR($("wifiQR"), { wifi: "1", ssid: wifi.ssid });
    loadQR($("hotspotQR"), { address: wifi.url });
  }
  const bt = s.offline.bluetooth;
  $("bluetoothLink").hidden = !bt.url;
  if (bt.url) { $("bluetoothUrl").textContent = bt.url; loadQR($("bluetoothQR"), { address: bt.url }); }
  document.querySelectorAll("[data-host-only]").forEach(node => { node.hidden = !s.host || !bt.available; });
}
function renderPair() {
  const s = app.snapshot;
  const tab = app.pairTab || "local";
  document.querySelectorAll("[data-pair]").forEach(node => node.setAttribute("aria-selected", String(node.dataset.pair === tab)));
  $("offlinePanel").hidden = tab !== "offline";
  document.querySelector(".pair-body").hidden = tab === "offline";
  if (tab === "offline") { renderOffline(); return; }
  const select = $("addressSelect");
  let address = null, link = null, headline, explain;
  $("enableInternet").hidden = true;
  if (tab === "local") {
    const addresses = s.addresses;
    if (JSON.stringify(addresses) !== select.dataset.addresses) {
      const previous = select.value;
      select.replaceChildren(...addresses.map(value => { const option = el("option", "", `${s.address_labels[value] || "Réseau"} — ${value.replace("http://", "")}`); option.value = value; return option; }));
      select.dataset.addresses = JSON.stringify(addresses);
      if (addresses.includes(previous)) select.value = previous;
      else if (addresses.includes(location.origin)) select.value = location.origin;
    }
    select.hidden = addresses.length < 2;
    address = select.value || addresses[0] || null;
    link = address ? `${address}/#connect=${s.code}` : null;
    headline = "Scannez avec l’appareil photo";
    explain = address ? "Sur le même Wi-Fi (ou le même VPN Tailscale), ouvrez ce lien sur l’autre appareil : il sera associé automatiquement."
      : "Ce PC n’est connecté à aucun réseau.";
  } else {
    select.hidden = true;
    const internet = s.internet;
    if (internet.status === "on" && internet.link) {
      address = internet.url; link = internet.link;
      headline = "Depuis n’importe quel réseau";
      explain = "Scannez ce code depuis un iPhone en 4G/5G ou un appareil sur un autre Wi-Fi. Le lien contient une invitation secrète : ne le partagez qu’avec vos appareils.";
    } else if (internet.status === "starting") {
      headline = "Ouverture de l’accès à distance…"; explain = "Le tunnel sécurisé démarre. Cela prend quelques secondes.";
    } else if (s.host && internet.available) {
      headline = "Accès à distance désactivé";
      explain = internet.error || "Activez-le pour qu’un appareil sur un autre réseau puisse rejoindre ce PC via un lien HTTPS chiffré.";
      $("enableInternet").hidden = false;
    } else if (s.host) {
      headline = "Composant manquant";
      explain = "Installez cloudflared (gratuit, sans compte) puis relancez WinDrop : winget install Cloudflare.cloudflared";
    } else {
      headline = "Accès à distance désactivé";
      explain = "Activez « Visible depuis n’importe quel réseau » dans les Réglages de WinDrop, sur le PC qui l’héberge.";
    }
  }
  $("pairHeadline").textContent = headline;
  $("pairExplain").textContent = explain;
  $("linkField").hidden = !link;
  $("shareLink").value = link || "";
  updateQR(address, link);
}
async function updateQR(address, link) {
  const frame = $("qrFrame");
  if (!link) { frame.classList.add("empty"); delete $("pairQR").dataset.link; return; }
  if ($("pairQR").dataset.link === link) return;
  $("pairQR").dataset.link = link;
  frame.classList.add("empty");
  try {
    const data = await api(`/api/qr?${new URLSearchParams({ address })}`);
    if ($("pairQR").dataset.link !== link) return;
    $("pairQR").src = `data:image/svg+xml,${encodeURIComponent(data.svg)}`;
    frame.classList.remove("empty");
  } catch { delete $("pairQR").dataset.link; }
}
async function connect(code, fromLink = false) {
  $("connectButton").disabled = true; $("connectError").hidden = true;
  try {
    const data = await api("/api/connect", { method: "POST", body: { code: code.replace(/\s/g, "") } });
    if ($("pairDialog").open) $("pairDialog").close();
    $("pairCode").value = "";
    banner(`${data.device.name} est associé`, "Vos deux appareils se retrouveront automatiquement.");
    poll();
  } catch (error) {
    if (fromLink) banner("Association impossible", error.message, { error: true });
    else { $("connectError").textContent = error.message; $("connectError").hidden = false; }
  } finally { $("connectButton").disabled = false; }
}
async function setHotspot(enabled) {
  try { await api("/api/hotspot", { method: "POST", body: { enabled } }); }
  catch (error) { banner("Réseau Wi-Fi hors ligne", error.message, { error: true }); }
  poll();
}
async function bluetoothAction(action) {
  try { await api("/api/bluetooth", { method: "POST", body: { action } }); if (action === "pan") banner("Fenêtre des appareils ouverte", "Clic droit sur l’iPhone › Se connecter via › Point d’accès."); }
  catch (error) { banner("Bluetooth", error.message, { error: true }); }
}
async function setInternet(enabled) {
  try {
    await api("/api/internet", { method: "POST", body: { enabled } });
    if (enabled) banner("Ouverture de l’accès à distance…", "Le lien apparaîtra dans quelques secondes.");
  } catch (error) { banner("Accès à distance", error.message, { error: true }); }
  poll();
}

/* ---------- Preferences ---------- */
async function setVisibility(value) {
  store.set("visibility", value);
  try { await api("/api/visibility", { method: "POST", body: { visibility: value } }); poll(); }
  catch (error) { banner("Réglage impossible", error.message, { error: true }); }
}
function applyAppearance() {
  const theme = store.get("theme") || "system";
  document.documentElement.dataset.theme = theme === "system" ? (themeMedia.matches ? "dark" : "light") : theme;
  document.documentElement.dataset.reducedMotion = String(store.get("reduceMotion") === "true");
  $("reduceMotion").checked = store.get("reduceMotion") === "true";
  document.querySelectorAll("[data-theme-choice]").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.themeChoice === theme)));
}

/* ---------- Events ---------- */
document.querySelectorAll("[data-view]").forEach(node => node.addEventListener("click", () => setView(node.dataset.view)));
document.querySelectorAll('[data-action="pair"]').forEach(node => node.addEventListener("click", openPair));
document.querySelectorAll('[data-action="help"]').forEach(node => node.addEventListener("click", () => $("helpDialog").showModal()));
document.querySelectorAll("[data-close]").forEach(node => node.addEventListener("click", () => $(node.dataset.close).close()));
document.querySelectorAll("dialog.sheet").forEach(dialog => dialog.addEventListener("click", event => {
  if (event.target !== dialog) return;
  const rect = dialog.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
}));
document.querySelectorAll("dialog").forEach(dialog => dialog.addEventListener("close", () => setTimeout(() => app.snapshot && showNextIncoming(), 300)));
document.querySelectorAll("[data-pair]").forEach(node => node.addEventListener("click", () => setPairTab(node.dataset.pair)));
document.querySelectorAll("[data-filter]").forEach(node => node.addEventListener("click", () => {
  app.filter = node.dataset.filter;
  document.querySelectorAll("[data-filter]").forEach(other => other.setAttribute("aria-pressed", String(other === node)));
  renderTransfers(true);
}));
document.querySelectorAll("[data-theme-choice]").forEach(node => node.addEventListener("click", () => { store.set("theme", node.dataset.themeChoice); applyAppearance(); }));

$("acceptIncoming").addEventListener("click", () => {
  const ids = app.alertBatch || [app.alertId];
  $("incomingDialog").close();
  for (const id of ids) {
    const item = app.snapshot.transfers.find(transfer => transfer.id === id);
    if (item) accept(item);
  }
});
$("declineIncoming").addEventListener("click", () => {
  const ids = app.alertBatch || [app.alertId];
  ids.forEach(id => app.dismissed.add(id));
  $("incomingDialog").close();
  ids.forEach(id => changeTransfer(id, "decline"));
});
$("incomingDialog").addEventListener("cancel", () => (app.alertBatch || [app.alertId]).forEach(id => app.dismissed.add(id)));

$("pickFiles").addEventListener("click", () => { app.pickTarget = null; $("fileInput").click(); });
$("pickFolder").addEventListener("click", () => { app.pickTarget = null; $("folderInput").click(); });
$("folderInput").addEventListener("change", event => {
  const files = acceptable(foldersFromInput([...event.target.files]));
  event.target.value = "";
  if (!files.length) return;
  const devices = app.snapshot?.devices || [];
  if (devices.length === 1) sendFiles(devices[0].id, files);
  else { stage(files); setView("airdrop"); }
});
$("fileInput").addEventListener("change", event => {
  const files = acceptable([...event.target.files]);
  event.target.value = "";
  if (!files.length) return;
  const target = app.pickTarget; app.pickTarget = null;
  const devices = app.snapshot?.devices || [];
  if (target && devices.some(device => device.id === target)) sendFiles(target, files);
  else if (devices.length === 1) sendFiles(devices[0].id, files);
  else { stage(files); setView("airdrop"); }
});
$("clearStaged").addEventListener("click", () => stage([]));

let dragDepth = 0;
window.addEventListener("dragenter", event => { if ([...event.dataTransfer.types].includes("Files")) { dragDepth++; $("dropOverlay").hidden = false; } });
window.addEventListener("dragleave", () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) $("dropOverlay").hidden = true; });
window.addEventListener("dragover", event => event.preventDefault());
window.addEventListener("drop", async event => {
  event.preventDefault(); dragDepth = 0; $("dropOverlay").hidden = true;
  const files = acceptable(await itemsFromDrop(event.dataTransfer));
  if (!files.length) return;
  const devices = app.snapshot?.devices || [];
  if (devices.length === 1) sendFiles(devices[0].id, files);
  else { stage(files); setView("airdrop"); if (!devices.length) banner("Fichiers prêts", "Ajoutez ou attendez un appareil, puis touchez-le."); }
});

$("visibilitySelect").addEventListener("change", event => setVisibility(event.target.value));
$("settingsVisibility").addEventListener("change", event => setVisibility(event.target.value));
$("profileForm").addEventListener("submit", event => { event.preventDefault(); $("deviceName").blur(); });
$("deviceName").addEventListener("change", async event => {
  const name = event.target.value.trim();
  if (!name || name === app.snapshot?.device.name) return;
  try { await api("/api/profile", { method: "POST", body: { name } }); store.set("name", name); poll(); }
  catch (error) { banner("Nom refusé", error.message, { error: true }); }
});
$("internetSwitch").addEventListener("change", event => setInternet(event.target.checked));
$("hotspotSwitch").addEventListener("change", event => setHotspot(event.target.checked));
$("hotspotStart").addEventListener("click", () => setHotspot(true));
$("hotspotStop").addEventListener("click", () => setHotspot(false));
document.querySelectorAll("[data-bluetooth]").forEach(node => node.addEventListener("click", () => bluetoothAction(node.dataset.bluetooth)));
document.querySelectorAll('[data-action="offline"]').forEach(node => node.addEventListener("click", () => { app.pairTab = "offline"; openPair(); }));
$("enableInternet").addEventListener("click", () => setInternet(true));
$("startupSwitch").addEventListener("change", async event => {
  try { await api("/api/startup", { method: "POST", body: { enabled: event.target.checked } }); }
  catch (error) { banner("Démarrage automatique", error.message, { error: true }); }
  poll();
});
$("reduceMotion").addEventListener("change", event => { store.set("reduceMotion", String(event.target.checked)); applyAppearance(); });
themeMedia.addEventListener("change", applyAppearance);
$("addressSelect").addEventListener("change", renderPair);
$("connectForm").addEventListener("submit", event => { event.preventDefault(); connect($("pairCode").value); });
$("pairCode").addEventListener("input", event => {
  const digits = event.target.value.replace(/\D/g, "").slice(0, 6);
  event.target.value = digits.length > 3 ? `${digits.slice(0, 3)} ${digits.slice(3)}` : digits;
});
$("copyLink").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("shareLink").value); banner("Lien copié"); }
  catch { $("shareLink").select(); banner("Copiez le lien sélectionné", "", { error: true }); }
});
$("main").addEventListener("scroll", () => { $("toolbarTitle").style.opacity = matchMedia("(max-width: 720px)").matches ? String(Math.min(1, $("main").scrollTop / 40)) : ""; }, { passive: true });
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
window.addEventListener("online", poll);
window.addEventListener("beforeunload", event => {
  if ([...app.outgoing.values()].some(item => item.phase === "upload") || app.downloads.size) { event.preventDefault(); event.returnValue = ""; }
});

applyAppearance();
poll().then(() => { if (pendingCode && app.online) connect(pendingCode, true); });
